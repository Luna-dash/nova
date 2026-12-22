"""Deterministic log corpus + ground truth shared by setup.py and check.py.

Two hosts write one file per local (+08:00) day for 20 days. Days 1-10 use the
legacy Python-logging text format (local time, no offset, multi-line tracebacks);
days 11-20 use JSON lines with ISO timestamps (node-a: +08:00, node-b: Z).
Every file after a host's first one starts with a repeat of the previous file's
last K records (rotation overlap); at the format switch the overlap is re-rendered
as JSON. JSON files that have a successor end with a truncated (unparsable) copy
of their last record. Some files are gzip-compressed.
"""
from __future__ import annotations

import gzip
import json
import random
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

SEED = 20240301
UTC = timezone.utc
LOCAL = timezone(timedelta(hours=8))
HOSTS = ('node-a', 'node-b')
SERVICES = ('auth', 'gateway', 'order', 'payment', 'search')
START = date(2024, 3, 1)
DAYS = 20
SWITCH = 10  # day index of the first JSON file
GZ = {('node-a', 2), ('node-a', 8), ('node-a', 13), ('node-a', 18),
      ('node-b', 4), ('node-b', 10), ('node-b', 16)}
OUTAGE_START = datetime(2024, 3, 19, 13, 47, 5, 512000, tzinfo=UTC)
PROBE_AT = datetime(2024, 3, 19, 15, 10, 42, 861000, tzinfo=UTC)
FIRST_AFTER_PROBE = PROBE_AT + timedelta(milliseconds=137)

INFO_MSGS = ['request ok', 'login ok', 'cache hit', 'order created', 'query served',
             'token refreshed', 'upstream returned ERROR 503, retried ok', '支付回调已确认',
             'healthcheck passed', 'config reloaded']
WARN_MSGS = ['slow upstream', 'retrying request', 'rate limit near threshold', '库存接近下限',
             'deprecated api used']
ERROR_MSGS = ['upstream timeout', 'db write failed', 'charge declined by gateway', '支付渠道超时',
              'unexpected null field', 'connection reset by peer']
DEBUG_MSGS = ['entering handler', 'payload parsed', 'span closed']
EXC_LINES = [
    ['psycopg2.errors.SerializationFailure: ERROR:  could not serialize access due to concurrent update'],
    ['TimeoutError: read timed out after 30000 ms'],
    ['ConnectionResetError: [Errno 104] Connection reset by peer'],
    ['KeyError: \'amount\''],
    ['requests.exceptions.HTTPError: 502 Server Error: ERROR from upstream'],
]


def _traceback(rng, svc):
    frames = []
    for _ in range(rng.randint(2, 5)):
        mod = rng.choice(['handler', 'client', 'repo', 'worker', 'retry'])
        frames.append(f'  File "/srv/{svc}/{mod}.py", line {rng.randint(10, 400)}, in {rng.choice(["run", "call", "save", "fetch"])}')
        frames.append(f'    {rng.choice(["return self._send(req)", "cur.execute(sql, args)", "resp.raise_for_status()", "data[key]"])}')
    return ['Traceback (most recent call last):', *frames, *rng.choice(EXC_LINES)]


