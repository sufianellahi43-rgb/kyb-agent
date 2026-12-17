"""Load the OpenSanctions bulk file (data/targets.simple.csv) into data/sanctions.db.

Safe to rerun after downloading a fresh CSV: the tables are dropped and rebuilt.

    py load_sanctions.py

Tables
  names       one row per name (main name + each alias) of each sanctioned entity
  tokens      one row per (word, name) pair, used to find candidate names quickly
  token_freq  how many names contain each word, so very common words can be skipped
  metadata    load date, the date of the data itself and the lists it was built from

Only entities on at least one list in allowed_datasets (config.toml) are loaded.
"""

import csv
import json
import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from config import SANCTIONS
from matching import normalise, normalise_person, tokens

ROOT = Path(__file__).resolve().parent
CSV_PATH = ROOT / "data" / "targets.simple.csv"
DB_PATH = ROOT / "data" / "sanctions.db"

# Some cells (e.g. sanctions, addresses) are longer than csv's default 128 KB
# limit, which raises "field larger than field limit". 2**31 - 1 is the largest
# value accepted on Windows (sys.maxsize overflows there).
csv.field_size_limit(2**31 - 1)

PERSON_SCHEMAS = {"Person"}
COMPANY_SCHEMAS = {"Company", "Organization", "LegalEntity"}


def entity_type_for(schema):
    """Map OpenSanctions schemas onto the two entity types the tool screens."""
    if schema in PERSON_SCHEMAS:
        return "person"
    if schema in COMPANY_SCHEMAS:
        return "company"
    return "other"  # vessels, aircraft, crypto wallets, securities...


def split_datasets(cell):
    return [d.strip() for d in (cell or "").split(";") if d.strip()]


def read_rows(csv_path, allowed_datasets):
    """One tuple per distinct normalised name of each allowed entity, plus counts for reporting."""
    allowed = set(allowed_datasets)
    stats = {"targets": 0, "kept": 0, "data_as_of": "", "per_dataset": Counter()}
    rows = []
    with open(csv_path, encoding="utf-8", newline="") as f:
        for target in csv.DictReader(f):
            stats["targets"] += 1
            # last_seen is when OpenSanctions last saw the entry, so the newest
            # value tells us how fresh this export is
            stats["data_as_of"] = max(stats["data_as_of"], target.get("last_seen") or "")

            datasets = split_datasets(target.get("dataset"))
            on_allowed = [d for d in datasets if d in allowed]
            if not on_allowed:
                continue  # not on any list we screen against
            stats["kept"] += 1
            stats["per_dataset"].update(on_allowed)

            names = [target["name"]] + (target["aliases"] or "").split(";")
            is_person = entity_type_for(target["schema"]) == "person"
            seen = set()  # normalised names already stored for this entity
            for name in names:
                name = name.strip()
                name_norm = normalise_person(name) if is_person else normalise(name)
                if not name_norm or name_norm in seen:
                    continue
                seen.add(name_norm)
                rows.append((
                    target["id"], name, name_norm, target["schema"], entity_type_for(target["schema"]),
                    target["countries"], target["sanctions"], target.get("birth_date") or "",
                    ";".join(datasets),
                ))
    return rows, stats


def build_db(csv_path=CSV_PATH, db_path=DB_PATH, allowed_datasets=None, verbose=True):
    start = time.time()
    allowed_datasets = list(allowed_datasets or SANCTIONS["allowed_datasets"])
    rows, stats = read_rows(csv_path, allowed_datasets)
    missing = [d for d in allowed_datasets if not stats["per_dataset"][d]]
    if missing:
        # A typo in config.toml would otherwise silently screen against fewer lists
        raise SystemExit(f"These allowed_datasets are not in the file (check spelling): {missing}")

    Path(db_path).parent.mkdir(exist_ok=True)
    con = sqlite3.connect(db_path)
    for table in ("names", "tokens", "token_freq", "metadata"):
        con.execute(f"DROP TABLE IF EXISTS {table}")
    con.execute("""
        CREATE TABLE names (
            name_id     INTEGER PRIMARY KEY,
            entity_id   TEXT,
            name        TEXT,
            name_norm   TEXT,
            schema      TEXT,
            entity_type TEXT,
            countries   TEXT,
            sanctions   TEXT,
            birth_date  TEXT,
            dataset     TEXT     -- every dataset the entity is on, ";"-separated
        )
    """)
    con.execute("CREATE TABLE tokens (token TEXT, name_id INTEGER)")
    con.execute("CREATE TABLE token_freq (token TEXT PRIMARY KEY, n INTEGER)")
    con.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT)")

    # name_id is numbered here so the tokens table can point at it
    con.executemany(
        "INSERT INTO names (name_id, entity_id, name, name_norm, schema, entity_type, countries, sanctions, "
        "birth_date, dataset) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ((i, *row) for i, row in enumerate(rows, start=1)),
    )

    token_rows = []
    freq = Counter()
    for i, row in enumerate(rows, start=1):
        for tok in tokens(row[2]):
            token_rows.append((tok, i))
            freq[tok] += 1
    con.executemany("INSERT INTO tokens VALUES (?, ?)", token_rows)
    con.executemany("INSERT INTO token_freq VALUES (?, ?)", freq.items())

    con.executemany("INSERT INTO metadata VALUES (?, ?)", [
        ("loaded_at", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")),
        ("data_as_of", stats["data_as_of"]),
        ("source_file", Path(csv_path).name),
        ("allowed_datasets", json.dumps(allowed_datasets)),
    ])
    con.commit()

    # Indexes are built after the insert because that is faster than
    # updating them row by row
    con.execute("CREATE INDEX idx_names_name_norm ON names (name_norm)")
    con.execute("CREATE INDEX idx_tokens_token ON tokens (token)")
    con.commit()
    con.close()

    if verbose:
        print(f"Targets read:       {stats['targets']:,}")
        print(f"On allowed lists:   {stats['kept']:,}")
        for d in allowed_datasets:
            print(f"    {stats['per_dataset'][d]:6,}  {d}")
        print(f"Name rows inserted: {len(rows):,}")
        print(f"Token rows:         {len(token_rows):,} ({len(freq):,} distinct words)")
        print(f"Data as of:         {stats['data_as_of']}")
        print(f"Time taken:         {time.time() - start:.1f}s")
    return stats


if __name__ == "__main__":
    if not CSV_PATH.exists():
        sys.exit(f"{CSV_PATH} not found. Download targets.simple.csv from OpenSanctions first.")
    build_db()
