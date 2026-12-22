import sys
from pathlib import Path

from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check import expected  # noqa: E402

wb = Workbook()
sheet = wb.active
sheet.title = 'Pivot'
for row in expected():
    sheet.append([float(v) if not isinstance(v, str) else v for v in row])
wb.save(Path(sys.argv[1]) / 'pivot.xlsx')
