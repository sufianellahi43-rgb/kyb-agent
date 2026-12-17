from datetime import date

import pytest

from models import (PSC, CompanyDetails, Exemption, ExemptionsResult, PSCStatement, PSCStatementsResult,
                    SanctionsMatch, SanctionsResult)
from risk import assess

TODAY = date(2026, 12, 17)


def company(**overrides):
    base = dict(company_number="01234567", name="CLEAN LTD", status="active", company_type="ltd",
                date_of_creation="2010-01-01",
                pscs=[PSC(name="Jane Doe", kind="individual-person-with-significant-control",
                          entity_type="person", screenable=True)])
    return CompanyDetails(**{**base, **overrides})


NO_EXEMPTION = ExemptionsResult(company_number="01234567", exemptions=[], psc_exempt=False)
NO_STATEMENTS = PSCStatementsResult(company_number="01234567")


def sanctions(tier=None):
    r = SanctionsResult(checked_name="Jane Doe", entity_type="person", threshold=88,
                        data_loaded_at="x", data_as_of="2026-12-17T00:00:00")
    if tier:
        m = SanctionsMatch(matched_name="Jane Doe", entity_id="Q1", list_schema="Person", countries="ru",
                           sanctions="", match_type="exact", token_sort_score=100, token_set_score=100,
                           final_score=100, matched_tokens=["jane=jane", "doe=doe"], tier=tier, tier_reason="t")
        getattr(r, f"{tier}_matches").append(m)
    return r


def rate(c=None, ex=NO_EXEMPTION, st=NO_STATEMENTS, sanc=None, errors=None):
    return assess(c if c is not None else company(), ex, st, sanc or [sanctions()], errors, today=TODAY)


def rules(result):
    return [r.rule for r in result.reasons]


def test_clean_company_is_low():
    r = rate()
    assert r.rating == "LOW" and r.points == 0 and rules(r) == ["none"]


def test_strong_sanctions_match_is_high():
    r = rate(sanc=[sanctions("strong")])
    assert r.rating == "HIGH" and "sanctions_strong" in rules(r)


def test_possible_match_is_refer():
    r = rate(sanc=[sanctions("possible")])
    assert r.rating == "REFER" and "sanctions_possible" in rules(r)


def test_weak_match_is_listed_but_does_not_change_rating():
    r = rate(sanc=[sanctions("weak")])
    assert r.rating == "LOW" and "sanctions_weak" in rules(r)


@pytest.mark.parametrize("status", ["dissolved", "liquidation", "closed", "converted-closed", "removed"])
def test_non_active_company_gets_not_active(status):
    r = rate(company(status=status))
    assert r.rating == "NOT ACTIVE" and "status_not_active" in rules(r)


@pytest.mark.parametrize("status", ["administration", "receivership", "voluntary-arrangement",
                                    "insolvency-proceedings"])
def test_insolvent_but_trading_company_is_high(status):
    r = rate(company(status=status))
    assert r.rating == "HIGH" and "status_insolvency" in rules(r)


def test_not_active_replaces_points_band():
    # Overdue filings and no PSCs would be HIGH on points (70), but a dissolved
    # company gets NOT ACTIVE, with the reasons still listed
    r = rate(company(status="dissolved", accounts_overdue=True, confirmation_statement_overdue=True, pscs=[]))
    assert r.rating == "NOT ACTIVE" and r.points == 70
    assert {"accounts_overdue", "confirmation_statement_overdue", "no_psc_transparency"} <= set(rules(r))


def test_strong_hit_on_not_active_company_is_high():
    r = rate(company(status="dissolved"), sanc=[sanctions("strong")])
    assert r.rating == "HIGH" and {"status_not_active", "sanctions_strong"} <= set(rules(r))


def test_possible_match_on_not_active_company_is_refer():
    r = rate(company(status="dissolved"), sanc=[sanctions("possible")])
    assert r.rating == "REFER"


def test_failed_check_on_not_active_company_is_incomplete():
    r = rate(company(status="liquidation"), errors=["Sanctions check failed for Jane Doe"])
    assert r.rating == "INCOMPLETE"


def test_weak_match_on_not_active_company_stays_not_active():
    assert rate(company(status="dissolved"), sanc=[sanctions("weak")]).rating == "NOT ACTIVE"


def test_insolvency_history_adds_points():
    r = rate(company(has_insolvency_history=True))
    assert r.points == 30 and r.rating == "MEDIUM" and "insolvency_history" in rules(r)


def test_overdue_accounts_is_medium():
    r = rate(company(accounts_overdue=True))
    assert r.rating == "MEDIUM" and rules(r) == ["accounts_overdue"]


def test_overdue_confirmation_statement_is_medium():
    r = rate(company(confirmation_statement_overdue=True))
    assert r.rating == "MEDIUM" and rules(r) == ["confirmation_statement_overdue"]


def test_recent_incorporation():
    assert "recently_incorporated" in rules(rate(company(date_of_creation="2026-03-01")))
    assert "recently_incorporated" not in rules(rate(company(date_of_creation="2025-11-01")))


def test_registered_office_flags():
    assert "registered_office_in_dispute" in rules(rate(company(registered_office_is_in_dispute=True)))
    assert "registered_office_undeliverable" in rules(
        rate(company(undeliverable_registered_office_address=True)))


def test_points_add_up_to_high():
    r = rate(company(accounts_overdue=True, confirmation_statement_overdue=True,
                     registered_office_is_in_dispute=True))
    assert r.points == 65 and r.rating == "HIGH"


def test_no_psc_transparency():
    r = rate(company(pscs=[]))
    assert "no_psc_transparency" in rules(r) and r.rating == "MEDIUM"


def test_psc_exemption_or_statement_clears_no_psc_rule():
    exempt = ExemptionsResult(company_number="01234567", psc_exempt=True, exemptions=[
        Exemption(exemption_type="psc-exempt-as-trading-on-uk-regulated-market", exempt_from="2018-06-18",
                  active=True)])
    assert "no_psc_transparency" not in rules(rate(company(pscs=[]), ex=exempt))
    statement = PSCStatementsResult(company_number="01234567", active_statements=[
        PSCStatement(statement="no-individual-or-entity-with-signficant-control")])
    assert "no_psc_transparency" not in rules(rate(company(pscs=[]), st=statement))


def test_failed_check_is_incomplete():
    r = rate(errors=["Sanctions check failed for Jane Doe"])
    assert r.rating == "INCOMPLETE" and "screening_incomplete" in rules(r)


def test_no_company_is_incomplete():
    r = assess(None, None, None, [], today=TODAY)
    assert r.rating == "INCOMPLETE"


def test_strong_match_outranks_incomplete_and_refer():
    r = rate(sanc=[sanctions("strong"), sanctions("possible")], errors=["something failed"])
    assert r.rating == "HIGH"


def test_every_reason_names_its_rule():
    r = rate(company(accounts_overdue=True, has_insolvency_history=True), sanc=[sanctions("possible")])
    assert all(reason.rule and reason.evidence and reason.effect for reason in r.reasons)
