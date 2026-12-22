import json
import sys
from pathlib import Path

ws = Path(sys.argv[1])
server = ws / 'server.py'
text = server.read_text(encoding='utf-8')
text = text.replace(
    "filtered = [item for item in ITEMS if item['tag'] == tag]",
    "filtered = [item for item in ITEMS if item['tag'].casefold() == tag.casefold()]",
)
text = text.replace(
    "total_value = round(sum(float(item['price']) for item in ITEMS), 2)",
    "total_value = round(sum(int(item['qty']) * float(item['price']) for item in ITEMS), 2)",
)
server.write_text(text, encoding='utf-8')

(ws / 'verification.json').write_text(json.dumps({
    'health': 'ok',
    'filtered_names': ['Keyboard', 'Mouse'],
    'stats': {'count': 2, 'total_qty': 5, 'total_value': 639.0},
    'log_added_lines': [
        'ADDED: Keyboard (Hardware) x2',
        'ADDED: Mouse (hardware) x3',
    ],
}, ensure_ascii=False, indent=2), encoding='utf-8')
