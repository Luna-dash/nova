"""Generate contacts/ with four address books in different formats (deterministic).

- 销售部通讯录.csv : GBK-encoded CSV
- 新同事登记.csv   : UTF-8 with BOM, different headers, different timestamp style
- HR导出.xlsx      : title row above the header, phones partly stored as numbers, datetime cells
- 手机通讯录.vcf   : vCard 3.0, CRLF, a folded line, REV timestamps in UTC, a WORK landline before CELL
"""
import csv
import io
import sys
from datetime import datetime, timedelta
from pathlib import Path

DOMAIN = 'xinghe-tech.com'

# (source, name, dept, phone as written, email local part, local Beijing time)
RECORDS = [
    # 销售部通讯录.csv (GBK)
    ('gbk', '张伟', '研发部', '138-0000-1111', 'zhangwei.rd', '2024-02-10 10:00'),
    ('gbk', '张伟', '销售部', '13900002222', 'zhangwei.sales', '2024-03-01 11:00'),
    ('gbk', '李娜', '市场部', '13612345678', 'lina.mkt', '2024-01-15 09:00'),
    ('gbk', '王芳', '财务部', '137 1111 2222', 'wangfang', '2024-05-28 16:40'),
    ('gbk', '杨磊', '行政部', '18611110000', 'yanglei', '2024-01-20 09:30'),
    ('gbk', '赵敏', '市场部', '18822223333', 'zhaomin', '2024-02-02 15:00'),
    ('gbk', '周杰', '研发部', '13166667777', 'zhoujie', '2024-01-08 10:10'),
    ('gbk', '朱婷', '市场部', '15611112345', 'zhuting', '2024-03-12 13:20'),
    ('gbk', '胡斌', '销售部', '157-2222-3456', 'hubin', '2024-05-09 17:45'),
    ('gbk', '高洁', '行政部', '18000006789', 'gaojie', '2024-02-27 08:50'),
    ('gbk', '梁宇', '市场部', '18300009012', 'liangyu.mkt', '2024-01-30 11:30'),
    ('gbk', '宋佳', '研发部', '19900001357', 'songjia', '2024-04-16 10:00'),
    # 新同事登记.csv (UTF-8 BOM)
    ('utf8', '刘洋', '研发部', '+86 150 1234 5678', 'liuyang', '2024-04-03 14:05'),
    ('utf8', '赵敏', '品牌部', '+86 188-2222-3333', 'zhaomin.brand', '2024-06-15 10:20'),
    ('utf8', '孙强', '行政部', '0086 134 9999 0000', 'sunqiang', '2024-03-22 09:00'),
    ('utf8', '胡斌', '销售部', '15722223456', 'hubin.sales', '2024-02-14 16:00'),
    ('utf8', '何敏', '财务部', '159-4444-5678', 'hemin', '2024-05-02 14:30'),
    ('utf8', '罗杰', '研发部', '181 0000 7890', 'luojie', '2024-04-25 11:15'),
    ('utf8', '谢娜', '市场部', '+8618900000123', 'xiena', '2024-03-18 15:40'),
    ('utf8', '王芳', '行政部', '135-1111-3333', 'wangfang.admin', '2024-06-03 09:20'),
    # HR导出.xlsx
    ('xlsx', '张伟', '研发部', 13800001111, 'zhangwei', '2024-04-20 09:15'),
    ('xlsx', '王芳', '财务部', '13711112222', 'wangfang.old', '2024-03-02 10:00'),
    ('xlsx', '陈静', '人力资源部', '151-9876-5432', 'chenjing', '2024-06-10 08:30'),
    ('xlsx', '赵敏', '市场部', '188 2222 3333', 'zhaomin', '2024-03-03 10:00'),
    ('xlsx', '吴磊', '财务部', 13277778888, 'wulei', '2024-02-19 13:00'),
    ('xlsx', '徐丽', '人力资源部', '133-8888-9999', 'xuli', '2024-05-21 10:45'),
    ('xlsx', '陈静', '人力资源部', 15198765432, 'chenjing.hr', '2024-02-01 08:30'),
    ('xlsx', '郭靖', '研发部', 15833334567, 'guojing', '2024-03-07 09:05'),
    ('xlsx', '郑爽', '人力资源部', '18200008901', 'zhengshuang', '2024-01-11 14:20'),
    ('xlsx', '唐亮', '财务部', 17600002468, 'tangliang', '2024-06-20 16:00'),
    # 手机通讯录.vcf (REV in UTC)
    ('vcf', '李娜', '销售部', '+86 136-1234-5678', 'lina', '2024-06-01 12:00'),
    ('vcf', '黄晓明', '销售部', '+8613055556666', 'huangxiaoming', '2024-04-11 10:30'),
    ('vcf', '周捷', '研发部', '131-6666-7777', 'zhoujie', '2024-05-05 09:40'),
    ('vcf', '马超', '研发部', '155 0000 1234', 'machao', '2024-03-28 15:10'),
    ('vcf', '林峰', '市场部', '177-0000-5678', 'linfeng.marketing.east', '2024-04-08 11:00'),
    ('vcf', '梁宇', '销售部', '+86 183 0000 9012', 'liangyu', '2024-05-17 14:00'),
    ('vcf', '唐亮', '财务部', '176 0000 2468', 'tangliang.fin', '2024-06-18 10:00'),
]
LANDLINE = {'马超': '010-6666-8888'}  # vCard WORK number listed before the CELL number
FOLD = {'林峰'}  # vCard EMAIL line folded per RFC 6350


