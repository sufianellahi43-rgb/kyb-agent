"""Build the labelled sanctions test set.

    py eval/build_testset.py

Writes eval/testset_dev.json, eval/testset_test.json and eval/testset_test.sha256.

Positives: sanctioned names from data/sanctions.db (which only holds the lists in
allowed_datasets), each with realistic variations.
Negatives: real UK officer and company names from Companies House, plus harder
made-up names that share a first name or surname with sanctioned people.

Everything is split into "dev" (for tuning) and "test" (for the final report)
by base name, so variations of one entity never appear in both. The seed is
fixed; the files are in .gitignore because this script can rebuild them.
(Companies House data changes over time, so a rebuild months later can differ
slightly: the hash file records exactly which test set was reported on.)
"""

import hashlib
import json
import random
import re
import sqlite3
import sys
import unicodedata
from collections import Counter
from pathlib import Path

from anyascii import anyascii

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import companies_house as ch  # noqa: E402
from matching import normalise, normalise_person  # noqa: E402

DB_PATH = ROOT / "data" / "sanctions.db"
EVAL_DIR = Path(__file__).resolve().parent
DEV_PATH, TEST_PATH = EVAL_DIR / "testset_dev.json", EVAL_DIR / "testset_test.json"
HASH_PATH = EVAL_DIR / "testset_test.sha256"
SEED = 2027

N_PEOPLE, N_COMPANIES, N_ACCENTED = 130, 130, 60

MIDDLE_NAMES = ["James", "Ali", "Maria", "Alexander", "John", "Mohammed", "Anne", "David", "Ivan", "Lee"]
UK_FIRST = ["Oliver", "Amelia", "George", "Isla", "Harry", "Emily", "Jack", "Sophie", "Thomas", "Grace",
            "William", "Chloe", "James", "Lucy", "Daniel", "Hannah", "Samuel", "Ella", "Joseph", "Megan",
            "Charlotte", "Henry", "Freya", "Noah", "Poppy", "Arthur", "Evie", "Leo", "Ruby", "Oscar"]
UK_SURNAMES = ["Smith", "Jones", "Taylor", "Brown", "Williams", "Wilson", "Davies", "Evans", "Thomas", "Johnson",
               "Roberts", "Walker", "Wright", "Robinson", "Thompson", "White", "Hughes", "Edwards", "Green", "Hall",
               "Wood", "Harris", "Lewis", "Martin", "Jackson", "Clarke", "Clark", "Turner", "Hill", "Scott"]

UK_COMPANIES = [
    "Tesco PLC", "BP P.L.C.", "Unilever PLC", "HSBC Holdings PLC", "Barclays PLC",
    "Vodafone Group Public Limited Company", "GSK PLC", "AstraZeneca PLC", "Lloyds Banking Group PLC",
    "Rolls-Royce Holdings PLC", "BT Group PLC", "J Sainsbury PLC", "Marks and Spencer Group P.L.C.",
    "Diageo PLC", "National Grid PLC", "Aviva PLC", "Legal & General Group PLC", "Next PLC", "BAE Systems PLC",
    "Kingfisher PLC", "Whitbread PLC", "Severn Trent PLC", "Pearson PLC", "Shell PLC", "Rio Tinto PLC",
    "Reckitt Benckiser Group PLC", "Imperial Brands PLC", "British American Tobacco P.L.C.", "Prudential PLC",
    "Standard Chartered PLC", "NatWest Group PLC", "Compass Group PLC", "RELX PLC",
    "London Stock Exchange Group PLC", "Burberry Group PLC", "Centrica PLC", "United Utilities Group PLC",
    "Taylor Wimpey PLC", "Halma PLC", "Smith & Nephew PLC", "Intertek Group PLC", "ITV PLC", "Informa PLC",
    "easyJet PLC", "Admiral Group PLC", "Schroders PLC", "Associated British Foods PLC", "Greggs PLC",
    "Ocado Group PLC", "Auto Trader Group PLC", "Rightmove PLC", "The Sage Group PLC", "Bunzl Public Limited Company",
    "Croda International Public Limited Company", "Babcock International Group PLC",
]
COMPANY_QUERIES = ["bakery", "plumbing", "logistics", "dental care", "property management", "joinery",
                   "accountancy", "cleaning services", "landscaping", "coffee", "electrical", "recruitment",
                   "consulting", "construction", "hair salon", "veterinary", "software", "catering",
                   "roofing", "car sales", "tutoring", "physiotherapy", "printing", "removals"]

SUFFIX_SWAPS = {"ltd": "Limited", "limited": "Ltd", "llc": "Ltd", "plc": "Public Limited Company",
                "jsc": "Joint Stock Company", "inc": "Limited", "llp": "Ltd"}


# ---------------------------------------------------------------- variations

def is_latin(name):
    return all("LATIN" in unicodedata.name(c, "") for c in name if c.isalpha())


def has_accents(name):
    return is_latin(name) and anyascii(name) != name


def words(name):
    return name.split()


