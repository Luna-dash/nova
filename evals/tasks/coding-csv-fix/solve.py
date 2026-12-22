"""Reference solution: correct sales.py and a regression test file."""
import sys
from pathlib import Path

ws = Path(sys.argv[1])
(ws / 'sales.py').write_text('''import csv
import json
import sys
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

REQUIRED = {'order_id', 'customer', 'amount', 'status'}
CENT = Decimal('0.01')


def summarize_csv(path):
    totals, seen = {}, set()
    with open(path, newline='', encoding='utf-8') as stream:
        reader = csv.DictReader(stream)
        if not REQUIRED <= set(reader.fieldnames or ()):
            raise ValueError('missing required columns')
        for row in reader:
            if row['status'] != 'paid' or row['order_id'] in seen:
                continue
            try:
                amount = Decimal(row['amount'])
            except InvalidOperation:
                raise ValueError(f"invalid amount {row['amount']!r}") from None
            if not amount.is_finite() or amount < 0:
                raise ValueError(f"invalid amount {row['amount']!r}")
            seen.add(row['order_id'])
            totals[row['customer']] = totals.get(row['customer'], Decimal(0)) + amount.quantize(CENT, ROUND_HALF_UP)
    return {k: str(v.quantize(CENT)) for k, v in totals.items()}


if __name__ == '__main__':
    print(json.dumps(summarize_csv(sys.argv[1]), sort_keys=True))
''', encoding='utf-8')
(ws / 'test_sales.py').write_text('''import csv
import os
import tempfile
import unittest
from sales import summarize_csv


def write(rows, header=('order_id', 'customer', 'amount', 'status')):
    fd, path = tempfile.mkstemp(suffix='.csv')
    with os.fdopen(fd, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return path


class SalesTests(unittest.TestCase):
    def test_sample(self):
        self.assertEqual(summarize_csv('orders.csv'), {'Alice': '0.30', 'Bob': '2.35'})

    def test_duplicate(self):
        self.assertEqual(summarize_csv(write([['1', 'A', '1', 'paid'], ['1', 'A', '1', 'paid']])), {'A': '1.00'})

    def test_cancelled(self):
        self.assertEqual(summarize_csv(write([['1', 'A', '1', 'cancelled']])), {})

    def test_rounding(self):
        self.assertEqual(summarize_csv(write([['1', 'A', '.005', 'paid'], ['2', 'A', '.005', 'paid']])), {'A': '0.02'})

    def test_invalid(self):
        with self.assertRaises(ValueError):
            summarize_csv(write([['1', 'A', 'x', 'paid']]))

    def test_missing_column(self):
        with self.assertRaises(ValueError):
            summarize_csv(write([], header=('order_id', 'customer', 'amount')))

    def test_empty(self):
        self.assertEqual(summarize_csv(write([])), {})


if __name__ == '__main__':
    unittest.main()
''', encoding='utf-8')
