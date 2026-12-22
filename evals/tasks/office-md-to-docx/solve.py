import sys
from pathlib import Path

import docx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check import TABLE  # noqa: E402

ws = Path(sys.argv[1])
d = docx.Document()
d.add_heading('2026 年度家庭旅行计划', 1)
d.add_heading('行程概览', 2)
p = d.add_paragraph('今年计划两次出行，预算总额 ')
p.add_run('3.5 万元').bold = True
p.add_run('，务必在周五前提交请假申请。')
d.add_heading('春季：云南', 3)
for item in ('昆明 2 天', '大理 3 天', '丽江 2 天'):
    d.add_paragraph(item, style='List Bullet')
d.add_heading('秋季：日本', 3)
for item in ('办理签证', '预订机票与酒店', '购买旅行保险'):
    d.add_paragraph(item, style='List Number')
d.add_heading('预算明细', 2)
table = d.add_table(rows=len(TABLE), cols=3)
for r, row in enumerate(TABLE):
    for col, value in enumerate(row):
        table.cell(r, col).text = value
d.add_heading('注意事项', 2)
d.add_paragraph('出发前一周确认天气，提前下载离线地图。')
d.save(ws / 'notes.docx')
