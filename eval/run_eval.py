"""Run the sanctions tool on every name in the dev or test set and measure it.

    py eval/run_eval.py --split dev  --label myrun [--show-errors 20]
    py eval/run_eval.py --split test --label final

Recall      share of sanctioned names where the expected entity was returned in
            any tier (strong, possible or weak)
FP rate     share of clean names that returned any match at all
Tiers       how the alerts split into strong / possible / weak. People are
            screened with a date of birth, as the agent does: the list's own
            month and year for sanctioned names, the Companies House one for
            real officers, a random one for made-up clean names.

The test file's SHA-256 is checked against eval/testset_test.sha256, and
individual test errors are never printed. Results go to eval/results/.
"""

import argparse
import hashlib
import json
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

EVAL_DIR = Path(__file__).resolve().parent
FILES = {"dev": EVAL_DIR / "testset_dev.json", "test": EVAL_DIR / "testset_test.json"}
HASH_PATH = EVAL_DIR / "testset_test.sha256"
RESULTS_DIR = EVAL_DIR / "results"


def load(split):
    path = FILES[split]
    if split == "test":
        expected = HASH_PATH.read_text(encoding="utf-8").split()[0]
        actual = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != expected:
            sys.exit(f"{path.name} does not match {HASH_PATH.name}: the test set has changed")
    return json.loads(path.read_text(encoding="utf-8"))


def all_matches(result):
    return result.strong_matches + result.possible_matches + result.weak_matches


def evaluate(items, check):
    rows = []
    for item in items:
        start = time.perf_counter()
        result = check(item["query"], item["entity_type"], item.get("birth_year"), item.get("birth_month"))
        ms = (time.perf_counter() - start) * 1000
        matches = all_matches(result)
        if item["label"] == "positive":
            hit = next((m for m in matches if m.entity_id == item["expected_entity_id"]), None)
            correct, tier = hit is not None, (hit.tier if hit else None)
        else:
            correct = not matches
            tier = matches[0].tier if matches else None  # tier of the top alert
        rows.append({**item, "returned": [m.entity_id for m in matches], "correct": correct,
                     "tier": tier, "ms": round(ms, 2)})
    return rows


def rate(hits, total):
    return round(100 * hits / total, 1) if total else None


def summarise(rows):
    pos = [r for r in rows if r["label"] == "positive"]
    neg = [r for r in rows if r["label"] == "negative"]
    by_var = defaultdict(list)
    for r in rows:
        by_var[r["variation"]].append(r)
    times = sorted(r["ms"] for r in rows)

    def recall(rs):
        return rate(sum(r["correct"] for r in rs), len(rs))

    def fpr(rs):
        return rate(sum(not r["correct"] for r in rs), len(rs))

    return {
        "positives": len(pos),
        "negatives": len(neg),
        "recall": recall(pos),
        "recall_people": recall([r for r in pos if r["entity_type"] == "person"]),
        "recall_companies": recall([r for r in pos if r["entity_type"] == "company"]),
        "false_positive_rate": fpr(neg),
        "fpr_people": fpr([r for r in neg if r["entity_type"] == "person"]),
        "fpr_companies": fpr([r for r in neg if r["entity_type"] == "company"]),
        "hits_by_tier": dict(Counter(r["tier"] for r in pos if r["correct"])),
        "false_alerts_by_tier": dict(Counter(r["tier"] for r in neg if not r["correct"])),
        "by_variation": {
            v: ({"recall": recall(rs), "n": len(rs)} if rs[0]["label"] == "positive"
                else {"fpr": fpr(rs), "n": len(rs)})
            for v, rs in sorted(by_var.items())
        },
        "avg_ms": round(statistics.mean(times), 2),
        "p95_ms": round(times[int(len(times) * 0.95) - 1], 2),
    }


def print_summary(s):
    print(f"Recall:              {s['recall']}%  (people {s['recall_people']}%, companies {s['recall_companies']}%)")
    print(f"False positive rate: {s['false_positive_rate']}%  (people {s['fpr_people']}%, "
          f"companies {s['fpr_companies']}%)")
    print(f"Hits by tier:        {s['hits_by_tier']}")
    print(f"False alerts by tier:{s['false_alerts_by_tier']}")
    print(f"Time per check:      avg {s['avg_ms']} ms, p95 {s['p95_ms']} ms")
    print("By variation:")
    for v, m in s["by_variation"].items():
        metric = f"recall {m['recall']}%" if "recall" in m else f"FP rate {m['fpr']}%"
        print(f"  {v:42} {metric:18} (n={m['n']})")


def run(split, check, label, save=True, show_errors=0):
    rows = evaluate(load(split), check)
    summary = summarise(rows)
    print(f"== {label} on {split} set ({len(rows)} names)")
    print_summary(summary)
    if show_errors:
        if split == "test":
            print("(individual test-set errors are never shown)")
        else:
            for r in [r for r in rows if not r["correct"]][:show_errors]:
                print(f"  WRONG [{r['label']}/{r['variation']}] {r['query']!r} list={r['list_name']!r} "
                      f"tier={r['tier']} returned={r['returned'][:3]}")
    if save:
        RESULTS_DIR.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out = RESULTS_DIR / f"{stamp}_{label}_{split}.json"
        rows_out = out.with_name(out.stem + "_rows.json")
        # The summary has no personal data and can be committed. The per-name rows
        # include real officers' names and birth dates, so they go to a separate
        # file that .gitignore keeps out of the (public) repo.
        out.write_text(json.dumps({"label": label, "split": split, "summary": summary,
                                   "rows_file": rows_out.name + " (kept locally, not in git)"},
                                  indent=1, ensure_ascii=False), encoding="utf-8")
        rows_out.write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"Saved {out}")
    return summary, rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument("--label", default="run", help="name for this run, e.g. final")
    parser.add_argument("--show-errors", type=int, default=0, help="dev only: print up to N errors")
    args = parser.parse_args()

    # The eval calls the real tool function the agent uses
    from kyb_agent import sanctions_check
    run(args.split, sanctions_check, args.label, show_errors=args.show_errors)


if __name__ == "__main__":
    main()
