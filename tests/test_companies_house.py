from datetime import date

import pytest

import companies_house as ch


class FakeResponse:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body or {}, headers or {}
        self.ok = 200 <= status < 300

    def json(self):
        return self._body


@pytest.fixture
def fake_api(monkeypatch):
    """Replace HTTP calls with a queue of canned responses per path."""
    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "test")
    responses, calls = {}, []

    def get(url, params=None, auth=None, timeout=None):
        assert timeout == ch.TIMEOUT  # every request must have a timeout
        path = url.replace(ch.CH_BASE, "")
        calls.append((path, params))
        return responses[path].pop(0)

    monkeypatch.setattr(ch._session, "get", get)
    return responses, calls


def test_retries_429_with_backoff(fake_api):
    responses, calls = fake_api
    responses["/x"] = [FakeResponse(429), FakeResponse(429, headers={"Retry-After": "3"}), FakeResponse(200, {"a": 1})]
    waits = []
    assert ch.ch_get("/x", sleep=waits.append) == {"a": 1}
    assert waits == [1, 3.0]  # 2**0, then Retry-After
    assert len(calls) == 3


def test_gives_up_after_max_retries(fake_api):
    responses, _ = fake_api
    responses["/x"] = [FakeResponse(429)] * ch.MAX_RETRIES
    with pytest.raises(RuntimeError, match="rate limiting"):
        ch.ch_get("/x", sleep=lambda s: None)


def test_404_means_nothing_there(fake_api):
    responses, _ = fake_api
    responses["/company/01234567/persons-with-significant-control-statements"] = [FakeResponse(404)]
    assert ch.get_psc_statements("01234567").active_statements == []


def test_officers_paginated_and_resigned_skipped(fake_api):
    responses, calls = fake_api
    page1 = [{"name": f"P{i}, A", "officer_role": "director"} for i in range(100)]
    page2 = [{"name": "LATE, B", "officer_role": "director", "date_of_birth": {"year": 1980, "month": 2}},
             {"name": "GONE, C", "officer_role": "director", "resigned_on": "2020-01-01"},
             {"name": "HOLDCO LTD", "officer_role": "corporate-director"}]
    responses["/company/01234567"] = [FakeResponse(200, {"company_name": "X LTD", "company_status": "active",
                                                         "accounts": {"overdue": True}})]
    responses["/company/01234567/officers"] = [FakeResponse(200, {"items": page1, "total_results": 103}),
                                               FakeResponse(200, {"items": page2, "total_results": 103})]
    responses["/company/01234567/persons-with-significant-control"] = [FakeResponse(200, {"items": [
        {"name": "Parent Ltd", "kind": "corporate-entity-person-with-significant-control"},
        {"name": "Old Owner", "kind": "individual-person-with-significant-control", "ceased_on": "2019-01-01"},
        {"kind": "super-secure-person-with-significant-control"},
    ], "total_results": 3})]

    d = ch.get_company_details("1234567")
    assert len(d.officers) == 102 and d.resigned_officers_skipped == 1
    assert d.officers[100].birth_year == 1980 and d.officers[100].birth_month == 2
    assert d.officers[101].entity_type == "company"
    assert [p.entity_type for p in d.pscs] == ["company", "company"]
    assert [p.screenable for p in d.pscs] == [True, False]
    assert d.ceased_pscs_skipped == 1 and d.accounts_overdue
    assert calls[2][1] == {"items_per_page": 100, "start_index": 100}


def test_exemption_active_and_expired(fake_api):
    responses, _ = fake_api
    responses["/company/00445790/exemptions"] = [FakeResponse(200, {"exemptions": {
        "a": {"exemption_type": "disclosure-transparency-rules-chapter-five-applies",
              "items": [{"exempt_from": "2017-06-07", "exempt_to": "2023-02-02"}]},
        "b": {"exemption_type": "psc-exempt-as-trading-on-uk-regulated-market",
              "items": [{"exempt_from": "2018-06-18"}]}}})]
    r = ch.get_psc_exemptions("00445790", today=date(2026, 12, 17))
    assert [e.active for e in r.exemptions] == [False, True] and r.psc_exempt


def test_search_prefers_exact_and_flags_ambiguous(fake_api):
    responses, _ = fake_api
    items = [{"title": "ACME WIDGETS LTD", "company_number": "1"}, {"title": "ACME LTD", "company_number": "2"}]
    responses["/search/companies"] = [FakeResponse(200, {"items": items}), FakeResponse(200, {"items": items})]
    assert ch.search_company("Acme Limited").selected.company_number == "2"
    r = ch.search_company("Acme Holdings")
    assert r.ambiguous and r.selected is None and len(r.candidates) == 2


@pytest.mark.parametrize("raw, expected", [
    ("00445790", "00445790"), ("445790", "00445790"), ("sc 095000", "SC095000"),
    ("Tesco", None), ("123", None),
])
def test_clean_company_number(raw, expected):
    assert ch.clean_company_number(raw) == expected
