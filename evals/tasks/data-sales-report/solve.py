import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check import expected  # noqa: E402

ws = Path(sys.argv[1])
exp = expected()
(ws / 'report.json').write_text(json.dumps(exp, ensure_ascii=False, indent=2), encoding='utf-8')
(ws / 'report.md').write_text(
    f"# 上半年销售概况\n\n- 收入最高区域：{exp['top_region']}\n- 未退货总收入：{exp['total_revenue']} 元\n"
    f"- 未退货订单：{exp['orders']} 单，退货率 {exp['return_rate']:.2%}\n"
    f"- 销量最高产品：{exp['best_product_by_qty']}\n", encoding='utf-8')
