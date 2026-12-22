"""Automation trigger rules; no Controller or desktop dependency."""
from datetime import date, datetime, timedelta, timezone
import math
import time
from zoneinfo import ZoneInfo

_MONTH_NAMES = {
    'JAN': 1, 'FEB': 2, 'MAR': 3, 'APR': 4, 'MAY': 5, 'JUN': 6,
    'JUL': 7, 'AUG': 8, 'SEP': 9, 'OCT': 10, 'NOV': 11, 'DEC': 12,
}
_DOW_NAMES = {
    'SUN': 0, 'MON': 1, 'TUE': 2, 'WED': 3, 'THU': 4, 'FRI': 5, 'SAT': 6,
}
_MAX_MONTH_DAY = {
    1: 31, 2: 29, 3: 31, 4: 30, 5: 31, 6: 30,
    7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31,
}


def number(value, low, high, name):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f'{name} must be between {low} and {high}')
    return value


def _validate_timezone(spec):
    tz_name = spec.get('timezone', 'UTC')
    if not isinstance(tz_name, str) or not tz_name.strip():
        raise ValueError('timezone must be a valid IANA timezone name')
    try:
        ZoneInfo(tz_name)
    except Exception as exc:
        raise ValueError(f'Invalid timezone: {tz_name}') from exc
    return tz_name


def _parse_local_time(raw_time):
    if not isinstance(raw_time, str):
        raise ValueError('Invalid local time')
    parts = raw_time.split(':')
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        raise ValueError('Invalid local time')
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError('Invalid local time')
    return hour, minute


def _parse_cron_atom(token, low, high, *, names=None, allow_seven=False):
    upper = token.upper()
    if names and upper in names:
        return names[upper]
    if not token.isdigit():
        raise ValueError(f'Invalid cron value: {token}')
    val = int(token)
    upper_bound = 7 if allow_seven else high
    if not low <= val <= upper_bound:
        raise ValueError(f'Cron value out of range ({low}-{upper_bound}): {token}')
    return val


def _parse_cron_field(raw, low, high, *, names=None, is_dow=False):
    if not raw:
        raise ValueError('Empty cron field')
    values = set()
    for part in raw.split(','):
        if not part:
            raise ValueError(f'Invalid cron list: {raw}')
        if '/' in part:
            pieces = part.split('/')
            if len(pieces) != 2 or not pieces[1].isdigit():
                raise ValueError(f'Invalid cron step: {part}')
            base, step = pieces[0], int(pieces[1])
            if step <= 0:
                raise ValueError(f'Cron step must be positive: {part}')
        else:
            base, step = part, 1

        if base == '*':
            start, end = low, high
        elif '-' in base:
            bounds = base.split('-')
            if len(bounds) != 2 or not bounds[0] or not bounds[1]:
                raise ValueError(f'Invalid cron range: {part}')
            start = _parse_cron_atom(bounds[0], low, high, names=names, allow_seven=is_dow)
            end = _parse_cron_atom(bounds[1], low, high, names=names, allow_seven=is_dow)
            if start > end:
                raise ValueError(f'Cron range start exceeds end: {part}')
        else:
            start = _parse_cron_atom(base, low, high, names=names, allow_seven=is_dow)
            if '/' in part:
                if is_dow and start == 7:
                    start = 0
                end = high
            else:
                values.add(0 if (is_dow and start == 7) else start)
                continue

        for val in range(start, end + 1, step):
            values.add(0 if (is_dow and val == 7) else val)

    if not values:
        raise ValueError(f'Cron field matched nothing: {raw}')
    return tuple(sorted(values))


def parse_cron(expr):
    """Parse strict 5-field Vixie cron: minute hour day-of-month month day-of-week."""
    if not isinstance(expr, str) or not expr.strip() or len(expr.strip()) > 120:
        raise ValueError('cron expression is required (5 fields: min hour dom month dow)')
    fields = expr.strip().split()
    if len(fields) != 5:
        raise ValueError('cron expression must have exactly 5 fields: min hour dom month dow')
    raw_min, raw_hour, raw_dom, raw_month, raw_dow = fields
    minutes = _parse_cron_field(raw_min, 0, 59)
    hours = _parse_cron_field(raw_hour, 0, 23)
    doms = _parse_cron_field(raw_dom, 1, 31)
    months = _parse_cron_field(raw_month, 1, 12, names=_MONTH_NAMES)
    dows = _parse_cron_field(raw_dow, 0, 6, names=_DOW_NAMES, is_dow=True)
    dom_wild = raw_dom == '*'
    dow_wild = raw_dow == '*'
    if not dom_wild and not any(d <= _MAX_MONTH_DAY[m] for m in months for d in doms):
        raise ValueError('Cron schedule matches no valid calendar dates')
    return minutes, hours, doms, months, dows, dom_wild, dow_wild


def weekly_days(spec):
    raw = spec.get('weekdays')
    if raw is not None:
        return tuple(sorted(set(raw)))
    return (spec['weekday'],)


