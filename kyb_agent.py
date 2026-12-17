import os
import sys
import json
import time
from datetime import datetime, timezone

import anthropic
from dotenv import load_dotenv

import audit
import companies_house
from config import SANCTIONS
from matching import normalise_person, tokens
from models import (CompanyDetails, DataVersions, ExemptionsResult, KYBReport, PSCStatementsResult,
                    SanctionsResult, SearchResult)
from risk import assess
from sanctions import DB_PATH as SANCTIONS_DB, data_age_days, lists_screened, metadata, screen_name

load_dotenv()

MODEL = "claude-sonnet-5-5"

# Warn at the start so a missing key or database is obvious
if not os.getenv("COMPANIES_HOUSE_API_KEY"):
    print("Warning: COMPANIES_HOUSE_API_KEY is not set in .env, company checks will fail")
if not SANCTIONS_DB.exists():
    print("Warning: data/sanctions.db not found, run load_sanctions.py or sanctions checks will fail")


# ---------------------------------------------------------------- tools

def search_company(name):
    return companies_house.search_company(name)


def get_company_details(company_number):
    return companies_house.get_company_details(company_number)


def get_psc_exemptions(company_number):
    return companies_house.get_psc_exemptions(company_number)


def get_psc_statements(company_number):
    return companies_house.get_psc_statements(company_number)


def sanctions_check(name, entity_type, birth_year=None, birth_month=None):
    return screen_name(name, entity_type, birth_year=birth_year, birth_month=birth_month)


tool_functions = {
    "search_company": search_company,
    "get_company_details": get_company_details,
    "get_psc_exemptions": get_psc_exemptions,
    "get_psc_statements": get_psc_statements,
    "sanctions_check": sanctions_check,
}

company_number_schema = {
    "type": "object",
    "properties": {"company_number": {"type": "string"}},
    "required": ["company_number"],
}

tools = [
    {
        "name": "search_company",
        "description": "Find a UK company on Companies House by name or company number. Returns 'selected' when "
                       "one company is an exact name match (or a number was given). Returns ambiguous=true with "
                       "a list of options when it cannot tell which company is meant.",
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "Company name or company number"}},
            "required": ["name"],
        },
    },
    {
        "name": "get_company_details",
        "description": "Get a UK company's profile (status, incorporation date, insolvency history, overdue "
                       "accounts and confirmation statement, registered office flags), all current officers "
                       "and all current persons with significant control (individuals, corporate entities "
                       "and other legal persons), with dates of birth where Companies House gives them.",
        "input_schema": company_number_schema,
    },
    {
        "name": "get_psc_exemptions",
        "description": "Get the company's exemptions. psc_exempt=true means it does not have to report PSCs, "
                       "e.g. because its shares trade on a UK regulated market.",
        "input_schema": company_number_schema,
    },
    {
        "name": "get_psc_statements",
        "description": "Get the company's active PSC statements, e.g. that it has no registrable person "
                       "or that it is still identifying its PSCs.",
        "input_schema": company_number_schema,
    },
    {
        "name": "sanctions_check",
        "description": "Check a company or person name against a local copy of the OpenSanctions sanctions list. "
                       "Matches are sorted into strong (name and date of birth agree, or exact company name), "
                       "possible (name matches, nothing to compare dates of birth with) and weak (name matches "
                       "but date of birth conflicts). Pass birth_year and birth_month for people when known.",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "entity_type": {"type": "string", "enum": ["company", "person"]},
                "birth_year": {"type": "integer"},
                "birth_month": {"type": "integer", "minimum": 1, "maximum": 12},
            },
            "required": ["name", "entity_type"],
        },
    },
]

system = """You are a KYB screening analyst for a UK regulated firm. Your job is to gather the facts
with the tools. Code sets the risk rating afterwards, so do not give one.

Steps:
1. search_company with the input (it accepts a name or a company number).
   If it returns ambiguous=true, STOP: do not pick one. Reply listing the options and ask the
   user to rerun with the company number.
2. get_company_details, get_psc_exemptions and get_psc_statements for the selected company.
3. sanctions_check the company itself, every current officer and every current PSC
   (corporate PSCs and corporate officers as entity_type "company"). For people, pass
   birth_year and birth_month exactly as Companies House gave them.

Rules:
- Only use facts the tools returned. Do not add information from memory.
- If a tool fails, retry it once; if it fails again, move on.
- When all checks are done, reply with one line: DONE."""

