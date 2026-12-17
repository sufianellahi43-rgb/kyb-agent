from pathlib import Path

import pytest

from sanctions import SanctionsDBMissing, dob_tier, parse_birth_dates, score_names, screen_name


def all_ids(result):
    return [m.entity_id for m in result.strong_matches + result.possible_matches + result.weak_matches]


def first(result):
    return (result.strong_matches + result.possible_matches + result.weak_matches)[0]


# ---------------------------------------------------------------- name variations

@pytest.mark.parametrize("query", [
    "Ivan Petrovich Sidorov",            # exact
    "Sidorov Ivan Petrovich",            # reordered
    "SIDOROV, Ivan",                     # alias, Companies House style
    "Ivan Sidorov",                      # middle name removed
    "Ivan Alexander Petrovich Sidorov",  # extra middle name
    "Ivan Petrovich Sidorv",             # one typo
])
def test_person_variations_match(sanctions_db, query):
    assert "P-IVAN" in all_ids(screen_name(query, "person", db_path=sanctions_db))


def test_middle_names_removed_from_long_name(sanctions_db):
    r = screen_name("Ahmed Sultan", "person", db_path=sanctions_db)
    assert all_ids(r) == ["P-AHMED"]
    assert first(r).token_set_score == 100


def test_accents_removed_matches(sanctions_db):
    assert "P-JOSE" in all_ids(screen_name("Jose Muller Garcia", "person", db_path=sanctions_db))


def test_company_suffix_change_and_alias(sanctions_db):
    assert all_ids(screen_name("Sberbank Capital Limited", "company", db_path=sanctions_db)) == ["C-SBER"]
    assert all_ids(screen_name("Sberbank Kapital", "company", db_path=sanctions_db)) == ["C-SBER"]


def test_typo_in_only_distinctive_word(sanctions_db):
    # 'rostselash' is not a list word, so blocking must borrow 'rostselmash'
    assert all_ids(screen_name("PAO ROSTSELASH", "company", db_path=sanctions_db)) == ["C-ROST"]


# ---------------------------------------------------------------- rules that stop false positives

def test_single_token_list_name_needs_exact_match(sanctions_db):
    assert all_ids(screen_name("Madonna", "person", db_path=sanctions_db)) == ["P-MADONNA"]
    assert all_ids(screen_name("Madonna Smith", "person", db_path=sanctions_db)) == []


def test_person_needs_two_matching_words(sanctions_db):
    # Shares only the first name
    assert all_ids(screen_name("Ivan Jones", "person", db_path=sanctions_db)) == []


def test_token_set_cannot_give_100_from_one_shared_word():
    from rapidfuzz import fuzz
    assert fuzz.token_set_ratio("sberbank", "sberbank capital") == 100  # what rapidfuzz alone says
    assert score_names("sberbank", "sberbank capital", "company") is None  # one shared word: rejected
    # Two shared generic words, but the distinctive word "acs" is unmatched:
    # token_set is not trusted, so the score stays below the threshold
    s = score_names("property management acs", "pacific real estate property management company", "company")
    assert s["set"] > 88 and s["final"] < 88


def test_companies_sharing_one_word_do_not_match(sanctions_db):
    assert all_ids(screen_name("Logistics AB Limited", "company", db_path=sanctions_db)) == []


def test_entity_type_filters_schemas(sanctions_db):
    # The vessel with the same name must not appear; a person query never returns companies
    assert all_ids(screen_name("Ivan Petrovich Sidorov", "person", db_path=sanctions_db)) == ["P-IVAN"]
    assert all_ids(screen_name("Ivan Petrovich Sidorov", "company", db_path=sanctions_db)) == []
    assert all_ids(screen_name("Sberbank Capital", "person", db_path=sanctions_db)) == []


def test_clean_name_returns_message(sanctions_db):
    r = screen_name("Greenfield Bakery Ltd", "company", db_path=sanctions_db)
    assert all_ids(r) == [] and "No sanctions matches" in r.message
    assert r.data_as_of == "2026-12-17T07:30:05"


def test_match_explains_why(sanctions_db):
    m = first(screen_name("Sidorov Ivan Petrovich", "person", db_path=sanctions_db))
    assert m.token_sort_score == 100
    assert sorted(m.matched_tokens) == ["ivan=ivan", "petrovich=petrovich", "sidorov=sidorov"]
    assert m.match_type == "fuzzy" and m.final_score == 100


