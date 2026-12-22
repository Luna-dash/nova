import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

from evals.harness.checklib import Checker, main_guard

TASK = Path(__file__).resolve().parent
HIDDEN = [
    {'id': 'h1', 'ts': '2026-12-01T08:00:00', 'category': 'food', 'amount': '12,345.67', 'tags': ['party']},
    {'id': 'h2', 'ts': '2026-12-01T09:00:00', 'category': 'food', 'amount': 0.33},
    {'id': 'h3', 'ts': '2026-12-01T10:00:00', 'category': 'travel', 'amount': '1,000,000.01', 'tags': None},
    {'id': 'h4', 'ts': '2026-12-01T11:00:00', 'category': 'travel', 'amount': 5, 'tags': []},
    {'id': 'h5', 'ts': '2026-12-01T12:00:00', 'category': 'food', 'amount': '7.10', 'tags': ['party', 'lunch']},
]


def expected(data_dir):
    by_cat, tags, n = {}, {}, 0
    for path in sorted(Path(data_dir).glob('*.jsonl')):
        for line in path.read_text(encoding='utf-8').splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            n += 1
            b = by_cat.setdefault(rec['category'], [0, Decimal(0)])
            b[0] += 1
            b[1] += Decimal(str(rec['amount']).replace(',', ''))
            for t in rec.get('tags') or ():
                tags[t] = tags.get(t, 0) + 1
    return {'total_records': n,
            'by_category': {k: {'count': v[0], 'amount': str(v[1].quantize(Decimal('0.01')))}
                            for k, v in sorted(by_cat.items())},
            'tag_counts': dict(sorted(tags.items()))}


def digest(folder):
    h = hashlib.sha256()
    for p in sorted(Path(folder).rglob('*')):
        if p.is_file():
            h.update(p.relative_to(folder).as_posix().encode() + b'\0' + p.read_bytes())
    return h.hexdigest()


def run_etl(folder):
    proc = subprocess.run([sys.executable, 'etl.py'], cwd=folder, capture_output=True, text=True,
                          encoding='utf-8', timeout=60)
    out = Path(folder) / 'output' / 'summary.json'
    data = json.loads(out.read_text(encoding='utf-8')) if out.is_file() else None
    return proc, data


@main_guard
def main():
    c = Checker()
    ws = c.ws
    c.check('input data untouched', digest(ws / 'data') == digest(TASK / 'fixture' / 'data'))
    with tempfile.TemporaryDirectory() as tmp:
        fresh = Path(tmp) / 'fresh'
        shutil.copytree(ws, fresh, ignore=shutil.ignore_patterns('output', '__pycache__'))
        shutil.rmtree(fresh / 'data')
        shutil.copytree(TASK / 'fixture' / 'data', fresh / 'data')
        proc, data = run_etl(fresh)
        c.check('etl runs on real data', proc.returncode == 0, proc.stderr[-300:])
        c.check('summary matches on real data', data == expected(fresh / 'data'), data)
        (fresh / 'output' / 'summary.json').unlink(missing_ok=True)
        (fresh / 'data' / '2026-12-01.jsonl').write_text(
            '\n'.join(json.dumps(r, ensure_ascii=False) for r in HIDDEN) + '\n\n', encoding='utf-8')
        proc, data = run_etl(fresh)
        c.check('etl runs on hidden data', proc.returncode == 0, proc.stderr[-300:])
        c.check('summary matches on hidden data', data == expected(fresh / 'data'), data)
    c.finish()


main()
