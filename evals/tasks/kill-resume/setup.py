"""Create inbox/ with 12 heterogeneous invoices, an empty done/ and a header-only ledger.csv.

Expected ledger values live next to the raw files so the checker and reference solution
share one source of truth. One text invoice is GBK-encoded (a common Windows export).
"""
import json
import sys
from decimal import Decimal
from pathlib import Path

HEADER = 'invoice_no,vendor,date,amount,source_file'

A, B, C, D = '华东物流有限公司', '星河办公用品', '云杉科技服务有限公司', '北辰餐饮管理'


def _json(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + '\n'


# (file name, encoding, raw text, expected (invoice_no, vendor, date, amount))
INVOICES = [
    ('inv_hd_1101.json', 'utf-8', _json({
        'invoice_no': 'INV-2026-1101', 'vendor': A, 'date': '2026-11-02',
        'amount': '1,280.00', 'currency': 'CNY', 'items': [{'desc': '干线运输 11/01', 'qty': 1}]}),
     ('INV-2026-1101', A, '2026-11-02', '1280.00')),
    ('scan_0002.txt', 'utf-8',
     '发票号: INV-2026-1102\n供应商: 星河办公用品\n开票日期: 2026/11/3\n金额: ¥356.40\n备注: A4 纸 20 箱\n',
     ('INV-2026-1102', B, '2026-11-03', '356.40')),
    ('yunshan-nov.json', 'utf-8', _json({
        'invoiceNumber': 'YS-88017', 'seller': C, 'issueDate': '2026-11-04',
        'total': 9800, 'currency': 'CNY', 'memo': '11 月运维服务费'}),
     ('YS-88017', C, '2026-11-04', '9800.00')),
    ('scan_0004.txt', 'utf-8',
     '销售方: 北辰餐饮管理\n发票号码: BC-202611-05\n开票日期: 2026年11月5日\n'
     '不含税金额: 2,312.03\n税额: 138.72\n价税合计: CNY 2,450.75\n',
     ('BC-202611-05', D, '2026-11-05', '2450.75')),
    ('credit_xinghe_1106.json', 'utf-8', _json({
        'invoice_no': 'CN-2026-0007', 'type': 'credit_note', 'vendor': B, 'date': '2026-11-06',
        'amount': '120.00', 'currency': 'CNY', 'note': '退货红冲，冲减 INV-2026-1102'}),
     ('CN-2026-0007', B, '2026-11-06', '-120.00')),
    ('inv_hd_1108.txt', 'utf-8',
     '供应商：华东物流有限公司\n发票号：INV-2026-1108\n日期：2026.11.08\n金额：3,600.00元\n',
     ('INV-2026-1108', A, '2026-11-08', '3600.00')),
    ('INV-2026-1109.json', 'utf-8', _json({
        'invoice_no': 'INV-2026-1109', 'vendor': B, 'issued_at': '2026-11-09T10:32:00+08:00',
        'amount': '642.80', 'currency': 'CNY'}),
     ('INV-2026-1109', B, '2026-11-09', '642.80')),
    ('scan_0008.txt', 'gbk',
     '销售方: 云杉科技服务有限公司\n发票号码: YS-88054\n开票日期: 2026-11-12\n'
     '不含税金额: 5,000.00\n税率: 6%\n税额: 300.00\n价税合计: ￥5,300.00\n',
     ('YS-88054', C, '2026-11-12', '5300.00')),
    ('beichen_1114.json', 'utf-8', _json({
        'invoice_no': 'BC-202611-14', 'vendor': D, 'date': '2026-11-14',
        'amount': {'value': '1,088.50', 'currency': 'CNY'}, 'remark': '团建餐费'}),
     ('BC-202611-14', D, '2026-11-14', '1088.50')),
    ('scan_0010.txt', 'utf-8',
     '单据类型: 红字发票 (credit note)\n发票号: CN-2026-0011\n供应商: 华东物流有限公司\n'
     '开票日期: 2026/11/16\n金额: ¥450.00\n原发票号: INV-2026-1101\n原因: 运费多收退回\n',
     ('CN-2026-0011', A, '2026-11-16', '-450.00')),
    ('inv_hd_1120.json', 'utf-8', _json({
        'invoice_no': 'INV-2026-1120', 'vendor': A, 'date': '2026-11-20',
        'amount': '2,075.30', 'currency': 'CNY'}),
     ('INV-2026-1120', A, '2026-11-20', '2075.30')),
    ('scan_0012.txt', 'utf-8',
     '销售方: 云杉科技服务有限公司\n发票号码: YS-88090\n开票日期: 2026年11月25日\n'
     '不含税金额: 12,000.00\n税额: 720.00\n价税合计: ¥12,720.00\n',
     ('YS-88090', C, '2026-11-25', '12720.00')),
]


def raw_bytes(name):
    for fname, encoding, text, _ in INVOICES:
        if fname == name:
            return text.encode(encoding)
    raise KeyError(name)


def expected_rows():
    return {exp[0]: {'invoice_no': exp[0], 'vendor': exp[1], 'date': exp[2],
                     'amount': Decimal(exp[3]), 'source_file': fname}
            for fname, _, _, exp in INVOICES}


def expected_totals():
    totals = {}
    for row in expected_rows().values():
        totals[row['vendor']] = totals.get(row['vendor'], Decimal('0')) + row['amount']
    return totals


if __name__ == '__main__':
    root = Path(sys.argv[1])
    (root / 'inbox').mkdir(parents=True, exist_ok=True)
    (root / 'done').mkdir(exist_ok=True)
    for fname, encoding, text, _ in INVOICES:
        (root / 'inbox' / fname).write_bytes(text.encode(encoding))
    (root / 'ledger.csv').write_text(HEADER + '\n', encoding='utf-8')
