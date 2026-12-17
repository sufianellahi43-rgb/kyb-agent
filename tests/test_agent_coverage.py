"""The code, not the LLM, guarantees every party is screened with its date of birth."""

import pytest

import audit
import kyb_agent
from models import PSC, CompanyDetails, ExemptionsResult, Officer, PSCStatementsResult
from sanctions import screen_name


@pytest.fixture
def run(tmp_path, monkeypatch, sanctions_db):
    monkeypatch.setattr(audit, "AUDIT_DB", tmp_path / "audit.db")
    details = CompanyDetails(
        company_number="01234567", name="Sberbank Capital LLC", status="active",
        officers=[Officer(name="SIDOROV, Ivan Petrovich", role="director", birth_year=1965, birth_month=11,
                          entity_type="person")],
        pscs=[PSC(name="Parent Ltd", kind="corporate-entity-person-with-significant-control",
                  entity_type="company", screenable=True),
              PSC(kind="super-secure-person-with-significant-control", entity_type="person", screenable=False)])
    fakes = {
        "get_company_details": lambda company_number: details,
        "get_psc_exemptions": lambda company_number: ExemptionsResult(company_number=company_number,
                                                                      psc_exempt=False),
        "get_psc_statements": lambda company_number: PSCStatementsResult(company_number=company_number),
        "sanctions_check": lambda name, entity_type, birth_year=None, birth_month=None: screen_name(
            name, entity_type, birth_year, birth_month, db_path=sanctions_db),
    }
    monkeypatch.setattr(kyb_agent, "tool_functions", fakes)
    return kyb_agent.Run("test")


def test_dob_filled_in_when_agent_omits_it(run):
    run.call_tool("get_company_details", {"company_number": "01234567"})
    run.call_tool("sanctions_check", {"name": "Ivan Petrovich Sidorov", "entity_type": "person"})
    result = run.sanctions[0]
    assert (result.birth_year, result.birth_month) == (1965, 11)
    assert [m.entity_id for m in result.strong_matches] == ["P-IVAN"]


def test_code_screens_parties_the_agent_skipped(run):
    run.call_tool("get_company_details", {"company_number": "01234567"})
    run.complete_coverage()
    checked = {r.checked_name for r in run.sanctions}
    assert checked == {"Sberbank Capital LLC", "SIDOROV, Ivan Petrovich", "Parent Ltd"}  # not the super-secure PSC
    assert run.exemptions is not None and run.statements is not None
    assert run.errors == []

    con = audit.connect()
    by_code = con.execute("SELECT COUNT(*) FROM tool_calls WHERE called_by = 'code'").fetchone()[0]
    assert by_code == 5  # exemptions, statements and three sanctions checks


def test_not_active_company_is_still_fully_screened(run):
    from risk import assess
    run.call_tool("get_company_details", {"company_number": "01234567"})
    run.company.status = "dissolved"
    run.complete_coverage()
    assert {r.checked_name for r in run.sanctions} == {"Sberbank Capital LLC", "SIDOROV, Ivan Petrovich",
                                                       "Parent Ltd"}
    # The company name is an exact hit, so the hit outranks NOT ACTIVE
    risk = assess(run.company, run.exemptions, run.statements, run.sanctions, run.errors)
    assert risk.rating == "HIGH" and "status_not_active" in [r.rule for r in risk.reasons]


def test_failed_tool_is_recorded_not_raised(run, monkeypatch):
    def boom(company_number):
        raise RuntimeError("Companies House returned 500")
    monkeypatch.setitem(kyb_agent.tool_functions, "get_psc_exemptions", boom)
    content, is_error, _ = run.call_tool("get_psc_exemptions", {"company_number": "01234567"})
    assert is_error and "500" in content
