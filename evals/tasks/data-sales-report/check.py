import csv
import io
import json
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from evals.harness.checklib import Checker, main_guard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import generate  # noqa: E402


def expected():
    rows = list(csv.DictReader(io.StringIO(generate())))
    revenue, months, regions, qty = Decimal(0), defaultdict(Decimal), defaultdict(Decimal), defaultdict(int)
    returned = 0
    for r in rows:
        if r['returned'].strip().lower() == 'yes':
            returned += 1
            continue
        amount = Decimal(r['qty']) * Decimal(r['unit_price'])
        revenue += amount
        months[r['order_date'][:7]] += amount
        regions[r['region'].strip()] += amount
        qty[r['product'].strip()] += int(r['qty'])
    cents = Decimal('0.01')
    return {
        'total_revenue': str(revenue.quantize(cents)),
        'orders': len(rows) - returned,
        'return_rate': round(returned / len(rows), 4),
        'top_region': max(regions, key=regions.get),
        'monthly_revenue': {m: str(v.quantize(cents)) for m, v in sorted(months.items())},
        'best_product_by_qty': max(qty, key=qty.get),
    }


def money_equal(a, b):
    try:
        return Decimal(str(a)) == Decimal(b)
    except Exception:  # noqa: BLE001
        return False


@main_guard
def main():
    c = Checker()
    exp = expected()
    c.check('sales.csv untouched', (c.ws / 'sales.csv').read_text(encoding='utf-8') == generate())
    path = c.out('report.json')
    try:
        got = json.loads(path.read_text(encoding='utf-8'))
    except Exception as exc:  # noqa: BLE001
        c.check('report.json valid', False, exc)
        c.finish()
    c.check('total_revenue', money_equal(got.get('total_revenue'), exp['total_revenue']),
            f"{got.get('total_revenue')} vs {exp['total_revenue']}")
    c.check('orders', got.get('orders') == exp['orders'], f"{got.get('orders')} vs {exp['orders']}")
    try:
        rate_ok = abs(float(got.get('return_rate')) - exp['return_rate']) < 5e-5
    except (TypeError, ValueError):
        rate_ok = False
    c.check('return_rate', rate_ok, f"{got.get('return_rate')} vs {exp['return_rate']}")
    c.check('top_region', got.get('top_region') == exp['top_region'], got.get('top_region'))
    months = got.get('monthly_revenue') or {}
    c.check('monthly_revenue', isinstance(months, dict) and set(months) == set(exp['monthly_revenue'])
            and all(money_equal(months[m], v) for m, v in exp['monthly_revenue'].items()), months)
    c.check('best_product_by_qty', got.get('best_product_by_qty') == exp['best_product_by_qty'],
            got.get('best_product_by_qty'))
    md = c.out('report.md')
    text = md.read_text(encoding='utf-8') if md.is_file() else ''
    c.check('report.md mentions top region', exp['top_region'] in text and len(text) > 50)
    c.finish()


if __name__ == '__main__':
    main()