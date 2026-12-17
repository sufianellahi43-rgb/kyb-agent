"""Audit trail: every run is saved to data/audit.db.

    py audit.py list                         show recent runs
    py audit.py show 12                      show one run's report and tool calls
    py audit.py review 12 cleared "note"     set review_status (pending / cleared / escalated)
"""

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

AUDIT_DB = Path(__file__).resolve().parent / "data" / "audit.db"
REVIEW_STATUSES = ("pending", "cleared", "escalated")


def connect(db_path=None):
    # Read AUDIT_DB at call time so tests can point it at a temporary file
    db_path = db_path or AUDIT_DB
    Path(db_path).parent.mkdir(exist_ok=True)
    con = sqlite3.connect(db_path)
    con.execute("""
        CREATE TABLE IF NOT EXISTS runs (
            run_id                 INTEGER PRIMARY KEY,
            started_at             TEXT,
            finished_at            TEXT,
            input                  TEXT,
            company_number         TEXT,
            sanctions_loaded_at    TEXT,
            sanctions_data_as_of   TEXT,
            rating                 TEXT,
            reasons_json           TEXT,
            report_text            TEXT,
            report_json            TEXT,
            review_status          TEXT NOT NULL DEFAULT 'pending'
                                   CHECK (review_status IN ('pending', 'cleared', 'escalated')),
            reviewed_at            TEXT,
            review_note            TEXT
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS tool_calls (
            run_id      INTEGER REFERENCES runs(run_id),
            seq         INTEGER,
            called_at   TEXT,
            called_by   TEXT,   -- 'agent' or 'code' (checks the code added itself)
            tool        TEXT,
            input_json  TEXT,
            output_json TEXT,
            is_error    INTEGER,
            ms          REAL
        )
    """)
    return con


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def start_run(user_input, db_path=None):
    con = connect(db_path)
    cur = con.execute("INSERT INTO runs (started_at, input) VALUES (?, ?)", (now(), user_input))
    con.commit()
    con.close()
    return cur.lastrowid


def log_tool_call(run_id, seq, tool, tool_input, output, is_error, ms, called_by="agent", db_path=None):
    con = connect(db_path)
    con.execute("INSERT INTO tool_calls VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, seq, now(), called_by, tool, json.dumps(tool_input), output, int(is_error), ms))
    con.commit()
    con.close()


def finish_run(run_id, report, report_text, db_path=None):
    con = connect(db_path)
    con.execute("""
        UPDATE runs SET finished_at = ?, company_number = ?, sanctions_loaded_at = ?, sanctions_data_as_of = ?,
               rating = ?, reasons_json = ?, report_text = ?, report_json = ?
        WHERE run_id = ?
    """, (now(), report.company.company_number if report.company else None,
          report.data_versions.sanctions_loaded_at, report.data_versions.sanctions_data_as_of,
          report.risk.rating, json.dumps([r.model_dump() for r in report.risk.reasons]),
          report_text, report.model_dump_json(), run_id))
    con.commit()
    con.close()


def set_review(run_id, status, note=None, db_path=None):
    if status not in REVIEW_STATUSES:
        raise ValueError(f"status must be one of {REVIEW_STATUSES}")
    con = connect(db_path)
    con.execute("UPDATE runs SET review_status = ?, reviewed_at = ?, review_note = ? WHERE run_id = ?",
                (status, now(), note, run_id))
    con.commit()
    con.close()


def main(argv):
    con = connect()
    if len(argv) >= 1 and argv[0] == "list":
        for row in con.execute("SELECT run_id, started_at, input, company_number, rating, review_status "
                               "FROM runs ORDER BY run_id DESC LIMIT 20"):
            print(" | ".join(str(v) for v in row))
    elif len(argv) >= 2 and argv[0] == "show":
        row = con.execute("SELECT report_text FROM runs WHERE run_id = ?", (int(argv[1]),)).fetchone()
        print(row[0] if row else "No such run")
        for seq, by, tool, inp, err in con.execute(
                "SELECT seq, called_by, tool, input_json, is_error FROM tool_calls WHERE run_id = ? ORDER BY seq",
                (int(argv[1]),)):
            print(f"  {seq:3} [{by}] {tool} {inp}{'  ERROR' if err else ''}")
    elif len(argv) >= 3 and argv[0] == "review":
        set_review(int(argv[1]), argv[2], argv[3] if len(argv) > 3 else None)
        print(f"Run {argv[1]} marked {argv[2]}")
    else:
        print(__doc__)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    main(sys.argv[1:])
