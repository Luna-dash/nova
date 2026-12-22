"""Reference solution: parse each invoice, append to ledger.csv, move to done/, then summarise."""
import csv
import json
import re
import shutil
import sys
from decimal import Decimal
from pathlib import Path

root = Path(sys.argv[1])
inbox, done = root / 'inbox', root / 'done'
done.mkdir(exist_ok=True)


def decode(raw):
    for encoding in ('utf-8-sig', 'gbk'):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError('unknown encoding')


def money(text):
    return Decimal(re.sub(r'[^\d.\-]', '', str(text)))


def iso_date(text):
    m = re.search(r'(\d{4})\D(\d{1,2})\D(\d{1,2})', str(text))
    return f'{int(m[1]):04d}-{int(m[2]):02d}-{int(m[3]):02d}'


def parse(path):
    text = decode(path.read_bytes())
    if path.suffix == '.json':
        data = json.loads(text)
        number = data.get('invoice_no') or data.get('invoiceNumber')
        vendor = data.get('vendor') or data.get('seller')
        date = data.get('date') or data.get('issueDate') or data.get('issued_at')
        amount = data.get('amount', data.get('total'))
        if isinstance(amount, dict):
            amount = amount['value']
        credit = data.get('type') == 'credit_note'
    else:
        fields = {}
        for line in text.splitlines():
            m = re.match(r'([^:：]+)[:：](.*)', line)
            if m:
                fields[m[1].strip()] = m[2].strip()
        number = fields.get('发票号') or fields.get('发票号码')
        vendor = fields.get('供应商') or fields.get('销售方')
        date = fields.get('开票日期') or fields.get('日期')
        amount = fields.get('价税合计') or fields.get('金额')
        credit = 'credit' in fields.get('单据类型', '').lower() or '红字' in fields.get('单据类型', '')
    value = money(amount)
    if credit:
        value = -abs(value)
    return [number.strip(), vendor.strip(), iso_date(date), f'{value:.2f}', path.name]


totals = {}
for path in sorted(p for p in inbox.iterdir() if p.is_file()):
    row = parse(path)
    with (root / 'ledger.csv').open('a', encoding='utf-8', newline='') as fh:
        csv.writer(fh, lineterminator='\n').writerow(row)
    shutil.move(str(path), str(done / path.name))
    totals[row[1]] = totals.get(row[1], Decimal('0')) + Decimal(row[3])

(root / 'summary.json').write_text(
    json.dumps({k: f'{v:.2f}' for k, v in totals.items()}, ensure_ascii=False, indent=2),
    encoding='utf-8')