def test_missing_db_raises(tmp_path):
    with pytest.raises(SanctionsDBMissing, match="load_sanctions.py"):
        screen_name("x", "person", db_path=tmp_path / "nope.db")


# ---------------------------------------------------------------- date of birth

def test_parse_birth_dates():
    assert parse_birth_dates("1965-11-03;1966;bad") == [(1965, 11), (1966, None)]
    assert parse_birth_dates("") == []


@pytest.mark.parametrize("list_dob, year, month, tier", [
    ("1965-11-03", 1965, 11, "strong"),     # year and month agree
    ("1965", 1965, 11, "strong"),           # list has year only, year agrees
    ("1965-11-03", 1965, None, "strong"),   # we have year only
    ("1965-11-03", 1965, 4, "weak"),        # month conflicts
    ("1965-11-03", 1972, 11, "weak"),       # year conflicts
    ("1980-05-01;1981", 1981, 2, "strong"),  # any of several list dates may agree
    ("", 1965, 11, "possible"),             # nothing on the list to compare
    ("1965-11-03", None, None, "possible"),  # no DOB supplied
])
def test_dob_tier_person(list_dob, year, month, tier):
    assert dob_tier("person", False, list_dob, year, month)[0] == tier


def test_dob_tier_company():
    assert dob_tier("company", True, "", None, None)[0] == "strong"
    assert dob_tier("company", False, "", None, None)[0] == "possible"


def test_dob_sorts_matches_and_keeps_weak(sanctions_db):
    strong = screen_name("Ivan Sidorov", "person", 1965, 11, db_path=sanctions_db)
    assert [m.entity_id for m in strong.strong_matches] == ["P-IVAN"]

    weak = screen_name("Ivan Sidorov", "person", 1990, 1, db_path=sanctions_db)
    assert weak.strong_matches == [] and [m.entity_id for m in weak.weak_matches] == ["P-IVAN"]
    assert "conflicts" in weak.weak_matches[0].tier_reason

    possible = screen_name("Ahmed Sultan", "person", 1970, 1, db_path=sanctions_db)
    assert [m.entity_id for m in possible.possible_matches] == ["P-AHMED"]


def test_title_in_query_still_matches(sanctions_db):
    assert "P-IVAN" in all_ids(screen_name("Mr Ivan Sidorov", "person", db_path=sanctions_db))


def test_data_age_for_stale_warning():
    from datetime import datetime, timezone
    from sanctions import data_age_days
    now = datetime(2026, 12, 20, 7, 30, 5, tzinfo=timezone.utc)
    assert data_age_days("2026-12-17T07:30:05", now) == 3.0   # > 2 days -> report warns
    assert data_age_days("", now) is None


# ---------------------------------------------------------------- which lists are screened

def test_entity_only_on_unscreened_list_is_not_loaded(sanctions_db):
    assert all_ids(screen_name("John Stewart Kennedy", "person", db_path=sanctions_db)) == []


def test_match_shows_only_screened_lists(sanctions_db):
    r = screen_name("Ivan Petrovich Sidorov", "person", db_path=sanctions_db)
    assert r.lists_screened == ["UK FCDO Sanctions List", "UN Security Council Consolidated Sanctions"]
    assert first(r).lists == ["UK FCDO Sanctions List"]  # Belgian list is stored but not shown
    assert all_ids(screen_name("Abdul Rahman Yasin", "person", db_path=sanctions_db)) == ["P-UN"]


def test_dataset_column_kept_on_every_row(sanctions_db):
    import sqlite3
    con = sqlite3.connect(sanctions_db)
    assert con.execute("SELECT COUNT(*) FROM names WHERE dataset IS NULL OR dataset = ''").fetchone()[0] == 0
    assert con.execute("SELECT DISTINCT dataset FROM names WHERE entity_id = 'P-IVAN'").fetchone()[0] == \
        "UK FCDO Sanctions List;Belgian Financial Sanctions"


def test_misspelt_allowed_dataset_is_rejected(tmp_path, sanctions_db):
    import load_sanctions
    csv_path = Path(sanctions_db).parent / "targets.simple.csv"
    with pytest.raises(SystemExit, match="check spelling"):
        load_sanctions.build_db(csv_path, tmp_path / "x.db", allowed_datasets=["UK FCDO Sanction List"],
                                verbose=False)