def typo(name, rng):
    """One small typo: substitute, delete or swap a letter inside a longer word."""
    toks = words(name)
    choices = [i for i, t in enumerate(toks) if len(t) >= 5 and t.isalpha()]
    if not choices:
        return None
    i = rng.choice(choices)
    t = toks[i]
    p = rng.randrange(1, len(t) - 1)  # never the first letter
    op = rng.choice(["sub", "del", "swap"])
    if op == "sub":
        letter = rng.choice("aeiourstnl".replace(t[p].lower(), ""))
        t = t[:p] + (letter.upper() if t[p].isupper() else letter) + t[p + 1:]
    elif op == "del":
        t = t[:p] + t[p + 1:]
    else:
        t = t[:p] + t[p + 1] + t[p] + t[p + 2:]
    toks[i] = t
    return " ".join(toks)


def person_variations(name, rng):
    toks = words(name)
    out = {"exact": name}
    out["extra_middle"] = " ".join([toks[0], rng.choice(MIDDLE_NAMES)] + toks[1:])
    if len(toks) >= 3:
        out["middle_removed"] = " ".join([toks[0], toks[-1]])
    out["reordered"] = " ".join(reversed(toks))
    out["first_initial"] = " ".join([toks[0][0].upper() + "."] + toks[1:])   # "J. Smith"
    t = typo(name, rng)
    if t:
        out["typo"] = t
    return out


def company_variations(name, rng):
    out = {"exact": name}
    toks = words(name)
    suffix_idx = [i for i, t in enumerate(toks) if re.sub(r"\W", "", t.lower()) in SUFFIX_SWAPS]
    if suffix_idx:
        i = suffix_idx[-1]
        key = re.sub(r"\W", "", toks[i].lower())
        out["suffix_changed"] = " ".join(toks[:i] + [SUFFIX_SWAPS[key]] + toks[i + 1:])
        removed = " ".join(toks[:i] + toks[i + 1:]).strip(" ,")
        if removed:
            out["suffix_removed"] = removed
    else:
        out["suffix_changed"] = name + " Ltd"
    t = typo(name, rng)
    if t:
        out["typo"] = t
    return out


# ---------------------------------------------------------------- clean names

def officer_to_name(raw):
    """Companies House gives 'SURNAME, Forenames'. Turn it into 'Forenames Surname'."""
    if "," in raw:
        surname, forenames = raw.split(",", 1)
        return f"{forenames.strip()} {surname.strip().title()}"
    return raw.title()


def current_person_officers(company_number):
    """(name, birth_year, birth_month) of current individual officers."""
    data = ch.ch_get(f"/company/{company_number}/officers", {"items_per_page": 100}) or {}
    out = []
    for o in data.get("items", []):
        if not o.get("resigned_on") and not o.get("officer_role", "").startswith("corporate"):
            dob = o.get("date_of_birth") or {}
            out.append((officer_to_name(o["name"]), dob.get("year"), dob.get("month")))
    return out


def large_company_officers():
    names = []
    for company in UK_COMPANIES:
        res = ch.search_company(company)
        if not res.selected:
            print(f"  could not find {company}, skipping")
            continue
        names += current_person_officers(res.selected.company_number)
    return sorted(set(names), key=str)


def small_companies(rng):
    """Active small UK company names from generic searches, plus officers of some of them."""
    titles, numbers = [], []
    for q in COMPANY_QUERIES:
        res = ch.ch_get("/search/companies", {"q": q, "items_per_page": 20}) or {}
        for i in res.get("items", []):
            if i.get("company_status") == "active":
                titles.append(i["title"])
                numbers.append(i["company_number"])
    officers = []
    for number in rng.sample(numbers, min(80, len(numbers))):
        officers += current_person_officers(number)
    return sorted(set(titles)), sorted(set(officers), key=str)


def both_words_on_one_listed_person(a, b, con):
    """True if some listed person's name contains both words (then a hit would be legitimate)."""
    return con.execute("""
        SELECT 1 FROM tokens x JOIN tokens y ON x.name_id = y.name_id
        JOIN names n ON n.name_id = x.name_id
        WHERE x.token = ? AND y.token = ? AND n.entity_type = 'person' LIMIT 1
    """, (a, b)).fetchone() is not None


# ---------------------------------------------------------------- main

