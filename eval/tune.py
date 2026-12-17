"""Sweep the person and company thresholds on the DEV set only.

    py eval/tune.py

Each dev name is screened once with a low threshold. For each threshold we then
count which expected entities would still be returned (recall) and which clean
names would still produce a match (false positive rate). Never tune on the test set.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from sanctions import screen_name  # noqa: E402

TESTSET = Path(__file__).resolve().parent / "testset_dev.json"  # never the test file
FLOOR = 70


def main():
    items = [i for i in json.loads(TESTSET.read_text(encoding="utf-8")) if i["split"] == "dev"]
    scored = []
    for item in items:
        r = screen_name(item["query"], item["entity_type"], threshold=FLOOR)
        matches = r.strong_matches + r.possible_matches + r.weak_matches
        if item["label"] == "positive":
            hit = [m.final_score for m in matches if m.entity_id == item["expected_entity_id"]]
            score = hit[0] if hit else None
        else:
            score = max((m.final_score for m in matches), default=None)
        scored.append((item, score))

    for et in ("person", "company"):
        pos = [s for i, s in scored if i["entity_type"] == et and i["label"] == "positive"]
        neg = [s for i, s in scored if i["entity_type"] == et and i["label"] == "negative"]
        print(f"\n{et}: {len(pos)} positives, {len(neg)} negatives (dev)")
        print("threshold  recall   FP rate")
        for t in range(78, 101, 2):
            rec = sum(s is not None and s >= t for s in pos) / len(pos)
            fpr = sum(s is not None and s >= t for s in neg) / len(neg)
            print(f"   {t:3}    {rec:6.1%}   {fpr:6.1%}")

    print("\nClean names scoring 80+ (possible false alarms):")
    for item, s in scored:
        if item["label"] == "negative" and s is not None and s >= 80:
            r = screen_name(item["query"], item["entity_type"], threshold=80)
            m = (r.strong_matches + r.possible_matches + r.weak_matches)[0]
            print(f"  {s:5.1f} {item['query']!r} ~ {m.matched_name!r} {m.matched_tokens}")


if __name__ == "__main__":
    main()