narrative_system = """You write the narrative section of a KYB screening report for a UK regulated firm,
using only the JSON findings you are given.

- The risk rating and its reasons were set by fixed rules in code. Do not state a rating, do not
  suggest a different one, and do not write a "Risk rating" line. The report prints them separately.
- Cover: which company was checked (and if the search was ambiguous, list the options and tell the
  user to rerun with a company number); its status and any profile red flags; who was screened;
  any sanctions matches; the PSC position (PSCs, exemption or statement); and any checks that failed.
- Sanctions match tiers mean exactly this. Explain only the tiers that actually occur, using
  these definitions, and say that possible and weak matches need a human to confirm or rule out:
    strong   = a person's name and date of birth both agree with the list entry, or a company's
               name is identical to a listed name
    possible = the name matches, but there is no date of birth to compare (or it is a similar,
               not identical, company name)
    weak     = the name matches but the date of birth on the list conflicts, so it is probably a
               different person
- If there were no matches, just say so; do not explain the tiers.
- Only state facts that are in the JSON. Plain text, no tables, at most about 250 words."""


# ---------------------------------------------------------------- run state

def party_key(name):
    """Same set of words = same party, whatever the order or title
    ('TAYLOR, Christopher, Mr.' = 'Christopher Taylor')."""
    return frozenset(tokens(normalise_person(name)))


class Run:
    """Records every tool call of one screening, for the risk rules and the audit log."""

    def __init__(self, user_input):
        self.user_input = user_input
        self.run_id = audit.start_run(user_input)
        self.seq = 0
        self.search: SearchResult | None = None
        self.company: CompanyDetails | None = None
        self.exemptions: ExemptionsResult | None = None
        self.statements: PSCStatementsResult | None = None
        self.sanctions: list[SanctionsResult] = []
        self.screened_by_code: list[str] = []
        self.errors: list[str] = []

    def known_dob(self, name):
        """Date of birth Companies House gave for this person, if any."""
        if not self.company:
            return None, None
        key = party_key(name)
        for p in self.company.officers + self.company.pscs:
            if p.name and party_key(p.name) == key and p.birth_year:
                return p.birth_year, p.birth_month
        return None, None

    def call_tool(self, name, tool_input, called_by="agent"):
        """Run one tool. Returns (content for Claude, is_error, result)."""
        self.seq += 1
        tool_input = dict(tool_input)
        # Fill in the date of birth from Companies House if the agent left it out,
        # so DOB matching never depends on the LLM remembering to pass it
        if name == "sanctions_check" and tool_input.get("entity_type") == "person" and not tool_input.get("birth_year"):
            year, month = self.known_dob(tool_input.get("name", ""))
            if year:
                tool_input["birth_year"], tool_input["birth_month"] = year, month

        start = time.perf_counter()
        try:
            result = tool_functions[name](**tool_input)
            is_error = False
            self._record(name, result)
            full = result.model_dump_json()
            content = self._for_llm(result)
        except Exception as e:
            print(f"  Failed: {e}")
            result, is_error = None, True
            full = content = f"Tool failed: {e}"
        ms = (time.perf_counter() - start) * 1000
        audit.log_tool_call(self.run_id, self.seq, name, tool_input, full, is_error, ms, called_by)
        return content, is_error, result

    def _record(self, name, result):
        if name == "search_company":
            self.search = result
        elif name == "get_company_details":
            self.company = result
        elif name == "get_psc_exemptions":
            self.exemptions = result
        elif name == "get_psc_statements":
            self.statements = result
        elif name == "sanctions_check":
            self.sanctions.append(result)

    @staticmethod
    def _for_llm(result):
        """JSON for Claude. Sanctions programme text can be several KB, so it is
        shortened here; the audit log keeps the full text."""
        data = result.model_dump()
        if isinstance(result, SanctionsResult):
            for tier in ("strong_matches", "possible_matches", "weak_matches"):
                for m in data[tier]:
                    if len(m["sanctions"]) > 300:
                        m["sanctions"] = m["sanctions"][:300] + "..."
        return json.dumps(data)

    # ------------------------------------------------------------ after the loop

    def complete_coverage(self):
        """Make sure every required check ran, running any the agent skipped.

        The rating must not depend on whether the LLM remembered everyone, so
        code checks coverage and fills the gaps itself (logged as called_by=code).
        """
        if self.company is None:
            return
        number = self.company.company_number
        if self.exemptions is None:
            self.call_tool("get_psc_exemptions", {"company_number": number}, "code")
        if self.statements is None:
            self.call_tool("get_psc_statements", {"company_number": number}, "code")

        parties = [(self.company.name, "company", None, None)]
        parties += [(o.name, o.entity_type, o.birth_year, o.birth_month) for o in self.company.officers]
        parties += [(p.name, p.entity_type, p.birth_year, p.birth_month)
                    for p in self.company.pscs if p.screenable]

        # A party counts as screened if a successful check used the same words,
        # the same entity type and (for people) the Companies House date of birth
        done = {(party_key(r.checked_name), r.entity_type, r.birth_year) for r in self.sanctions}
        for name, entity_type, year, month in parties:
            if (party_key(name), entity_type, year) in done:
                continue
            tool_input = {"name": name, "entity_type": entity_type}
            if year:
                tool_input.update(birth_year=year, birth_month=month)
            print(f"Code is screening {name} ({entity_type}), which the agent did not check")
            _, is_error, _ = self.call_tool("sanctions_check", tool_input, "code")
            if is_error:
                self.errors.append(f"Sanctions check failed for {name}")
            else:
                self.screened_by_code.append(name)
            done.add((party_key(name), entity_type, year))

        if self.exemptions is None:
            self.errors.append("PSC exemptions check failed")
        if self.statements is None:
            self.errors.append("PSC statements check failed")