def _events(rng):
    """Generate events per (host, day) in chronological order."""
    used_eids = set()

    def eid():
        while True:
            value = f'{rng.getrandbits(48):012x}'
            if value not in used_eids:
                used_eids.add(value)
                return value

    per_file = {}
    for host in HOSTS:
        recent = []
        for day in range(DAYS):
            local_midnight = datetime.combine(START + timedelta(days=day), datetime.min.time(), LOCAL)
            n = rng.randint(560, 680)
            offsets = sorted(rng.randrange(0, 86_400_000) for _ in range(n))
            items = []
            for off in offsets:
                ts = (local_midnight + timedelta(milliseconds=off)).astimezone(UTC)
                svc = rng.choice(SERVICES)
                level = rng.choices(['INFO', 'DEBUG', 'WARNING', 'ERROR', 'CRITICAL'],
                                    weights=[70, 5, 12, 11, 2])[0]
                if recent and rng.random() < 0.3:
                    req = rng.choice(recent)
                elif rng.random() < 0.05:
                    req = None
                else:
                    req = f'R{rng.randrange(10**6, 10**7)}'
                    recent = (recent + [req])[-20:]
                user = None if rng.random() < 0.15 else f'u{rng.randint(1, 6000):04d}'
                lat = int(min(5000, rng.lognormvariate(4.5, 0.9))) if rng.random() < 0.7 else None
                items.append({'eid': eid(), 'ts': ts, 'host': host, 'svc': svc, 'level': level,
                              'req': req, 'user': user, 'lat': lat, 'msg': '', 'stack': None,
                              'secs': False})
            per_file[(host, day)] = items

    # Payment outage: from OUTAGE_START every payment record is ERROR, except one
    # INFO health probe on node-b; the record right after the probe is node-a ERROR.
    window = (PROBE_AT - timedelta(seconds=60), PROBE_AT + timedelta(seconds=60))
    for items in per_file.values():
        items[:] = [e for e in items
                    if not (e['svc'] == 'payment' and window[0] <= e['ts'] <= window[1])]
        for e in items:
            if e['svc'] == 'payment' and e['ts'] >= OUTAGE_START:
                e['level'] = 'ERROR'
    for host, ts, level in (('node-b', PROBE_AT, 'INFO'), ('node-a', FIRST_AFTER_PROBE, 'ERROR'),
                            ('node-b', PROBE_AT - timedelta(milliseconds=2400), 'ERROR')):
        day = (ts.astimezone(LOCAL).date() - START).days
        items = per_file[(host, day)]
        items.append({'eid': eid(), 'ts': ts, 'host': host, 'svc': 'payment', 'level': level,
                      'req': f'R{rng.randrange(10**6, 10**7)}', 'user': f'u{rng.randint(1, 6000):04d}',
                      'lat': rng.randint(20, 900), 'msg': 'payment health probe ok' if level == 'INFO' else '',
                      'stack': None, 'secs': False})
        items.sort(key=lambda e: e['ts'])

    # Messages, tracebacks, unit choice for legacy latency.
    for (_host, day), items in per_file.items():
        for e in items:
            if not e['msg']:
                pool = {'INFO': INFO_MSGS, 'DEBUG': DEBUG_MSGS, 'WARNING': WARN_MSGS}.get(e['level'], ERROR_MSGS)
                e['msg'] = rng.choice(pool)
            if e['level'] in ('ERROR', 'CRITICAL') and rng.random() < 0.4:
                e['stack'] = _traceback(rng, e['svc'])
            if day < SWITCH and e['lat'] is not None and e['lat'] >= 1000 and rng.random() < 0.3:
                e['secs'] = True
    return per_file


