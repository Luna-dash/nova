import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup import truth  # noqa: E402

with open(Path(sys.argv[1]) / 'feedback.csv', 'w', newline='', encoding='utf-8') as f:
    w = csv.writer(f)
    w.writerow(['file', 'category', 'product', 'order_id'])
    for name, row in sorted(truth().items()):
        w.writerow([name, row['category'], row['product'], row['order_id']])
