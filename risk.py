"""Deterministic risk rating. The LLM never sets or changes the rating.

Each rule in config.toml either adds points or sets an outcome directly:
  - points add up; >= high_points -> HIGH, >= medium_points -> MEDIUM, else LOW
  - outcomes (HIGH, REFER, INCOMPLETE) override the points band
When several apply, the most severe wins, in this order:
  LOW < MEDIUM < NOT ACTIVE < REFER < INCOMPLETE < HIGH
A confirmed sanctions hit (HIGH) is more important than an unfinished check,
which is more important than a possible match waiting for review. NOT ACTIVE
(dissolved, closed or being wound up) replaces the points bands, but never hides
a hit, a possible match or a failed check.
"""

from datetime import date

from config import RISK
from models import (CompanyDetails, ExemptionsResult, PSCStatementsResult, RiskReason, RiskResult,
                    SanctionsResult)

SEVERITY = {"LOW": 0, "MEDIUM": 1, "NOT ACTIVE": 2, "REFER": 3, "INCOMPLETE": 4, "HIGH": 5}


def months_between(start, end):
    return (end.year - start.year) * 12 + (end.month - start.month) - (end.day < start.day)


def _match_text(result, m):
    return (f"'{result.checked_name}' ~ '{m.matched_name}' ({m.entity_id}, score {m.final_score}, "
            f"{m.tier_reason})")


def assess(company: CompanyDetails | None,
           exemptions: ExemptionsResult | None,
           statements: PSCStatementsResult | None,
           sanctions_results: list[SanctionsResult],
           errors: list[str] | None = None,
           today: date | None = None,
           config: dict = RISK) -> RiskResult:
    today = today or date.today()
    rules = config["rules"]
    reasons: list[RiskReason] = []
    points = 0
    outcomes = []

    def trigger(rule_id, evidence):
        nonlocal points
        rule = rules[rule_id]
        if "outcome" in rule:
            outcomes.append(rule["outcome"])
            effect = f"sets {rule['outcome']}"
        else:
            points += rule.get("points", 0)
            effect = f"+{rule.get('points', 0)} points"
        reasons.append(RiskReason(rule=rule_id, description=rule["description"], effect=effect, evidence=evidence))

    # --- could the screening be completed?
    for e in errors or []:
        trigger("screening_incomplete", e)
    if company is None:
        trigger("screening_incomplete", "No company was identified, so no company checks ran")

    # --- sanctions
    for r in sanctions_results:
        for m in r.strong_matches:
            trigger("sanctions_strong", _match_text(r, m))
        for m in r.possible_matches:
            trigger("sanctions_possible", _match_text(r, m))
        for m in r.weak_matches:
            trigger("sanctions_weak", _match_text(r, m))

    # --- company profile
    if company is not None:
        if company.status in rules["status_not_active"]["statuses"]:
            trigger("status_not_active", f"Company status is '{company.status}'")
        if company.status in rules["status_insolvency"]["statuses"]:
            trigger("status_insolvency", f"Company status is '{company.status}'")
        if company.has_insolvency_history or company.has_been_liquidated:
            trigger("insolvency_history", "Companies House reports insolvency history"
                    + (" and a past liquidation" if company.has_been_liquidated else ""))
        if company.accounts_overdue:
            trigger("accounts_overdue", "Companies House marks the accounts as overdue")
        if company.confirmation_statement_overdue:
            trigger("confirmation_statement_overdue", "Companies House marks the confirmation statement as overdue")
        if company.date_of_creation:
            created = date.fromisoformat(company.date_of_creation)
            age = months_between(created, today)
            if age < config["recent_incorporation_months"]:
                trigger("recently_incorporated", f"Incorporated {company.date_of_creation} ({age} months ago)")
        if company.registered_office_is_in_dispute:
            trigger("registered_office_in_dispute", "Companies House flags the registered office as in dispute")
        if company.undeliverable_registered_office_address:
            trigger("registered_office_undeliverable", "Companies House flags the registered office as undeliverable")

        no_pscs = not company.pscs and not company.has_super_secure_pscs
        exempt = exemptions is not None and exemptions.psc_exempt
        has_statement = statements is not None and bool(statements.active_statements)
        if no_pscs and not exempt and not has_statement:
            if exemptions is None or statements is None:
                trigger("screening_incomplete", "PSC exemptions or statements were not checked")
            else:
                trigger("no_psc_transparency", "0 current PSCs, no active PSC exemption, no active PSC statement")

    if points >= config["high_points"]:
        band = "HIGH"
    elif points >= config["medium_points"]:
        band = "MEDIUM"
    else:
        band = "LOW"
    # NOT ACTIVE replaces the points band (a dissolved company is not "HIGH" for
    # overdue filings); outcomes that set a rating directly still apply
    candidates = outcomes if "NOT ACTIVE" in outcomes else [band] + outcomes
    rating = max(candidates, key=SEVERITY.get)

    if not reasons:
        reasons.append(RiskReason(rule="none", description="No risk rules triggered", effect="LOW",
                                  evidence="All checks completed with no findings"))
    return RiskResult(rating=rating, points=points, reasons=reasons)
