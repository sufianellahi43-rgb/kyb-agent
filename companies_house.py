"""Companies House API calls used by the agent's tools.

Every request has a timeout, retries 429 (rate limit) and 5xx responses with
backoff, and treats 404 as "nothing there" rather than an error, because
Companies House returns 404 for e.g. a company with no PSC statements.
"""

import os
import re
import time
from datetime import date

import requests
from dotenv import load_dotenv

from matching import normalise
from models import (PSC, CompanyCandidate, CompanyDetails, Exemption, ExemptionsResult, Officer,
                    PSCStatement, PSCStatementsResult, SearchResult)

load_dotenv()

CH_BASE = "https://api.company-information.service.gov.uk"
TIMEOUT = 15          # seconds, for every request
MAX_RETRIES = 5
PAGE_SIZE = 100       # largest page Companies House allows for officers and PSCs

# 8 digits (00445790), or 2 letters + 6 digits (SC095000, NI012345, OC300001)
COMPANY_NUMBER = re.compile(r"^(?:[A-Z]{2}\d{6}|\d{8})$")

# Exemptions that remove the duty to report PSCs: every "psc-exempt-as-..." type
# (e.g. psc-exempt-as-trading-on-uk-regulated-market) plus companies subject to
# DTR5, which already disclose major shareholders to the market
def is_psc_exemption(exemption_type):
    return (exemption_type.startswith("psc-exempt")
            or exemption_type == "disclosure-transparency-rules-chapter-five-applies")

_session = requests.Session()


def _key():
    key = os.getenv("COMPANIES_HOUSE_API_KEY")
    if not key:
        raise RuntimeError("COMPANIES_HOUSE_API_KEY is not set")
    return key


def ch_get(path, params=None, sleep=time.sleep):
    """GET from Companies House. Returns JSON, or None for 404. Raises on other errors."""
    for attempt in range(MAX_RETRIES):
        try:
            r = _session.get(CH_BASE + path, params=params, auth=(_key(), ""), timeout=TIMEOUT)
        except requests.Timeout:
            if attempt == MAX_RETRIES - 1:
                raise RuntimeError(f"Companies House timed out for {path}")
            sleep(2 ** attempt)
            continue

        if r.status_code == 404:
            return None
        if r.status_code == 429 or r.status_code >= 500:
            # Back off: use Retry-After if given, otherwise 1, 2, 4, 8... seconds
            wait = r.headers.get("Retry-After")
            sleep(float(wait) if wait and wait.isdigit() else 2 ** attempt)
            continue
        if not r.ok:
            raise RuntimeError(f"Companies House returned {r.status_code} for {path}")
        return r.json()
    raise RuntimeError(f"Companies House still rate limiting or failing after {MAX_RETRIES} tries for {path}")


def ch_get_all(path):
    """Fetch every page of a list endpoint (officers, PSCs)."""
    items, start = [], 0
    while True:
        page = ch_get(path, {"items_per_page": PAGE_SIZE, "start_index": start})
        if not page:
            return items
        batch = page.get("items", [])
        items += batch
        start += len(batch)
        if not batch or start >= page.get("total_results", 0):
            return items


def clean_company_number(text):
    """'445790' -> '00445790', 'sc 095000' -> 'SC095000', otherwise None."""
    t = re.sub(r"\s", "", text or "").upper()
    if t.isdigit() and 6 <= len(t) <= 8:
        t = t.zfill(8)
    return t if COMPANY_NUMBER.match(t) else None


def _candidate(item):
    return CompanyCandidate(
        company_number=item.get("company_number"),
        name=item.get("title") or item.get("company_name"),
        status=item.get("company_status"),
        company_type=item.get("company_type") or item.get("type"),
        date_of_creation=item.get("date_of_creation"),
        address=item.get("address_snippet"),
    )


# ---------------------------------------------------------------- tools

def search_company(name):
    """Find a company by name or number. Picks one only if it is unambiguous."""
    number = clean_company_number(name)
    if number:
        profile = ch_get(f"/company/{number}")
        if profile:
            c = _candidate(profile)
            return SearchResult(query=name, selected=c, ambiguous=False, candidates=[c],
                                note="Input was a company number; company found.")
        return SearchResult(query=name, ambiguous=False, note=f"No company found with number {number}.")

    data = ch_get("/search/companies", {"q": name, "items_per_page": 20}) or {}
    candidates = [_candidate(i) for i in data.get("items", [])]
    if not candidates:
        return SearchResult(query=name, ambiguous=False, note="No companies found.")

    wanted = normalise(name)
    exact = [c for c in candidates if normalise(c.name) == wanted]
    if len(exact) == 1:
        return SearchResult(query=name, selected=exact[0], ambiguous=False, candidates=candidates[:5],
                            note="One company's name matches the input exactly (ignoring case, punctuation "
                                 "and suffixes like Ltd/PLC). Selected it.")
    if len(candidates) == 1:
        return SearchResult(query=name, selected=candidates[0], ambiguous=False, candidates=candidates,
                            note="Only one company found. Selected it.")
    options = exact if exact else candidates[:5]
    return SearchResult(
        query=name, ambiguous=True, candidates=options,
        note=("Several companies share this exact name." if exact else "No exact name match.")
        + " Do not guess: list these options and ask the user to rerun with a company number.")