def validate_schedule(spec):
    """Validate and normalize only trigger/schedule fields (used by validate and live preview)."""
    if not isinstance(spec, dict):
        raise ValueError('Task definition must be an object')
    spec = dict(spec)
    kind = spec.get('kind')
    if kind in ('interval', 'file', 'script'):
        spec['interval'] = number(spec.get('interval', 120), 10, 31536000, 'interval')
    elif kind == 'once':
        number(spec.get('at'), 0, 253402300799, 'at')
    elif kind in ('daily', 'weekly'):
        _validate_timezone(spec)
        _parse_local_time(spec.get('time', ''))
        if kind == 'weekly':
            if 'weekdays' in spec and spec['weekdays'] is not None:
                raw_days = spec['weekdays']
                if (
                    not isinstance(raw_days, list)
                    or not raw_days
                    or any(type(d) is not int or not 0 <= d < 7 for d in raw_days)
                ):
                    raise ValueError('weekdays must be a non-empty list of integers 0 (Monday) through 6')
                normalized = sorted(set(raw_days))
                spec['weekdays'] = normalized
                spec['weekday'] = normalized[0]
            elif type(spec.get('weekday')) is not int or not 0 <= spec['weekday'] < 7:
                raise ValueError('weekday must be 0 (Monday) through 6')
    elif kind == 'cron':
        _validate_timezone(spec)
        raw_cron = spec.get('cron', '')
        parse_cron(raw_cron)
        spec['cron'] = ' '.join(raw_cron.strip().split())
    else:
        raise ValueError('Unsupported trigger')
    return spec


_SESSION_POLICIES = frozenset({'reuse', 'fresh'})
_PERMISSION_PROFILES = frozenset({'inherit', 'readonly', 'trusted'})
_NOTIFY_MODES = frozenset({'never', 'failed', 'completed', 'always'})


def validate(spec):
    spec = validate_schedule(spec)
    for key, limit in [('name', 120), ('prompt', 16000)]:
        if not isinstance(spec.get(key), str) or not spec[key].strip() or len(spec[key]) > limit:
            raise ValueError(f'{key} is required (max {limit})')
    if spec.get('mode') not in ('auto', 'remind'):
        raise ValueError('Choose auto or remind')
    if type(spec.get('enabled', False)) is not bool:
        raise ValueError('enabled must be boolean')
    spec['max_steps'] = int(number(spec.get('max_steps', 24), 1, 100, 'max_steps'))
    spec['time_budget'] = number(spec.get('time_budget', 300), 10, 1800, 'time_budget')
    if 'session_policy' in spec:
        policy = spec['session_policy']
        if policy is None or policy == 'reuse':
            spec.pop('session_policy', None)
            spec.pop('keep_sessions', None)
        elif policy not in _SESSION_POLICIES:
            raise ValueError('session_policy must be reuse or fresh')
        else:
            spec['session_policy'] = policy
            spec['keep_sessions'] = int(number(spec.get('keep_sessions', 5), 1, 50, 'keep_sessions'))
    elif 'keep_sessions' in spec:
        spec.pop('keep_sessions', None)
    if 'permission_profile' in spec:
        perm = spec['permission_profile']
        if perm is None or perm == 'inherit':
            spec.pop('permission_profile', None)
        elif perm not in _PERMISSION_PROFILES:
            raise ValueError('permission_profile must be inherit, readonly, or trusted')
        else:
            spec['permission_profile'] = perm
    if 'notify_on' in spec:
        notify_on = spec['notify_on']
        if notify_on is None or notify_on == 'never':
            spec.pop('notify_on', None)
        elif notify_on not in _NOTIFY_MODES:
            raise ValueError('notify_on must be never, failed, completed, or always')
        else:
            spec['notify_on'] = notify_on
    if 'notify_desktop' in spec:
        val = spec['notify_desktop']
        if val is None or val is False:
            spec.pop('notify_desktop', None)
        elif type(val) is not bool:
            raise ValueError('notify_desktop must be boolean')
        else:
            spec['notify_desktop'] = True
    if 'notify_webhook' in spec:
        raw_url = spec['notify_webhook']
        if raw_url is None:
            spec.pop('notify_webhook', None)
        else:
            if not isinstance(raw_url, str):
                raise ValueError('notify_webhook must be a URL string')
            cleaned_url = raw_url.strip()
            if not cleaned_url:
                spec.pop('notify_webhook', None)
            else:
                if len(cleaned_url) > 512 or not (
                    cleaned_url.startswith('https://') or cleaned_url.startswith('http://')
                ):
                    raise ValueError('notify_webhook must be an http:// or https:// URL (max 512)')
                spec['notify_webhook'] = cleaned_url
    if 'suppress_noop' in spec:
        val = spec['suppress_noop']
        if val is None or val is False:
            spec.pop('suppress_noop', None)
        elif type(val) is not bool:
            raise ValueError('suppress_noop must be boolean')
        else:
            spec['suppress_noop'] = True
    if 'model_profile' in spec:
        raw_profile = spec['model_profile']
        if raw_profile is None:
            spec.pop('model_profile', None)
            spec.pop('model_effort', None)
        else:
            if not isinstance(raw_profile, str):
                raise ValueError('model_profile must be a string')
            cleaned = raw_profile.strip()
            if not cleaned:
                spec.pop('model_profile', None)
                spec.pop('model_effort', None)
            elif len(cleaned) > 120:
                raise ValueError('model_profile is too long (max 120)')
            else:
                spec['model_profile'] = cleaned
    if 'model_effort' in spec:
        raw_effort = spec['model_effort']
        if raw_effort is None or not spec.get('model_profile'):
            spec.pop('model_effort', None)
        else:
            if not isinstance(raw_effort, str):
                raise ValueError('model_effort must be a string')
            cleaned_effort = raw_effort.strip()
            if not cleaned_effort:
                spec.pop('model_effort', None)
            elif len(cleaned_effort) > 40:
                raise ValueError('model_effort is too long (max 40)')
            else:
                spec['model_effort'] = cleaned_effort
    kind = spec['kind']
    if kind in ('file', 'script') and (not isinstance(spec.get('path'), str) or not spec['path']):
        raise ValueError('An observer file is required')
    if kind == 'script' and spec.get('trusted_script') is not True:
        raise ValueError('Custom scripts require explicit trusted_script consent')
    return spec


