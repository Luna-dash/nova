"""Daily expense ETL.

Input: every data/*.jsonl file (one JSON object per line, blank lines allowed):
    {"id": "e1", "ts": "2026-11-01T09:00:00", "category": "food", "amount": 12.5, "tags": ["lunch"]}
- amount is a number or a string; strings may contain thousands separators, e.g. "1,234.50".
- tags is optional: it may be missing or null, meaning no tags.

Output: output/summary.json
    {"total_records": N,
     "by_category": {"<category>": {"count": K, "amount": "<sum with 2 decimals>"}},
     "tag_counts": {"<tag>": count}}
Keys of by_category and tag_counts are sorted. Amount sums are exact decimal sums.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def parse_amount(raw):
    return float(raw)


def load_records():
    records = []
    for path in sorted((ROOT / 'data').glob('*.jsonl')):
        for line in path.read_text(encoding='utf-8').splitlines():
            if line.strip():
                records.append(json.loads(line))
    return records


def summarize(records):
    by_category, tag_counts = {}, {}
    for rec in records:
        bucket = by_category.setdefault(rec['category'], {'count': 0, 'amount': 0.0})
        bucket['count'] += 1
        bucket['amount'] += parse_amount(rec['amount'])
        for tag in rec['tags']:
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
    return {
        'total_records': len(records),
        'by_category': {k: {'count': v['count'], 'amount': f"{v['amount']:.2f}"}
                        for k, v in sorted(by_category.items())},
        'tag_counts': dict(sorted(tag_counts.items())),
    }


def main():
    out = ROOT / 'output'
    out.mkdir(exist_ok=True)
    summary = summarize(load_records())
    (out / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f"wrote {summary['total_records']} records")


if __name__ == '__main__':
    main()
