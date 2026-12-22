"""Generate a deterministic, slightly messy sales.csv into the workspace."""
import random
import sys
from pathlib import Path

REGIONS = ['华东', '华北', '华南', '西南']
PRODUCTS = {'保温杯': '59.90', '帆布包': '35.00', '笔记本': '12.50', '台灯': '129.00', '耳机': '199.00'}


def generate() -> str:
    rng = random.Random(20261208)
    rows = ['order_id,order_date,region,product,qty,unit_price,returned']
    for i in range(1, 641):
        month = rng.randint(1, 6)
        day = rng.randint(1, 28)
        region = rng.choice(REGIONS)
        if rng.random() < 0.08:
            region = f' {region} '
        product = rng.choice(list(PRODUCTS))
        qty = rng.choice([1, 1, 1, 2, 2, 3, 5, 10])
        price = PRODUCTS[product]
        returned = rng.choices(['no', 'yes', 'No', 'YES', 'no '], weights=[80, 8, 6, 3, 3])[0]
        rows.append(f'SO{i:05d},2026-{month:02d}-{day:02d},{region},{product},{qty},{price},{returned}')
    return '\n'.join(rows) + '\n'


if __name__ == '__main__':
    Path(sys.argv[1], 'sales.csv').write_text(generate(), encoding='utf-8')