def next_due(spec, after):
    """Strictly after `after`. Missed occurrences coalesce into one; no replay storm.

    Calendar schedules choose the first fold in DST overlaps and skip nonexistent times.
    """
    kind = spec['kind']
    if kind == 'once':
        return spec['at'] if spec['at'] > after else None
    if kind in ('interval', 'file', 'script'):
        return after + spec['interval']
    zone = ZoneInfo(spec.get('timezone', 'UTC'))
    local = datetime.fromtimestamp(after, zone)
    if kind == 'cron':
        minutes, hours, doms, months, dows, dom_wild, dow_wild = parse_cron(spec['cron'])
        month_set = set(months)
        dom_set = set(doms)
        dow_set = set(dows)
        day = local.date()
        end_year = day.year + 9
        while day.year <= end_year:
            if day.month not in month_set:
                nxt_month = next((m for m in months if m > day.month), None)
                if nxt_month is not None:
                    day = date(day.year, nxt_month, 1)
                else:
                    day = date(day.year + 1, months[0], 1)
                continue
            cron_dow = (day.weekday() + 1) % 7
            if dom_wild and dow_wild:
                day_ok = True
            elif dom_wild:
                day_ok = cron_dow in dow_set
            elif dow_wild:
                day_ok = day.day in dom_set
            else:
                day_ok = (day.day in dom_set) or (cron_dow in dow_set)
            if not day_ok:
                day += timedelta(days=1)
                continue
            for hour in hours:
                for minute in minutes:
                    candidate = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone, fold=0)
                    stamp = candidate.timestamp()
                    if stamp <= after:
                        continue
                    restored = datetime.fromtimestamp(stamp, timezone.utc).astimezone(zone)
                    if restored.replace(tzinfo=None) != candidate.replace(tzinfo=None):
                        continue
                    return stamp
            day += timedelta(days=1)
        raise ValueError('Cannot calculate next occurrence')

    hour, minute = _parse_local_time(spec['time'])
    if kind == 'weekly':
        allowed_days = set(weekly_days(spec))
        offsets = (offset for offset in range(54 * 7) if (local.date() + timedelta(days=offset)).weekday() in allowed_days)
    else:
        offsets = range(366)
    for offset in offsets:
        day = local.date() + timedelta(days=offset)
        candidate = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone, fold=0)
        stamp = candidate.timestamp()
        if stamp <= after:
            continue
        restored = datetime.fromtimestamp(stamp, timezone.utc).astimezone(zone)
        if restored.replace(tzinfo=None) != candidate.replace(tzinfo=None):
            continue
        return stamp
    raise ValueError('Cannot calculate next occurrence')


def preview_due(spec, *, after=None, count=3):
    """Return up to `count` upcoming trigger timestamps strictly after `after`."""
    normalized = validate_schedule(spec)
    count = max(1, min(int(count), 10))
    cursor = time.time() if after is None else float(after)
    results = []
    for _ in range(count):
        nxt = next_due(normalized, cursor)
        if nxt is None:
            break
        results.append(float(nxt))
        cursor = nxt
    return results


def count_missed(spec, due, clock, *, cap=1000):
    """Count additional scheduled occurrences strictly in (due, clock] coalesced into one fire."""
    if due is None or clock <= due:
        return 0
    kind = spec['kind']
    if kind == 'once':
        return 0
    if kind in ('interval', 'file', 'script'):
        interval = spec['interval']
        if interval <= 0:
            return 0
        return min(cap, max(0, int((clock - due) // interval)))
    cursor = due
    missed = 0
    while missed < cap:
        nxt = next_due(spec, cursor)
        if nxt is None or nxt > clock:
            break
        missed += 1
        cursor = nxt
    return missed
