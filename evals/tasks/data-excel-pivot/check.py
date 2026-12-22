import sys
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from evals.harness.checklib import Checker, main_guard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import rows  # noqa: E402

CENT = Decimal('0.01')


def expected():
    table = defaultdict(lambda: [Decimal(0)] * 4)
    for d, customer, amount, status in rows():
        if status == '已完成':
            table[customer][(d.month - 1) // 3] += amount
    body = [[c, *[q.quantize(CENT, ROUND_HALF_UP) for q in qs], sum(qs).quantize(CENT, ROUND_HALF_UP)]
            for c, qs in table.items()]
    body.sort(key=lambda r: -r[5])
    totals = ['合计', *[sum((r[i] for r in body), Decimal(0)) for i in range(1, 6)]]
    return [['客户', 'Q1', 'Q2', 'Q3', 'Q4', '合计'], *body, totals]


def close(a, b):
    try:
        return abs(Decimal(str(a)) - b) <= CENT
    except Exception:  # noqa: BLE001
        return False


@main_guard
def main():
    c = Checker()
    from openpyxl import load_workbook
    path = c.out('pivot.xlsx')
    if not c.check('pivot.xlsx exists', path.is_file()):
        c.finish()
    wb = load_workbook(path, data_only=True)
    if not c.check('sheet Pivot', 'Pivot' in wb.sheetnames, wb.sheetnames):
        c.finish()
    got = [[cell for cell in row] for row in wb['Pivot'].iter_rows(values_only=True)
           if any(v not in (None, '') for v in row)]
    got = [[v.strip() if isinstance(v, str) else v for v in row[:6]] for row in got]
    exp = expected()
    c.check('header', got and got[0] == exp[0], got[:1])
    c.check('row count', len(got) == len(exp), f'{len(got)} vs {len(exp)}')
    c.check('customer order', [r[0] for r in got[1:]] == [r[0] for r in exp[1:]], [r[0] for r in got[1:]])
    values_ok = len(got) == len(exp) and all(
        close(g, e) for gr, er in zip(got[1:], exp[1:]) for g, e in zip(gr[1:], er[1:]))
    c.check('values', values_ok)
    c.check('no formulas', not any(isinstance(v, str) and v.startswith('=')
                                   for row in load_workbook(path)['Pivot'].iter_rows(values_only=True) for v in row))
    from setup import main as regenerate  # orders.xlsx must stay identical in content
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        regenerate(tmp)
        a = [r for r in load_workbook(Path(tmp) / 'orders.xlsx')['Orders'].iter_rows(values_only=True)]
        b = [r for r in load_workbook(c.ws / 'orders.xlsx')['Orders'].iter_rows(values_only=True)]
        c.check('orders.xlsx untouched', a == b)
    c.finish()


if __name__ == '__main__':
    main()