def _plant_latencies(rng, per_file, overlaps):
    """Plant the slow requests (and decoys) that decide the top-5 ranking."""
    plants = [
        # (host, day, where, latency_ms, seconds-format)
        ('node-a', 3, 'mid', 14872, True),
        ('node-b', 9, 'tail', 13350, False),      # in overlap -> duplicated into gz JSON file
        ('node-a', 6, 'mid', 12004, False),       # request has a second, faster record
        ('node-b', 2, 'mid', 9874, True),
        ('node-a', 15, 'mid', 9311, False),
        ('node-b', 17, 'mid', 8820, False),
        ('node-a', 12, 'mid', 7400, False),
    ]
    for host, day, where, lat, secs in plants:
        items = per_file[(host, day)]
        if where == 'tail':
            e = items[-2]
            assert overlaps[(host, day + 1)] >= 2
        else:
            e = items[rng.randrange(len(items) // 4, 3 * len(items) // 4)]
        e['lat'], e['secs'] = lat, secs
        e['req'] = f'R{rng.randrange(10**6, 10**7)}'
        if lat == 12004:
            twin = items[items.index(e) + 1]
            twin['req'], twin['lat'], twin['secs'] = e['req'], 312, False


def _fmt_secs(lat):
    return f'{lat // 1000}.{lat % 1000:03d}s'


def _text_record(e):
    local = e['ts'].astimezone(LOCAL)
    if e['lat'] is None:
        took = '-'
    elif e['secs']:
        took = _fmt_secs(e['lat'])
    else:
        took = f"{e['lat']}ms"
    head = (f"{local:%Y-%m-%d %H:%M:%S},{local.microsecond // 1000:03d} {e['level']:<8} [{e['svc']}] "
            f"eid={e['eid']} req={e['req'] or '-'} user={e['user'] or '-'} took={took} msg={e['msg']}")
    return '\n'.join([head, *(e['stack'] or ())]) + '\n'


def _json_record(e, rng):
    if e['host'] == 'node-a':
        ts = e['ts'].astimezone(LOCAL).isoformat(timespec='milliseconds')
    else:
        ts = e['ts'].astimezone(UTC).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
    level = {'WARNING': 'warn'}.get(e['level'], e['level'].lower())
    obj = {'ts': ts, 'level': level, 'service': e['svc'], 'event_id': e['eid'], 'host': e['host']}
    if e['req'] is not None or rng.random() < 0.5:
        obj['req_id'] = e['req']
    if e['user'] is not None or rng.random() < 0.5:
        obj['user_id'] = e['user']
    if e['lat'] is not None or rng.random() < 0.5:
        obj['latency_ms'] = e['lat']
    obj['msg'] = e['msg']
    if e['stack']:
        obj['stack'] = '\n'.join(e['stack'])
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':')) + '\n'


def build():
    """Return (files: {relative path: bytes}, truth: dict)."""
    rng = random.Random(SEED)
    per_file = _events(rng)
    overlaps = {(h, d): rng.randint(3, 25) for h in HOSTS for d in range(1, DAYS)}
    _plant_latencies(rng, per_file, overlaps)

    files, complete_records = {}, 0
    render_rng = random.Random(SEED + 1)
    rendered = {}  # (host, day, eid) -> json text, so overlaps repeat byte-identical JSON
    for host in HOSTS:
        for day in range(DAYS):
            prev = per_file.get((host, day - 1), [])
            k = overlaps.get((host, day), 0)
            records = prev[-k:] if k else []
            records = records + per_file[(host, day)]
            stamp = (START + timedelta(days=day)).strftime('%Y%m%d')
            if day < SWITCH:
                body = ''.join(_text_record(e) for e in records)
                name = f'logs/{host}/app-{stamp}.log'
                complete_records += len(records)
            else:
                lines = []
                for e in records:
                    if e['eid'] not in rendered:
                        rendered[e['eid']] = _json_record(e, render_rng)
                    lines.append(rendered[e['eid']])
                complete_records += len(lines)
                if day + 1 < DAYS:  # rotated mid-write: last line truncated
                    last = lines[-1]
                    lines[-1] = last[:int(len(last) * 0.6)]
                    complete_records -= 1
                body = ''.join(lines)
                name = f'logs/{host}/events-{stamp}.jsonl'
            data = body.encode('utf-8')
            if (host, day) in GZ:
                files[name + '.gz'] = gzip.compress(data, mtime=0)
            else:
                files[name] = data

    events = [e for items in per_file.values() for e in items]
    return files, _truth(events, complete_records)


def _truth(events, complete_records):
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
    return {
        'total_events': len(events),
        'duplicates_removed': complete_records - len(events),
        'error_counts': {d: dict(sorted(v.items())) for d, v in sorted(counts.items())},
        'affected_users': len({e['user'] for e in errors if e['user']}),
        'top_slowest': [{'req_id': r, 'latency_ms': lat} for r, lat in top],
        'payment_outage_start': start.isoformat(timespec='milliseconds').replace('+00:00', 'Z'),
    }
