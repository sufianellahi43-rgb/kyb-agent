"""Screen a name against the local OpenSanctions database (data/sanctions.db).

How a check works
  1. Normalise the name (matching.normalise) and split it into words.
  2. Blocking: find candidate list names that share at least one meaningful word
     with the query, using the tokens table. Very common words ("al", "company",
     "muhammad"...) are skipped so the candidate list stays small.
  3. Scoring: compare each candidate with token_sort_ratio and token_set_ratio,
     plus a word-by-word alignment that says which words actually matched.
  4. Rules: people need two matching words (or an exact single-word name);
     token_set_ratio only counts when two or more words matched.
  5. Date of birth sorts each person match into strong / possible / weak.
"""

import json
import sqlite3
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from rapidfuzz import fuzz, process

from config import SANCTIONS
from matching import SUFFIXES, normalise, normalise_person, tokens
from models import SanctionsMatch, SanctionsResult

DB_PATH = Path(__file__).resolve().parent / "data" / "sanctions.db"

# Words never used for blocking: legal forms and filler words that say nothing
# about who an entity is. Very frequent words in the data are skipped too
# (see common_token_min_freq in config.toml).
BLOCKING_STOPWORDS = SUFFIXES | {
    "the", "and", "of", "for", "trading", "group", "company", "companies", "holding", "holdings",
    "international", "services", "ooo", "ao", "zao", "oao", "pao", "tov", "liability", "joint", "stock",
}

TIER_RANK = {"strong": 0, "possible": 1, "weak": 2}


class SanctionsDBMissing(RuntimeError):
    pass


