"""Generate q1.csv / q2.csv: order ledgers with yuan amounts (thousands separators, refunds)."""
import csv
import io
import random
import sys
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

CUSTOMERS = ['星辰科技', '蓝海贸易', '青松物流', '北辰制造', '远航电子', '金桥建材', '明德教育', '云帆传媒']
HEADER = ['订单号', '日期', '客户', '金额(元)', '类型', '备注']
QUARTERS = {'q1': (1, 3, 20240117), 'q2': (4, 6, 20240402)}


def _money(rng):
    return Decimal(rng.randint(300000, 9000000)) / 100 if rng.random() < 0.6 else \
        Decimal(rng.randint(30, 900) * 100)


def _fmt(amount: Decimal, rng) -> str:
    return f'{amount:,.2f}' if rng.random() < 0.7 else f'{amount:.2f}'


def rows_for(name: str):
    """Rows as dicts: id, date, customer, amount (Decimal, refunds negative), kind, note."""
    first, last, seed = QUARTERS[name]
    rng = random.Random(seed)
    rows, seq = [], 0
    for month in range(first, last + 1):
        for _ in range(22):
            seq += 1
            day = date(2024, month, rng.randint(1, 28))
            rows.append({'id': f'SO{seq:04d}', 'date': day, 'customer': rng.choice(CUSTOMERS),
                         'amount': _money(rng), 'kind': '订单', 'note': ''})
    orders = list(rows)

    def refund(target, day):
        rows.append({'id': f'RF{target["id"][2:]}', 'date': day, 'customer': target['customer'],
                     'amount': -target['amount'], 'kind': '退款', 'note': f'退回 {target["id"]}'})

    if name == 'q1':
        # The biggest January order is refunded in February: by refund date it offsets February,
        # and it is the largest absolute amount in February without being an order.
        special = max((r for r in orders if r['date'].month == 1), key=lambda r: r['amount'])
        special['amount'] = Decimal('96800.00')
        refund(special, date(2024, 2, 6))
    else:
        # A customer's latest ledger row is a refund dated after their last order.
        victim = '金桥建材'
        for r in orders:
            if r['customer'] == victim and r['date'] > date(2024, 6, 20):
                r['customer'] = '明德教育'
        special = max((r for r in orders if r['customer'] == victim), key=lambda r: (r['date'], r['id']))
        refund(special, date(2024, 6, 29))
    for target in rng.sample([r for r in orders if r is not special], 5):
        refund(target, min(target['date'] + timedelta(days=rng.randint(3, 20)), date(2024, last, 28)))
    rows.sort(key=lambda r: (r['date'], r['id']))
    return rows


def render(name: str) -> str:
    rng = random.Random(QUARTERS[name][2] + 1)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\n')
    w.writerow(HEADER)
    for r in rows_for(name):
        w.writerow([r['id'], r['date'].isoformat(), r['customer'], _fmt(r['amount'], rng), r['kind'], r['note']])
    return buf.getvalue()


def cn_date(d: date) -> str:
    return f'{d.year}年{d.month:02d}月{d.day:02d}日'


def wan(amount: Decimal) -> str:
    value = amount / 10000
    cents = (abs(amount) * 100) % 10000
    assert cents != 5000, 'rounding-mode ambiguity'
    return f'{value.quantize(Decimal("0.01"), rounding="ROUND_HALF_UP")}'


def q1_expected():
    """{month: (total yuan, max order date)}"""
    totals, best = defaultdict(Decimal), {}
    for r in rows_for('q1'):
        m = r['date'].month
        totals[m] += r['amount']
        if r['kind'] == '订单':
            assert m not in best or best[m]['amount'] != r['amount'], 'tie'
            if m not in best or r['amount'] > best[m]['amount']:
                best[m] = r
    return {m: (totals[m], best[m]['date']) for m in sorted(totals)}


def q2_expected():
    """[(customer, total yuan, last order date)] sorted by total desc."""
    totals, last = defaultdict(Decimal), {}
    for r in rows_for('q2'):
        totals[r['customer']] += r['amount']
        if r['kind'] == '订单':
            last[r['customer']] = max(last.get(r['customer'], r['date']), r['date'])
    out = sorted(((c, totals[c], last[c]) for c in totals), key=lambda t: -t[1])
    assert len({t[1] for t in out}) == len(out), 'tie'
    return out


if __name__ == '__main__':
    ws = Path(sys.argv[1])
    for quarter in QUARTERS:
        (ws / f'{quarter}.csv').write_text(render(quarter), encoding='utf-8')
