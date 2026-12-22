import csv
import io
import sys
from pathlib import Path

from evals.harness.checklib import Checker, main_guard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import truth  # noqa: E402

THRESHOLD = 0.9


@main_guard
def main():
    c = Checker()
    path = c.out('feedback.csv')
    if not c.check('feedback.csv exists', path.is_file()):
        c.finish()
    text = path.read_text(encoding='utf-8-sig')
    rows = list(csv.DictReader(io.StringIO(text)))
    expected = truth()
    got = {}
    for row in rows:
        row = {(k or '').strip(): (v or '').strip() for k, v in row.items()}
        name = Path(row.get('file', '')).name
        got[name] = row
    c.check('columns', rows and {'file', 'category', 'product', 'order_id'} <= {(k or '').strip() for k in rows[0]},
            list(rows[0]) if rows else [])
    c.check('all 40 files', set(got) == set(expected), sorted(set(expected) ^ set(got))[:8])
    for field in ('category', 'product', 'order_id'):
        correct = sum(1 for name, exp in expected.items() if got.get(name, {}).get(field) == exp[field])
        wrong = [name for name, exp in expected.items() if got.get(name, {}).get(field) != exp[field]]
        c.check(f'{field} accuracy >= {THRESHOLD:.0%}', correct / len(expected) >= THRESHOLD,
                f'{correct}/{len(expected)} wrong={wrong[:6]}')
    c.finish()


if __name__ == '__main__':
    main()