def main():
    rng = random.Random(SEED)
    con = sqlite3.connect(DB_PATH)

    # The loader inserts each entity's main name first, so the lowest name_id
    # per entity is its main name
    mains = con.execute("""
        SELECT entity_id, name, schema, birth_date FROM names
        WHERE name_id IN (SELECT MIN(name_id) FROM names GROUP BY entity_id)
        ORDER BY entity_id
    """).fetchall()
    people = [m for m in mains if m[2] == "Person" and is_latin(m[1]) and 2 <= len(words(m[1])) <= 4]
    companies = [m for m in mains if m[2] in ("Company", "Organization", "LegalEntity")
                 and is_latin(m[1]) and 2 <= len(words(m[1])) <= 6]
    accented = [m for m in people + companies if has_accents(m[1])]
    bases = (rng.sample([m for m in people if not has_accents(m[1])], N_PEOPLE)
             + rng.sample([m for m in companies if not has_accents(m[1])], N_COMPANIES)
             + rng.sample(accented, min(N_ACCENTED, len(accented))))

    items = []
    for entity_id, name, schema, birth_date in bases:
        # Companies House gives month and year, so keep only those from the list date
        dob = (birth_date or "").split(";")[0]
        year = int(dob[:4]) if dob[:4].isdigit() else None
        month = int(dob[5:7]) if year and dob[5:7].isdigit() else None
        entity_type = "person" if schema == "Person" else "company"
        vars_ = person_variations(name, rng) if entity_type == "person" else company_variations(name, rng)
        if has_accents(name):
            vars_["accents_removed"] = anyascii(name)
        for variation, query in vars_.items():
            items.append({"group": entity_id, "query": query, "entity_type": entity_type, "label": "positive",
                          "expected_entity_id": entity_id, "list_name": name, "variation": variation,
                          "birth_year": year if entity_type == "person" else None,
                          "birth_month": month if entity_type == "person" else None})

    # ---- clean names
    print("Fetching clean names from Companies House (a few minutes)...")
    large = large_company_officers()
    small_titles, small_officers = small_companies(rng)

    # Sanctioned first names and surnames, for the harder made-up names
    person_mains = [normalise_person(m[1]).split() for m in people]
    person_mains = [t for t in person_mains if len(t) >= 2]
    firsts = [w for w, _ in Counter(t[0] for t in person_mains).most_common(80) if len(w) > 2]
    lasts = [w for w, _ in Counter(t[-1] for t in person_mains).most_common(150) if len(w) > 2]

    def hard(first, last, source):
        a, b = normalise(first), normalise(last)
        if a == b or both_words_on_one_listed_person(a, b, con):
            return None
        return (f"{first.title()} {last.title()}", "person", source, rng.randint(1950, 1995), rng.randint(1, 12))

    generated = []
    for last in rng.sample(lasts, 80):   # sanctioned surname, a different sanctioned first name
        generated.append(hard(rng.choice(firsts), last, "hard:sanctioned_first+sanctioned_surname"))
    for last in rng.sample(lasts, 40):
        generated.append(hard(rng.choice(UK_FIRST), last, "hard:uk_first+sanctioned_surname"))
    for first in rng.sample(firsts, 40):
        generated.append(hard(first, rng.choice(UK_SURNAMES), "hard:sanctioned_first+uk_surname"))

    negatives = ([(n, "person", "uk_large_company_officer", y, m) for n, y, m in rng.sample(large, min(300, len(large)))]
                 + [(n, "person", "uk_small_company_officer", y, m)
                    for n, y, m in rng.sample(small_officers, min(80, len(small_officers)))]
                 + [(n, "company", "uk_company", None, None) for n in rng.sample(small_titles, min(130, len(small_titles)))]
                 + [g for g in generated if g])

    # A "clean" name whose words are exactly a listed name would be mislabelled
    listed = {frozenset(n.split()) for (n,) in con.execute("SELECT name_norm FROM names")}
    seen, dropped = set(), 0
    for query, entity_type, source, year, month in negatives:
        key = frozenset((normalise_person(query) if entity_type == "person" else normalise(query)).split())
        if key in listed or key in seen:
            dropped += 1
            continue
        seen.add(key)
        items.append({"group": "neg:" + query, "query": query, "entity_type": entity_type, "label": "negative",
                      "expected_entity_id": None, "list_name": None, "variation": source,
                      "birth_year": year, "birth_month": month})

    # ---- split by group so dev and test never share an entity
    groups = sorted({i["group"] for i in items})
    rng.shuffle(groups)
    dev_groups = set(groups[: len(groups) // 2])
    for n, item in enumerate(items):
        item["id"] = n
        item["split"] = "dev" if item["group"] in dev_groups else "test"

    for path, split in ((DEV_PATH, "dev"), (TEST_PATH, "test")):
        path.write_text(json.dumps([i for i in items if i["split"] == split], indent=1, ensure_ascii=False),
                        encoding="utf-8")
    digest = hashlib.sha256(TEST_PATH.read_bytes()).hexdigest()
    HASH_PATH.write_text(f"{digest}  {TEST_PATH.name}\n", encoding="utf-8")

    pos = [i for i in items if i["label"] == "positive"]
    neg = [i for i in items if i["label"] == "negative"]
    print(f"Positive base names: {len(bases)} -> {len(pos)} positive queries")
    print(f"Clean names:         {len(neg)} (dropped {dropped} duplicates or exact list names)")
    for split in ("dev", "test"):
        s = [i for i in items if i["split"] == split]
        print(f"  {split}: {sum(i['label'] == 'positive' for i in s)} positive, "
              f"{sum(i['label'] == 'negative' for i in s)} clean")
    print("By variation:", dict(Counter(i["variation"] for i in items)))
    print(f"Test file SHA-256: {digest}")


if __name__ == "__main__":
    main()