def data_versions():
    try:
        meta = metadata()
    except Exception:
        meta = {}
    as_of = meta.get("data_as_of")
    age = data_age_days(as_of) if as_of else None
    loaded_lists = lists_screened(meta)
    return DataVersions(
        sanctions_loaded_at=meta.get("loaded_at"),
        sanctions_data_as_of=as_of,
        sanctions_data_age_days=age,
        sanctions_data_stale=age is None or age > SANCTIONS["stale_after_days"],
        lists_screened=loaded_lists,
        lists_config_mismatch=sorted(loaded_lists) != sorted(SANCTIONS["allowed_datasets"]),
        companies_house_fetched_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )


def findings_for_narrative(run, risk, versions):
    def match_summary(m):
        return {"matched_name": m.matched_name, "entity_id": m.entity_id, "countries": m.countries,
                "lists": m.lists,
                "score": m.final_score, "tier": m.tier, "why": m.tier_reason,
                "matched_words": m.matched_tokens, "sanctions": m.sanctions[:200]}

    return {
        "input": run.user_input,
        "search": run.search.model_dump() if run.search else None,
        "company": run.company.model_dump() if run.company else None,
        "psc_exemptions": run.exemptions.model_dump() if run.exemptions else None,
        "psc_statements": run.statements.model_dump() if run.statements else None,
        "sanctions_checks": [
            {"name": r.checked_name, "entity_type": r.entity_type, "birth_year": r.birth_year,
             "birth_month": r.birth_month,
             "matches": [match_summary(m) for m in r.strong_matches + r.possible_matches + r.weak_matches]}
            for r in run.sanctions
        ],
        "screened_by_code_because_agent_skipped": run.screened_by_code,
        "failed_checks": run.errors,
        "rating_set_by_code": risk.rating,
        "rating_reasons": [r.model_dump() for r in risk.reasons],
        "sanctions_data": versions.model_dump(),
    }


def write_narrative(client, findings):
    response = client.messages.create(
        model=MODEL,
        max_tokens=1500,
        system=narrative_system,
        messages=[{"role": "user", "content": json.dumps(findings)}],
    )
    return "\n".join(b.text for b in response.content if b.type == "text").strip()