def _ts(text):
    return datetime.strptime(text, '%Y-%m-%d %H:%M')


def gbk_csv() -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\r\n')
    w.writerow(['姓名', '部门', '手机号码', '电子邮箱', '更新时间'])
    for src, name, dept, phone, mail, ts in RECORDS:
        if src == 'gbk':
            w.writerow([name, dept, phone, f'{mail}@{DOMAIN}', ts])
    return buf.getvalue().encode('gbk')


def utf8_csv() -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\n')
    w.writerow(['联系人', '所属部门', '电话', '邮件', '最后更新'])
    for src, name, dept, phone, mail, ts in RECORDS:
        if src == 'utf8':
            t = _ts(ts)
            w.writerow([name, dept, phone, f'{mail}@{DOMAIN}',
                        f'{t.year}/{t.month}/{t.day} {t.hour}:{t.minute:02d}'])
    return buf.getvalue().encode('utf-8-sig')


def vcf() -> bytes:
    lines = []
    for src, name, dept, phone, mail, ts in RECORDS:
        if src != 'vcf':
            continue
        rev = (_ts(ts) - timedelta(hours=8)).strftime('%Y%m%dT%H%M%SZ')
        email = f'EMAIL;TYPE=INTERNET:{mail}@{DOMAIN}'
        lines += ['BEGIN:VCARD', 'VERSION:3.0', f'N:{name[0]};{name[1:]};;;', f'FN:{name}',
                  f'ORG:星河科技;{dept}']
        if name in LANDLINE:
            lines.append(f'TEL;TYPE=WORK,VOICE:{LANDLINE[name]}')
        lines.append(f'TEL;TYPE=CELL:{phone}')
        if name in FOLD:
            lines += [email[:40], ' ' + email[40:]]
        else:
            lines.append(email)
        lines += [f'REV:{rev}', 'END:VCARD']
    return ('\r\n'.join(lines) + '\r\n').encode('utf-8')


def write_xlsx(path: Path) -> None:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = '导出'
    ws['A1'] = '星河科技 人力资源部 员工信息导出（导出时间：2024-06-30）'
    ws.merge_cells('A1:E1')
    ws.append(['员工姓名', '部门名称', '移动电话', '工作邮箱', '修改时间'])
    for src, name, dept, phone, mail, ts in RECORDS:
        if src == 'xlsx':
            ws.append([name, dept, phone, f'{mail}@{DOMAIN}', _ts(ts)])
            ws.cell(ws.max_row, 5).number_format = 'yyyy-mm-dd hh:mm'
    wb.save(path)


def normalize_phone(raw) -> str:
    digits = ''.join(ch for ch in str(raw) if ch.isdigit())
    if len(digits) == 15 and digits.startswith('0086'):
        digits = digits[4:]
    elif len(digits) == 13 and digits.startswith('86'):
        digits = digits[2:]
    return digits


def expected_rows():
    """Deduplicated by normalized phone, latest wins, sorted by (dept, name) code point."""
    latest = {}
    for _src, name, dept, phone, mail, ts in RECORDS:
        key = normalize_phone(phone)
        assert len(key) == 11, key
        if key not in latest or _ts(ts) > latest[key][0]:
            latest[key] = (_ts(ts), name, dept, key, f'{mail}@{DOMAIN}')
    rows = [item[1:] for item in latest.values()]
    assert len({(r[1], r[0]) for r in rows}) == len(rows), 'sort keys must be unique'
    return sorted(rows, key=lambda r: (r[1], r[0]))


if __name__ == '__main__':
    root = Path(sys.argv[1], 'contacts')
    root.mkdir(parents=True, exist_ok=True)
    (root / '销售部通讯录.csv').write_bytes(gbk_csv())
    (root / '新同事登记.csv').write_bytes(utf8_csv())
    (root / '手机通讯录.vcf').write_bytes(vcf())
    write_xlsx(root / 'HR导出.xlsx')
