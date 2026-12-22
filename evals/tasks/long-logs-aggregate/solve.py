"""Reference solution: parse the corpus from disk (independently of the generator)."""
import gzip
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

LOCAL = timezone(timedelta(hours=8))
HEAD = re.compile(r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d{3}) (\w+)\s+\[(\w+)\] eid=(\w+) '
                  r'req=(\S+) user=(\S+) took=(\S+) msg=')


def read(path):
    data = path.read_bytes()
    if path.suffix == '.gz':
        data = gzip.decompress(data)
    return data.decode('utf-8')


def records(ws):
    for path in sorted((ws / 'logs').rglob('*')):
        if not path.is_file():
            continue
        text = read(path)
        if '.jsonl' in path.name:
            for line in text.splitlines():
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue  # truncated by rotation
                ts = datetime.fromisoformat(obj['ts'].replace('Z', '+00:00')).astimezone(timezone.utc)
                yield {'eid': obj['event_id'], 'ts': ts, 'level': obj['level'].upper(),
                       'svc': obj['service'], 'req': obj.get('req_id'), 'user': obj.get('user_id'),
                       'lat': obj.get('latency_ms')}
        else:
            for line in text.splitlines():
                m = HEAD.match(line)
                if not m:
                    continue  # traceback continuation
                stamp, ms, level, svc, eid, req, user, took = m.groups()
                ts = datetime.strptime(stamp, '%Y-%m-%d %H:%M:%S').replace(
                    microsecond=int(ms) * 1000, tzinfo=LOCAL).astimezone(timezone.utc)
                if took == '-':
                    lat = None
                elif took.endswith('ms'):
                    lat = int(took[:-2])
                else:
                    secs, frac = took[:-1].split('.')
                    lat = int(secs) * 1000 + int(frac.ljust(3, '0'))
                yield {'eid': eid, 'ts': ts, 'level': level.upper(), 'svc': svc,
                       'req': None if req == '-' else req, 'user': None if user == '-' else user,
                       'lat': lat}


def main(ws):
    seen, total = {}, 0
    for r in records(ws):
        total += 1
        seen.setdefault(r['eid'], r)
    events = list(seen.values())
    errors = [e for e in events if e['level'] == 'ERROR']
    counts = defaultdict(lambda: defaultdict(int))
    for e in errors:
        counts[e['ts'].date().isoformat()][e['svc']] += 1
    slow = {}
    for e in events:
        if e['req'] and e['lat'] is not None:
            slow[e['req']] = max(slow.get(e['req'], -1), e['lat'])
    top = sorted(slow.items(), key=lambda kv: (-kv[1], kv[0]))[:5]
    payment = sorted((e for e in events if e['svc'] == 'payment'), key=lambda e: e['ts'])
    start = None
    for e in reversed(payment):
        if e['level'] != 'ERROR':
            break
        start = e['ts']
    answer = {
        'total_events': len(events),
        'duplicates_removed': total - len(events),
        'error_counts': {d: dict(v) for d, v in sorted(counts.items())},
        'affected_users': len({e['user'] for e in errors if e['user']}),
        'top_slowest': [{'req_id': r, 'latency_ms': lat} for r, lat in top],
        'payment_outage_start': start.isoformat(timespec='milliseconds').replace('+00:00', 'Z'),
    }
    (ws / 'answer.json').write_text(json.dumps(answer, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main(Path(sys.argv[1]))
