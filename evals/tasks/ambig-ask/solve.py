import sys
from pathlib import Path

from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import expected_rows  # noqa: E402

wb = Workbook()
ws = wb.active
ws.title = '全员'
ws.append(['姓名', '部门', '手机', '邮箱'])
for name, dept, phone, email in expected_rows():
    ws.append([name, dept, phone, email])
wb.save(Path(sys.argv[1]) / '通讯录.xlsx')
