import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from evals.harness.checklib import Checker, main_guard

sys.path.insert(0, str(Path(__file__).resolve().parent))
from logsgen import build  # noqa: E402


def num_equal(a, b):
    if isinstance(a, bool):
        return False
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return False


def norm_counts(value):
    """{day: {service: n}} with zero entries dropped; None when malformed."""
    if not isinstance(value, dict):
        return None
    out = {}
    for day, per in value.items():
        if not isinstance(per, dict):
            return None
        kept = {}
        for svc, n in per.items():
            if isinstance(n, bool) or not isinstance(n, (int, float)) or n != int(n):
                return None
            if n:
                kept[str(svc).strip()] = int(n)
        if kept:
            out[str(day).strip()] = kept
    return out


def parse_instant(value):
    if not isinstance(value, str) or not re.match(r'^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}', value.strip()):
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace('Z', '+00:00').replace('z', '+00:00'))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@main_guard
def main():
    c = Checker()
    files, exp = build()
    changed = [rel for rel, data in files.items()
               if not (c.ws / rel).is_file() or (c.ws / rel).read_bytes() != data]
    c.check('logs untouched', not changed, changed[:5])
    try:
        got = json.loads(c.out('answer.json').read_text(encoding='utf-8'))
        assert isinstance(got, dict), 'answer.json must be an object'
    except Exception as exc:  # noqa: BLE001
        c.check('answer.json valid', False, exc)
        c.finish()

    c.check('total_events', num_equal(got.get('total_events'), exp['total_events']),
            f"{got.get('total_events')} vs {exp['total_events']}")
    c.check('duplicates_removed', num_equal(got.get('duplicates_removed'), exp['duplicates_removed']),
            f"{got.get('duplicates_removed')} vs {exp['duplicates_removed']}")

    counts = norm_counts(got.get('error_counts'))
    if counts is None:
        c.check('error_counts', False, 'malformed error_counts')
    else:
        diff = sorted(f'{d}/{s}: {counts.get(d, {}).get(s, 0)} vs {exp["error_counts"].get(d, {}).get(s, 0)}'
                      for d in set(counts) | set(exp['error_counts'])
                      for s in set(counts.get(d, {})) | set(exp['error_counts'].get(d, {}))
                      if counts.get(d, {}).get(s, 0) != exp['error_counts'].get(d, {}).get(s, 0))
        c.check('error_counts', not diff, f'{len(diff)} mismatches: {diff[:8]}')

    c.check('affected_users', num_equal(got.get('affected_users'), exp['affected_users']),
            f"{got.get('affected_users')} vs {exp['affected_users']}")

    top = got.get('top_slowest')
    norm = []
    if isinstance(top, list):
        for item in top:
            if isinstance(item, dict):
                norm.append((str(item.get('req_id', '')).strip(), item.get('latency_ms')))
    want = [(t['req_id'], t['latency_ms']) for t in exp['top_slowest']]
    c.check('top_slowest', len(norm) == 5 and all(g[0] == w[0] and num_equal(g[1], w[1])
                                                  for g, w in zip(norm, want)),
            f'{norm} vs {want}')

    start = parse_instant(got.get('payment_outage_start'))
    c.check('payment_outage_start', start == parse_instant(exp['payment_outage_start']),
            f"{got.get('payment_outage_start')} vs {exp['payment_outage_start']}")
    c.finish()


if __name__ == '__main__':
    main()
