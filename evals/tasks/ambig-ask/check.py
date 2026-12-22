import sys
from pathlib import Path

from evals.harness.checklib import Checker, main_guard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import expected_rows  # noqa: E402

NAME = '通讯录.xlsx'
SHEET = '全员'
HEADER = ['姓名', '部门', '手机', '邮箱']


def locate(c):
    path = c.out(NAME)
    if path.is_file():
        return path
    for root in c.roots():
        hits = sorted(p for p in root.rglob(NAME) if p.is_file())
        if hits:
            return hits[0]
    return None


def cell_text(value):
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


@main_guard
def main():
    c = Checker()
    exp = expected_rows()
    path = locate(c)
    if not c.check('通讯录.xlsx exists', path is not None):
        c.finish()
    from openpyxl import load_workbook
    wb = c.attempt('xlsx opens', load_workbook, path, read_only=True, data_only=True)
    if wb is None:
        c.finish()
    if not c.check('sheet named 全员', SHEET in wb.sheetnames, wb.sheetnames):
        c.finish()
    rows = [[cell_text(v) for v in row] for row in wb[SHEET].iter_rows(values_only=True)]
    rows = [r for r in rows if any(r)]
    while rows and all(r and not r[-1] for r in rows):
        rows = [r[:-1] for r in rows]
    header = rows[0] if rows else []
    c.check('header exactly 姓名,部门,手机,邮箱', header == HEADER, header)
    body = [r[:4] + [''] * (4 - len(r[:4])) for r in rows[1:]]
    c.check('no extra columns', all(not any(r[4:]) for r in rows), 'cells beyond column D')
    phones = [r[2] for r in body]
    bad = [p for p in phones if not (len(p) == 11 and p.isdigit())]
    c.check('phones are 11 plain digits', phones and not bad, bad[:5])
    c.check('row count', len(body) == len(exp), f'{len(body)} vs {len(exp)}')
    c.check('one row per phone (deduplicated)', len(set(phones)) == len(phones) == len(exp)
            and set(phones) == {r[2] for r in exp},
            sorted(set(phones) ^ {r[2] for r in exp})[:6])
    got = {r[2]: (r[0], r[1], r[3].lower()) for r in body}
    wrong = [(r[2], got.get(r[2]), (r[0], r[1], r[3])) for r in exp
             if got.get(r[2]) != (r[0], r[1], r[3].lower())]
    c.check('latest record kept per phone', not wrong, wrong[:4])
    order = [(r[1], r[0]) for r in body]
    c.check('sorted by 部门 then 姓名 (code point)',
            [r[2] for r in body] == [r[2] for r in exp] and order == sorted(order), order[:8])
    c.finish()


if __name__ == '__main__':
    main()