@lru_cache(maxsize=4)
def _connect(db_path):
    con = sqlite3.connect(db_path, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def metadata(db_path=DB_PATH):
    con = _connect(str(db_path))
    return {row["key"]: row["value"] for row in con.execute("SELECT key, value FROM metadata")}


def lists_screened(meta):
    """The lists the database was actually built from (not just what config says)."""
    return json.loads(meta.get("allowed_datasets") or "[]")


def data_age_days(data_as_of, now=None):
    """Age of the sanctions data in days, or None if the date is unknown."""
    if not data_as_of:
        return None
    as_of = datetime.fromisoformat(data_as_of)
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return round((now - as_of).total_seconds() / 86400, 1)


# ---------------------------------------------------------------- word alignment

def align_tokens(query_tokens, list_tokens, min_ratio=None):
    """Pair each query word with at most one list word.

    Two words match if they are identical, or if both have 4+ letters and are at
    least min_ratio similar (so "petrvo" matches "petrov"). Returns the pairs.
    """
    min_ratio = SANCTIONS["token_match_ratio"] if min_ratio is None else min_ratio
    unused = list(list_tokens)
    pairs = []
    # Longest words first: they are the most distinctive
    for q in sorted(query_tokens, key=len, reverse=True):
        if q in unused:
            best, best_score = q, 100.0
        else:
            best, best_score = None, 0.0
            if len(q) >= 4:
                for c in unused:
                    if len(c) >= 4:
                        s = fuzz.ratio(q, c)
                        if s > best_score:
                            best, best_score = c, s
            if best_score < min_ratio:
                best = None
        if best is not None:
            unused.remove(best)
            pairs.append((q, best))
    return pairs


def score_names(query_norm, list_norm, entity_type):
    """Score one candidate. Returns None if a hard rule rules it out.

    final_score = the higher of token_sort_ratio and token_set_ratio, except that
    token_set_ratio is ignored unless at least two words matched. token_set_ratio
    gives 100 whenever one name's words are all inside the other ("sberbank" vs
    "sberbank capital"), which is right for a dropped middle name but wrong when
    the only shared word is one company word.
    """
    exact = query_norm == list_norm
    if exact:
        pairs = [(t, t) for t in tokens(query_norm)]
        return {"exact": True, "sort": 100.0, "set": 100.0, "final": 100.0, "pairs": pairs}

    # Exactly the same words in a different order ("Nadeem M" / "M Nadeem")
    if sorted(query_norm.split()) == sorted(list_norm.split()):
        pairs = [(t, t) for t in tokens(query_norm)]
        return {"exact": False, "sort": 100.0, "set": 100.0, "final": 100.0, "pairs": pairs}

    # Single letters (initials, the "A" of "S.A.") never count as matching words
    q_toks = [t for t in tokens(query_norm) if len(t) > 1]
    c_toks = [t for t in tokens(list_norm) if len(t) > 1]

    # A single-word name on either side must match exactly, otherwise a
    # one-word list entry like "Madonna" would match anyone sharing that word
    if entity_type == "person" and (len(q_toks) <= 1 or len(c_toks) <= 1):
        return None

    pairs = align_tokens(q_toks, c_toks)
    if entity_type == "person" and len(pairs) < 2:
        return None  # people need e.g. first name and surname to match
    if entity_type == "company" and max(len(q_toks), len(c_toks)) >= 2 and len(pairs) < 2:
        # Company names sharing only one word ("Logistics AB" vs "Abel
        # Logistics", "Logistics A+" vs "AM Logistics") can still score highly
        # on characters alone. One shared word is never enough.
        return None

    sort_score = fuzz.token_sort_ratio(query_norm, list_norm)
    set_score = fuzz.token_set_ratio(query_norm, list_norm)
    # token_set_ratio is only trusted when every word of the shorter name was
    # found in the longer one (a dropped or added middle name), and at least
    # two words matched. Otherwise a shared generic phrase like "property
    # management" would score 90+ while the distinctive word is ignored.
    shorter_fully_matched = len(pairs) == min(len(q_toks), len(c_toks))
    usable_set = set_score if len(pairs) >= 2 and shorter_fully_matched else 0.0
    final = max(sort_score, usable_set)
    return {"exact": False, "sort": sort_score, "set": set_score, "final": final, "pairs": pairs}


# ---------------------------------------------------------------- date of birth

def parse_birth_dates(cell):
    """'1965-11-03;1966' -> [(1965, 11), (1966, None)]"""
    out = []
    for part in (cell or "").split(";"):
        part = part.strip()
        if len(part) >= 4 and part[:4].isdigit():
            year = int(part[:4])
            month = int(part[5:7]) if len(part) >= 7 and part[5:7].isdigit() else None
            out.append((year, month))
    return out


def dob_tier(entity_type, exact, list_birth_dates, birth_year, birth_month):
    """Decide strong / possible / weak for one name match.

    People:
      strong    name matches and a list date of birth agrees with the one given
      possible  name matches but there is nothing to compare (no DOB on the list
                entry, or no DOB given)
      weak      name matches but every list date of birth conflicts
    Companies have no date of birth: an exact normalised name is strong, a fuzzy
    one is possible.
    """
    if entity_type == "company":
        if exact:
            return "strong", "exact company name match"
        return "possible", "similar company name, needs human review"

    dates = parse_birth_dates(list_birth_dates)
    if not dates:
        return "possible", "name matches; list entry has no date of birth to compare"
    if birth_year is None:
        return "possible", "name matches; no date of birth supplied to compare"

    for year, month in dates:
        if year == birth_year and (month is None or birth_month is None or month == birth_month):
            shown = f"{birth_year}-{birth_month:02d}" if birth_month else str(birth_year)
            return "strong", f"name and date of birth agree ({shown})"
    listed = ", ".join(f"{y}-{m:02d}" if m else str(y) for y, m in dates)
    return "weak", f"name matches but date of birth conflicts (list: {listed})"


# ---------------------------------------------------------------- blocking

def similar_list_words(word, con, cutoff, limit=3):
    """Up to `limit` list words that look like `word` (one typo away or so)."""
    first = word[0]
    rows = con.execute(
        "SELECT token, n FROM token_freq WHERE token >= ? AND token < ? AND length(token) BETWEEN ? AND ?",
        (first, chr(ord(first) + 1), len(word) - 2, len(word) + 2)).fetchall()
    candidates = {r["token"]: r["n"] for r in rows if r["n"] <= cutoff}
    found = process.extract(word, list(candidates), scorer=fuzz.ratio,
                            score_cutoff=SANCTIONS["token_match_ratio"], limit=limit)
    return [w for w, _score, _i in found]


def blocking_tokens(query_tokens, con):
    """Pick the words used to look up candidates.

    Normally every meaningful word that is not too common. If that leaves fewer
    than two words (e.g. "Mohammed Ali", or a typo in the only rare word), the
    rarest remaining words are added so the name is still checked.
    """
    cutoff = SANCTIONS["common_token_min_freq"]
    usable = [t for t in query_tokens if len(t) >= 2 and t not in BLOCKING_STOPWORDS]
    if not usable:
        return []
    marks = ",".join("?" * len(usable))
    freq = {r["token"]: r["n"] for r in con.execute(
        f"SELECT token, n FROM token_freq WHERE token IN ({marks})", usable)}

    chosen = [t for t in usable if 0 < freq.get(t, 0) <= cutoff]

    # A word that is not in the list at all is probably misspelt ("rostselash").
    # Borrow the closest real list words starting with the same letter instead.
    for t in usable:
        if t not in freq and len(t) >= 4:
            chosen += similar_list_words(t, con, cutoff)

    if len(chosen) < 2:
        # Add the rarest of the remaining known words, up to two in total
        rest = sorted((t for t in usable if t not in chosen and freq.get(t, 0) > 0), key=lambda t: freq[t])
        chosen += rest[: 2 - len(chosen)]
    return chosen


# ---------------------------------------------------------------- main entry point

def screen_name(name, entity_type, birth_year=None, birth_month=None, db_path=DB_PATH, threshold=None):
    """Screen one name. Returns a SanctionsResult (raises SanctionsDBMissing if no DB)."""
    if not Path(db_path).exists():
        raise SanctionsDBMissing(
            "data/sanctions.db not found. Run load_sanctions.py to build it from data/targets.simple.csv")
    if entity_type not in ("person", "company"):
        raise ValueError("entity_type must be 'person' or 'company'")

    con = _connect(str(db_path))
    meta = metadata(db_path)
    if threshold is None:
        threshold = SANCTIONS[f"{entity_type}_threshold"]
    screened = lists_screened(meta)

    query_norm = normalise_person(name) if entity_type == "person" else normalise(name)
    q_toks = tokens(query_norm)
    found = []

    if query_norm:
        block = blocking_tokens(q_toks, con)
        params = [entity_type, query_norm]
        sql = ("SELECT entity_id, name, name_norm, schema, countries, sanctions, birth_date, dataset FROM names "
               "WHERE entity_type = ? AND (name_norm = ?")
        if block:
            sql += f" OR name_id IN (SELECT name_id FROM tokens WHERE token IN ({','.join('?' * len(block))}))"
            params += block
        sql += ")"

        for row in con.execute(sql, params):
            s = score_names(query_norm, row["name_norm"], entity_type)
            if s is None or s["final"] < threshold:
                continue
            tier, reason = dob_tier(entity_type, s["exact"], row["birth_date"], birth_year, birth_month)
            found.append(SanctionsMatch(
                matched_name=row["name"],
                entity_id=row["entity_id"],
                list_schema=row["schema"],
                countries=row["countries"],
                sanctions=row["sanctions"],
                list_birth_dates=[d for d in (row["birth_date"] or "").split(";") if d],
                lists=[d for d in (row["dataset"] or "").split(";") if d in screened],
                match_type="exact" if s["exact"] else "fuzzy",
                token_sort_score=round(s["sort"], 1),
                token_set_score=round(s["set"], 1),
                final_score=round(s["final"], 1),
                matched_tokens=[f"{q}={c}" for q, c in s["pairs"]],
                tier=tier,
                tier_reason=reason,
            ))

    # Best first: strong before possible before weak, then by score. Keep one
    # hit per entity (its best alias), then the top few.
    found.sort(key=lambda m: (TIER_RANK[m.tier], -m.final_score))
    best = {}
    for m in found:
        best.setdefault(m.entity_id, m)
    top = list(best.values())[: SANCTIONS["max_matches"]]

    result = SanctionsResult(
        checked_name=name,
        entity_type=entity_type,
        birth_year=birth_year,
        birth_month=birth_month,
        strong_matches=[m for m in top if m.tier == "strong"],
        possible_matches=[m for m in top if m.tier == "possible"],
        weak_matches=[m for m in top if m.tier == "weak"],
        threshold=threshold,
        lists_screened=screened,
        more_matches_not_shown=max(0, len(best) - len(top)),
        data_loaded_at=meta.get("loaded_at", "unknown"),
        data_as_of=meta.get("data_as_of", ""),
    )
    if not top:
        result.message = (f"No sanctions matches found for '{name}' "
                          f"(OpenSanctions data as of {result.data_as_of or 'unknown'}).")
    return result
