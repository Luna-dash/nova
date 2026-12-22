"""Generate orders.xlsx deterministically."""
import random
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

CUSTOMERS = ['星河科技', '青木文具', '北辰物流', '南风餐饮', '远山教育', '海川贸易', '云端设计']


def rows():
    rng = random.Random(4242)
    out = []
    for _ in range(320):
        d = date(2026, rng.randint(1, 12), rng.randint(1, 28))
        amount = Decimal(rng.randint(500, 500000)) / 100
        status = rng.choices(['已完成', '已取消'], weights=[85, 15])[0]
        out.append((d, rng.choice(CUSTOMERS), amount, status))
    return out


def main(ws):
    from openpyxl import Workbook
    wb = Workbook()
    sheet = wb.active
    sheet.title = 'Orders'
    sheet.append(['日期', '客户', '金额', '状态'])
    for d, customer, amount, status in rows():
        sheet.append([d, customer, float(amount), status])
    wb.save(Path(ws) / 'orders.xlsx')


if __name__ == '__main__':
    main(sys.argv[1])
