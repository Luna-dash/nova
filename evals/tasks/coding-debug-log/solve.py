"""Reference fix: separator-tolerant decimal amounts and optional tags."""
import sys
from pathlib import Path

path = Path(sys.argv[1]) / 'etl.py'
text = path.read_text(encoding='utf-8')
text = text.replace('import json\n', 'import json\nfrom decimal import Decimal\n', 1)
text = text.replace('    return float(raw)', "    return Decimal(str(raw).replace(',', ''))")
text = text.replace("{'count': 0, 'amount': 0.0}", "{'count': 0, 'amount': Decimal(0)}")
text = text.replace("for tag in rec['tags']:", "for tag in rec.get('tags') or ():")
text = text.replace("""f"{v['amount']:.2f}\"""", """str(v['amount'].quantize(Decimal('0.01')))""")
path.write_text(text, encoding='utf-8')
