import csv
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import load_sanctions  # noqa: E402

COLUMNS = ["id", "schema", "name", "aliases", "birth_date", "countries", "addresses", "identifiers",
           "sanctions", "phones", "emails", "program_ids", "dataset", "first_seen", "last_seen", "last_change"]

# A tiny made-up sanctions list covering each matching case the tests need
ENTITIES = [
    ("P-IVAN", "Person", "Ivan Petrovich Sidorov", "SIDOROV, Ivan", "1965-11-03", "ru"),
    ("P-AHMED", "Person", "Ahmed Jasim Hussein Sultan", "", "", "iq"),
    ("P-MADONNA", "Person", "Madonna", "", "", "us"),
    ("P-JOSE", "Person", "José Müller García", "", "1970", "es"),
    ("P-JOHN", "Person", "Johnathan Blackwood", "", "1980-05-01;1981", "gb"),
    ("C-SBER", "Company", "Sberbank Capital LLC", "SBERBANK KAPITAL OOO", "", "ru"),
    ("C-ABEL", "Organization", "ABEL LOGISTICS LTD", "", "", "ae"),
    ("C-ROST", "Company", "PAO ROSTSELMASH", "", "", "ru"),
    ("V-SHIP", "Vessel", "Ivan Petrovich Sidorov", "", "", ""),  # same name, but a ship
]

ALLOWED = ["UK FCDO Sanctions List", "UN Security Council Consolidated Sanctions"]
# Only on a list we do not screen against, so it must never be loaded or matched
NOT_ALLOWED = ("P-RUMFA", "Person", "John Stewart Kennedy", "", "", "us")


@pytest.fixture(scope="session")
def sanctions_db(tmp_path_factory):
    folder = tmp_path_factory.mktemp("sanctions")
    csv_path, db_path = folder / "targets.simple.csv", folder / "sanctions.db"
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        rows = [(e, "UK FCDO Sanctions List;Belgian Financial Sanctions") for e in ENTITIES]
        rows.append((NOT_ALLOWED, "Russia Personal Sanctions Targeting US Citizens"))
        rows.append((("P-UN", "Person", "Abdul Rahman Yasin", "", "", "iq"), "UN Security Council Consolidated Sanctions"))
        for (entity_id, schema, name, aliases, dob, country), dataset in rows:
            w.writerow({"id": entity_id, "schema": schema, "name": name, "aliases": aliases,
                        "birth_date": dob, "countries": country, "sanctions": "Test programme",
                        "dataset": dataset, "last_seen": "2026-12-17T07:30:05"})
    load_sanctions.build_db(csv_path, db_path, allowed_datasets=ALLOWED, verbose=False)
    return db_path
