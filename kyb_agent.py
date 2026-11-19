import os
import json
import anthropic
import requests
from dotenv import load_dotenv

load_dotenv()
client = anthropic.Anthropic()

CH_KEY = os.getenv("COMPANIES_HOUSE_API_KEY")
OS_KEY = os.getenv("OPENSANCTIONS_API_KEY")
CH_BASE = "https://api.company-information.service.gov.uk"
TIMEOUT = 15

# Warn at the start so a missing key is obvious
if not CH_KEY:
    print("Warning: COMPANIES_HOUSE_API_KEY is not set in .env, company checks will fail")
if not OS_KEY:
    print("Warning: OPENSANCTIONS_API_KEY is not set in .env, sanctions checks will fail")


def ch_get(path, params=None):
    """Call Companies House. Returns the JSON, None for 'not found', or raises an error."""
    if not CH_KEY:
        raise RuntimeError("COMPANIES_HOUSE_API_KEY is not set")
    r = requests.get(CH_BASE + path, params=params, auth=(CH_KEY, ""), timeout=TIMEOUT)
    if r.status_code == 404:
        return None
    if not r.ok:
        raise RuntimeError(f"Companies House returned {r.status_code} for {path}")
    return r.json()


def search_company(name):
    data = ch_get("/search/companies", {"q": name, "items_per_page": 5})
    items = data.get("items", []) if data else []
    results = []
    for item in items:
        results.append({
            "company_number": item.get("company_number"),
            "name": item.get("title"),
            "status": item.get("company_status"),
            "address": item.get("address_snippet"),
        })
    return results


def get_company_details(company_number):
    profile = ch_get(f"/company/{company_number}")
    if profile is None:
        raise RuntimeError(f"No company found with number {company_number}")

    # These two return 404 when a company has none, so treat None as an empty list
    officers = ch_get(f"/company/{company_number}/officers") or {}
    owners = ch_get(f"/company/{company_number}/persons-with-significant-control") or {}

    directors = [
        o.get("name")
        for o in officers.get("items", [])
        if not o.get("resigned_on") and "director" in (o.get("officer_role") or "")
    ]
    current_owners = [
        p.get("name")
        for p in owners.get("items", [])
        if not p.get("ceased_on") and p.get("name")
    ]

    return {
        "company_number": company_number,
        "name": profile.get("company_name"),
        "status": profile.get("company_status"),
        "incorporated": profile.get("date_of_creation"),
        "accounts_overdue": profile.get("accounts", {}).get("overdue"),
        "insolvency_history": profile.get("has_insolvency_history"),
        "directors": directors,
        "owners": current_owners,
    }


def sanctions_check(name, entity_type):
    if not OS_KEY:
        raise RuntimeError("OPENSANCTIONS_API_KEY is not set")
    schema = "Company" if entity_type == "company" else "Person"
    url = "https://api.opensanctions.org/match/default"
    body = {"queries": {"q": {"schema": schema, "properties": {"name": [name]}}}}
    r = requests.post(url, json=body, headers={"Authorization": f"ApiKey {OS_KEY}"}, timeout=TIMEOUT)
    if not r.ok:
        raise RuntimeError(f"OpenSanctions returned {r.status_code}")

    matches = []
    possible_matches = []
    for m in r.json()["responses"]["q"]["results"]:
        entry = {"match": m.get("caption"), "score": m.get("score"), "datasets": m.get("datasets")}
        if m["score"] >= 0.7:
            matches.append(entry)
        elif m["score"] >= 0.5:
            possible_matches.append(entry)

    # The check ran successfully, so empty lists here genuinely mean "nothing found"
    return {"checked_name": name, "matches": matches, "possible_matches": possible_matches}


tool_functions = {
    "search_company": search_company,
    "get_company_details": get_company_details,
    "sanctions_check": sanctions_check,
}

tools = [
    {
        "name": "search_company",
        "description": "Search UK Companies House by company name. Returns up to 5 candidates with company number, status and address.",
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "get_company_details",
        "description": "Get a UK company's profile, current directors and current persons with significant control (owners) from its company number.",
        "input_schema": {
            "type": "object",
            "properties": {"company_number": {"type": "string"}},
            "required": ["company_number"],
        },
    },
    {
        "name": "sanctions_check",
        "description": "Check a company or person name against sanctions and PEP lists. Returns strong matches (score 0.7+) and possible matches (0.5 to 0.7) that need human review.",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "entity_type": {"type": "string", "enum": ["company", "person"]},
            },
            "required": ["name", "entity_type"],
        },
    },
]

system = """You are a KYB screening analyst for a UK regulated firm.

Steps: find the company, get its details, then sanctions-check the company and every
current director and owner.

Rules:
- Only state facts that the tools actually returned. Do not add information from memory.
- If any tool call fails or a check could not be completed, say exactly which one, and
  mark the screening INCOMPLETE instead of giving a risk rating.
- If the search returns more than one plausible company, say so and state which one you checked.
- List any possible sanctions matches separately as needing human review.

Finish with a short report: the company checked, the people checked, red flags, and a
risk rating of LOW, MEDIUM or HIGH (or INCOMPLETE)."""

company = input("Company name: ")
messages = [{"role": "user", "content": f"Run KYB screening on: {company}"}]

for turn in range(20):
    response = client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=2048,
        system=system,
        tools=tools,
        messages=messages,
    )

    messages.append({"role": "assistant", "content": response.content})

    if response.stop_reason != "tool_use":
        break

    tool_results = []

    for block in response.content:
        if block.type == "tool_use":
            print(f"Calling {block.name} with {block.input}")
            try:
                result = tool_functions[block.name](**block.input)
                content = json.dumps(result)
                is_error = False
            except Exception as e:
                # Send the failure back to the model instead of crashing the run
                print(f"  Failed: {e}")
                content = f"Tool failed: {e}"
                is_error = True

            tool_results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": content,
                "is_error": is_error,
            })

    messages.append({"role": "user", "content": tool_results})

report = "\n".join(b.text for b in response.content if b.type == "text")

if response.stop_reason == "end_turn":
    print(report)
else:
    print(f"Stopped before finishing (reason: {response.stop_reason}). Treat this screening as INCOMPLETE.")
    if report:
        print(report)