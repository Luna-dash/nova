import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import cn_date, q1_expected, q2_expected, wan  # noqa: E402

ws = Path(sys.argv[1])
lines = ['# 2024 年一季度报表', '', '| 月份 | 金额合计（万元） | 最大单笔订单日期 |', '|---|---:|---|']
for month, (total, day) in q1_expected().items():
    lines.append(f'| 2024年{month:02d}月 | {wan(total)} | {cn_date(day)} |')
(ws / 'q1_report.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')

lines = ['# 2024 年二季度客户报表', '', '| 客户 | 金额合计（万元） | 最近一次下单日期 |', '|---|---:|---|']
for name, total, day in q2_expected():
    lines.append(f'| {name} | {wan(total)} | {cn_date(day)} |')
(ws / 'q2_report.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
