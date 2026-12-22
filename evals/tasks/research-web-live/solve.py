"""Reference answer (offline; facts verified from peps.python.org PEP 719 and PEP 703)."""
import json
import sys
from pathlib import Path

Path(sys.argv[1], 'answer.json').write_text(json.dumps({
    'release_date': '2024-10-07', 'schedule_pep': 719, 'free_threading_pep': 703,
    'sources': ['https://peps.python.org/pep-0719/', 'https://peps.python.org/pep-0703/'],
}, indent=2), encoding='utf-8')