def render(report: KYBReport):
    """The report text. Everything above the narrative comes from code, not the LLM."""
    v = report.data_versions
    lines = [f"=== KYB SCREENING REPORT (run #{report.run_id}) ===", f"Input: {report.input}"]
    c = report.company
    if c:
        lines.append(f"Company: {c.name} ({c.company_number}), status {c.status}, type {c.company_type}, "
                     f"incorporated {c.date_of_creation}")
        lines.append(f"Officers screened: {len(c.officers)} current ({c.resigned_officers_skipped} resigned skipped). "
                     f"PSCs: {len(c.pscs)} current ({c.ceased_pscs_skipped} ceased skipped).")
        if report.exemptions:
            lines.append(f"PSC exemption: {'yes' if report.exemptions.psc_exempt else 'no'}"
                         + "".join(f"; {e.exemption_type} from {e.exempt_from}"
                                   for e in report.exemptions.exemptions if e.active))
        if report.psc_statements:
            lines.append("PSC statements: " + (", ".join(s.statement for s in report.psc_statements.active_statements)
                                               or "none"))
    else:
        lines.append("Company: not identified")
    lines.append(f"Sanctions data: OpenSanctions as of {v.sanctions_data_as_of} "
                 f"(loaded {v.sanctions_loaded_at}, {v.sanctions_data_age_days} days old)")
    lines.append("Lists screened: " + ("; ".join(v.lists_screened) or "unknown"))
    if v.lists_config_mismatch:
        lines.append("WARNING: config.toml allowed_datasets differs from the lists in data/sanctions.db. "
                     "Run load_sanctions.py.")
    if v.sanctions_data_stale:
        lines.append(f"WARNING: sanctions data is more than {SANCTIONS['stale_after_days']} days old. "
                     "Download a fresh targets.simple.csv and run load_sanctions.py.")

    if report.risk.rating == "NOT ACTIVE":
        headline = "OUTCOME: NOT ACTIVE   (company is not active, so no risk rating; set by rules in risk.py)"
    else:
        headline = f"RISK RATING: {report.risk.rating}   (set by rules in risk.py, {report.risk.points} points)"
    lines += ["", headline, "Reasons:"]
    lines += [f"  - [{r.rule}] {r.description}: {r.evidence} ({r.effect})" for r in report.risk.reasons]

    lines += ["", "Sanctions results:"]
    for r in report.sanctions_results:
        dob = f", born {r.birth_year}-{r.birth_month:02d}" if r.birth_year and r.birth_month else ""
        hits = r.strong_matches + r.possible_matches + r.weak_matches
        lines.append(f"  {r.checked_name} ({r.entity_type}{dob}): "
                     + ("no matches" if not hits else f"{len(hits)} match(es)"))
        for m in hits:
            lines.append(f"      {m.tier.upper()}: {m.matched_name} [{m.entity_id}] score {m.final_score} "
                         f"(sort {m.token_sort_score}, set {m.token_set_score}), words {m.matched_tokens}; "
                         f"{m.tier_reason}; on: {', '.join(m.lists)}")
    if report.screened_by_code:
        lines.append("  Screened by code because the agent skipped them: " + ", ".join(report.screened_by_code))
    if report.errors:
        lines += ["", "Failed checks:"] + [f"  - {e}" for e in report.errors]

    lines += ["", "Narrative (written by Claude from the findings above):", report.narrative, "",
              f"Review status: pending. Record the outcome with: py audit.py review {report.run_id} cleared|escalated"]
    return "\n".join(lines)


def main():
    # Windows consoles default to cp1252, which crashes on names such as
    # "Čapek" or on characters like "—" in the report. Print as UTF-8 instead.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    client = anthropic.Anthropic(timeout=120, max_retries=3)

    company = input("Company name or number: ")
    run = Run(company)
    messages = [{"role": "user", "content": f"Run KYB screening on: {company}"}]

    for turn in range(20):
        response = client.messages.create(
            model=MODEL,
            max_tokens=4096,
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
                # Failures come back as is_error results instead of crashing the run
                content, is_error, _ = run.call_tool(block.name, block.input)

                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": content,
                    "is_error": is_error,
                })

        messages.append({"role": "user", "content": tool_results})

    if response.stop_reason != "end_turn":
        print(f"Agent stopped early (reason: {response.stop_reason}); code will finish the checks.")

    # From here on code takes over: fill any gaps, rate, then have Claude write the narrative
    run.complete_coverage()
    versions = data_versions()
    risk = assess(run.company, run.exemptions, run.statements, run.sanctions, run.errors)
    narrative = write_narrative(client, findings_for_narrative(run, risk, versions))

    report = KYBReport(
        run_id=run.run_id,
        input=company,
        generated_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        company=run.company,
        exemptions=run.exemptions,
        psc_statements=run.statements,
        sanctions_results=run.sanctions,
        screened_by_code=run.screened_by_code,
        errors=run.errors,
        risk=risk,
        data_versions=versions,
        narrative=narrative,
    )
    text = render(report)
    audit.finish_run(run.run_id, report, text)
    print(text)


if __name__ == "__main__":
    main()