def _dob(item):
    d = item.get("date_of_birth") or {}
    return d.get("year"), d.get("month")


def get_company_details(company_number):
    number = clean_company_number(company_number) or company_number
    profile = ch_get(f"/company/{number}")
    if profile is None:
        raise RuntimeError(f"No company found with number {number}")

    officers, resigned = [], 0
    for o in ch_get_all(f"/company/{number}/officers"):
        if o.get("resigned_on"):
            resigned += 1
            continue
        year, month = _dob(o)
        role = o.get("officer_role") or ""
        officers.append(Officer(
            name=o.get("name", ""), role=role, appointed_on=o.get("appointed_on"),
            birth_year=year, birth_month=month, nationality=o.get("nationality"),
            entity_type="company" if role.startswith("corporate") else "person",
        ))

    pscs, ceased = [], 0
    for p in ch_get_all(f"/company/{number}/persons-with-significant-control"):
        if p.get("ceased_on") or p.get("ceased"):
            ceased += 1
            continue
        kind = p.get("kind", "")
        year, month = _dob(p)
        ident = p.get("identification") or {}
        pscs.append(PSC(
            name=p.get("name"), kind=kind, notified_on=p.get("notified_on"),
            birth_year=year, birth_month=month, natures_of_control=p.get("natures_of_control", []),
            country_registered=ident.get("country_registered"),
            registration_number=ident.get("registration_number"),
            # Corporate entities and other legal persons are screened as companies
            entity_type="person" if kind.startswith("individual") else "company",
            screenable=bool(p.get("name")) and not kind.startswith("super-secure"),
        ))

    accounts = profile.get("accounts") or {}
    confirmation = profile.get("confirmation_statement") or {}
    address = profile.get("registered_office_address") or {}
    return CompanyDetails(
        company_number=number,
        name=profile.get("company_name", ""),
        status=profile.get("company_status"),
        company_type=profile.get("type"),
        date_of_creation=profile.get("date_of_creation"),
        jurisdiction=profile.get("jurisdiction"),
        registered_office=", ".join(v for v in address.values() if isinstance(v, str)) or None,
        sic_codes=profile.get("sic_codes", []),
        has_insolvency_history=bool(profile.get("has_insolvency_history")),
        has_been_liquidated=bool(profile.get("has_been_liquidated")),
        accounts_overdue=bool(accounts.get("overdue") or (accounts.get("next_accounts") or {}).get("overdue")),
        confirmation_statement_overdue=bool(confirmation.get("overdue")),
        registered_office_is_in_dispute=bool(profile.get("registered_office_is_in_dispute")),
        undeliverable_registered_office_address=bool(profile.get("undeliverable_registered_office_address")),
        has_super_secure_pscs=bool(profile.get("has_super_secure_pscs")),
        officers=officers,
        pscs=pscs,
        resigned_officers_skipped=resigned,
        ceased_pscs_skipped=ceased,
    )


def get_psc_exemptions(company_number, today=None):
    number = clean_company_number(company_number) or company_number
    data = ch_get(f"/company/{number}/exemptions") or {}
    today = (today or date.today()).isoformat()
    exemptions = []
    for group in (data.get("exemptions") or {}).values():
        for item in group.get("items", []):
            exempt_to = item.get("exempt_to")
            exemptions.append(Exemption(
                exemption_type=group.get("exemption_type", ""),
                exempt_from=item.get("exempt_from"),
                exempt_to=exempt_to,
                active=not exempt_to or exempt_to >= today,
            ))
    psc_exempt = any(e.active and is_psc_exemption(e.exemption_type) for e in exemptions)
    return ExemptionsResult(company_number=number, exemptions=exemptions, psc_exempt=psc_exempt)


def get_psc_statements(company_number):
    number = clean_company_number(company_number) or company_number
    # 404 here simply means the company has filed no PSC statements
    items = ch_get_all(f"/company/{number}/persons-with-significant-control-statements")
    active = [PSCStatement(statement=s.get("statement", ""), notified_on=s.get("notified_on"),
                           ceased_on=s.get("ceased_on")) for s in items if not s.get("ceased_on")]
    return PSCStatementsResult(company_number=number, active_statements=active,
                               ceased_statements=len(items) - len(active))
