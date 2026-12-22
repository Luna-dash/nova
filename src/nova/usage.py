"""Provider-independent usage accounting; missing cache reports are not cache misses."""
import json
import sqlite3

TOKEN_KEYS = ('prompt_tokens', 'completion_tokens', 'total_tokens')


def normalize_usage(raw):
    try:
        raw = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}

    def count(value):
        return value if type(value) is int and value >= 0 else None

    prompt = count(raw.get('prompt_tokens', raw.get('input_tokens')))
    output = count(raw.get('completion_tokens', raw.get('output_tokens')))
    # Anthropic input_tokens excludes both cache reads and writes; OpenAI includes them.
    anthropic = 'cache_read_input_tokens' in raw or 'cache_creation_input_tokens' in raw
    cache_creation = count(raw.get('cache_creation_input_tokens')) if anthropic else None
    if anthropic and prompt is not None:
        prompt += sum(count(raw.get(k)) or 0 for k in ('cache_read_input_tokens', 'cache_creation_input_tokens'))
    result = {}
    if prompt is not None:
        result['prompt_tokens'] = prompt
    if output is not None:
        result['completion_tokens'] = output
    total = count(raw.get('total_tokens'))
    # Anthropic Messages never reports total_tokens (including non-cached turns that
    # only send input_tokens + output_tokens); synthesize total for that wire shape.
    anthropic_shape = anthropic or ('input_tokens' in raw and 'output_tokens' in raw and total is None)
    if anthropic_shape:
        total = prompt + output if prompt is not None and output is not None else None
    if total is not None:
        result['total_tokens'] = total
    cached = count(raw.get('cache_read_input_tokens')) if anthropic else None
    if not anthropic:
        details = raw.get('prompt_tokens_details') or raw.get('input_tokens_details')
        if isinstance(details, dict):
            cached = count(details.get('cached_tokens'))
        if cached is None:
            cached = count(raw.get('prompt_cache_hit_tokens'))
    if cache_creation is not None:
        result['cache_creation_tokens'] = cache_creation
    if prompt is not None and cached is not None and cached <= prompt:
        result.update(cached_tokens=cached, cache_input_tokens=prompt, cache_reported_steps=1)
    return result


def estimate_cost(usage, pricing):
    """Estimate monetary cost for one normalized usage dict given per-1M token rates."""
    if not isinstance(usage, dict) or not isinstance(pricing, dict):
        return None
    prompt = usage.get('prompt_tokens')
    output = usage.get('completion_tokens')
    if prompt is None and output is None:
        return None
    cached = usage.get('cached_tokens') or 0
    cache_write = usage.get('cache_creation_tokens') or 0
    uncached_prompt = max(0, (prompt or 0) - cached - cache_write)
    in_rate = float(pricing.get('input_per_1m', 0.0))
    out_rate = float(pricing.get('output_per_1m', 0.0))
    cached_rate = float(pricing.get('cached_input_per_1m', in_rate))
    write_rate = float(pricing.get('cache_write_per_1m', in_rate))
    cost = (
        uncached_prompt * in_rate
        + cached * cached_rate
        + cache_write * write_rate
        + (output or 0) * out_rate
    ) / 1_000_000.0
    return {'cost': cost, 'currency': str(pricing.get('currency') or 'USD')}


def _step_profile(raw_request, *, default_profile_id=None, archive_shim=None):
    if not raw_request:
        return default_profile_id
    req = None
    try:
        if isinstance(raw_request, str):
            parsed = json.loads(raw_request)
        else:
            parsed = raw_request
        if isinstance(parsed, dict) and isinstance(parsed.get('model_projection'), dict):
            model = parsed['model_projection'].get('model')
            if isinstance(model, dict):
                fb = model.get('fallback') if isinstance(model.get('fallback'), dict) else {}
                return fb.get('active') or model.get('profile_id') or default_profile_id
        if isinstance(parsed, dict) and '_nova_skeleton' in parsed:
            return default_profile_id
        if isinstance(parsed, dict) and '_nova_l4' in parsed:
            if archive_shim is not None:
                from nova.store import archive
                req = archive.load(archive_shim, raw_request)
            else:
                req = None
        else:
            req = parsed
    except Exception:
        req = None
    model = req.get('model') if isinstance(req, dict) else None
    if isinstance(model, dict):
        fb = model.get('fallback') if isinstance(model.get('fallback'), dict) else {}
        return fb.get('active') or model.get('profile_id') or default_profile_id
    return default_profile_id


USAGE_BUCKET_COLS = (
    'steps',
    'reported_steps',
    'input_reported_steps',
    'output_reported_steps',
    'total_reported_steps',
    'cache_reported_steps',
    'cost_eligible_steps',
    'prompt_tokens',
    'completion_tokens',
    'total_tokens',
    'cached_tokens',
    'cache_creation_tokens',
    'cache_input_tokens',
)


def _empty_bucket():
    return dict.fromkeys(USAGE_BUCKET_COLS, 0)


def _make_archive_shim(db, db_path):
    if db_path is None:
        return None
    from pathlib import Path

    class _Shim:
        def __init__(self, path, conn):
            self.path = Path(path)
            self.db = conn

    return _Shim(db_path, db)


def _accumulate_step(bucket, usage_json):
    bucket['steps'] += 1
    usage = normalize_usage(usage_json)
    # Combined usage total: all prompt-side buckets plus output, without adding cache twice.
    if 'total_tokens' not in usage and 'prompt_tokens' in usage and 'completion_tokens' in usage:
        usage['total_tokens'] = usage['prompt_tokens'] + usage['completion_tokens']
    has_prompt = 'prompt_tokens' in usage
    has_completion = 'completion_tokens' in usage
    bucket['input_reported_steps'] += int(has_prompt)
    bucket['output_reported_steps'] += int(has_completion)
    bucket['total_reported_steps'] += int('total_tokens' in usage)
    bucket['cost_eligible_steps'] += int(has_prompt or has_completion)
    add_usage(bucket, usage)
    return usage


def _has_usage_cache_tables(db) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_usage_state'"
    ).fetchone() is not None


def _upsert_buckets(db, session, deltas):
    if not deltas:
        return
    cols = ', '.join(USAGE_BUCKET_COLS)
    placeholders = ', '.join('?' for _ in USAGE_BUCKET_COLS)
    updates = ', '.join(f'{c} = {c} + excluded.{c}' for c in USAGE_BUCKET_COLS)
    sql = (
        f'INSERT INTO session_usage_buckets(session_id, profile_id, {cols}) '
        f'VALUES (?, ?, {placeholders}) '
        f'ON CONFLICT(session_id, profile_id) DO UPDATE SET {updates}'
    )
    for profile_id, bucket in deltas.items():
        db.execute(sql, (session, profile_id, *(bucket[c] for c in USAGE_BUCKET_COLS)))


def sync_session_usage_cache(db, session, *, db_path=None) -> bool:
    """Incrementally materialize per-profile step usage for ``session`` inside a write transaction."""
    if not _has_usage_cache_tables(db):
        return False
    state = db.execute(
        'SELECT dirty, max_step_rowid, max_run_rowid FROM session_usage_state WHERE session_id=?',
        (session,),
    ).fetchone()
    archive_shim = _make_archive_shim(db, db_path)
    if state is None or int(state['dirty']) != 0:
        db.execute('DELETE FROM session_usage_buckets WHERE session_id=?', (session,))
        rows = db.execute(
            'SELECT st.rowid AS step_rowid, r.rowid AS run_rowid, st.state, st.usage_json, st.request_json '
            'FROM runs r JOIN steps st ON st.run_id=r.id '
            'WHERE r.session_id=? ORDER BY st.rowid ASC',
            (session,),
        ).fetchall()
        deltas: dict[str, dict[str, int]] = {}
        max_step = 0
        max_run = 0
        for row in rows:
            if row['state'] == 'request_started':
                break
            profile_id = _step_profile(row['request_json'], default_profile_id=None, archive_shim=archive_shim) or ''
            bucket = deltas.setdefault(profile_id, _empty_bucket())
            _accumulate_step(bucket, row['usage_json'])
            max_step = int(row['step_rowid'])
            if int(row['run_rowid']) > max_run:
                max_run = int(row['run_rowid'])
        _upsert_buckets(db, session, deltas)
        db.execute(
            'INSERT INTO session_usage_state(session_id, dirty, max_step_rowid, max_run_rowid) '
            'VALUES (?, 0, ?, ?) '
            'ON CONFLICT(session_id) DO UPDATE SET dirty=0, max_step_rowid=excluded.max_step_rowid, '
            'max_run_rowid=excluded.max_run_rowid',
            (session, max_step, max_run),
        )
        return True

    max_step = int(state['max_step_rowid'])
    max_run = int(state['max_run_rowid'])
    rows = db.execute(
        'SELECT st.rowid AS step_rowid, r.rowid AS run_rowid, st.state, st.usage_json, st.request_json '
        'FROM runs r JOIN steps st ON st.run_id=r.id '
        'WHERE r.session_id=? AND r.rowid>=? AND st.rowid>? ORDER BY st.rowid ASC',
        (session, max_run, max_step),
    ).fetchall()
    if not rows:
        return True
    deltas = {}
    new_max_step = max_step
    new_max_run = max_run
    for row in rows:
        if row['state'] == 'request_started':
            break
        profile_id = _step_profile(row['request_json'], default_profile_id=None, archive_shim=archive_shim) or ''
        bucket = deltas.setdefault(profile_id, _empty_bucket())
        _accumulate_step(bucket, row['usage_json'])
        new_max_step = int(row['step_rowid'])
        if int(row['run_rowid']) > new_max_run:
            new_max_run = int(row['run_rowid'])
    if deltas:
        _upsert_buckets(db, session, deltas)
        db.execute(
            'UPDATE session_usage_state SET max_step_rowid=?, max_run_rowid=? WHERE session_id=?',
            (new_max_step, new_max_run, session),
        )
    return True


def _merge_bucket_into_totals(totals, bucket, *, profile_id, pricing_by_profile, default_profile_id,
                              cost_by_currency):
    for key in (
        'steps', 'reported_steps', 'input_reported_steps', 'output_reported_steps',
        'total_reported_steps', 'cache_reported_steps', 'prompt_tokens', 'completion_tokens',
        'total_tokens', 'cached_tokens', 'cache_creation_tokens', 'cache_input_tokens',
    ):
        totals[key] += int(bucket[key])
    cost_steps = 0
    if pricing_by_profile and int(bucket['cost_eligible_steps']) > 0:
        effective_profile = profile_id or default_profile_id
        pricing = pricing_by_profile.get(effective_profile) if effective_profile else None
        if pricing:
            usage_for_cost = {
                'prompt_tokens': int(bucket['prompt_tokens']),
                'completion_tokens': int(bucket['completion_tokens']),
                'cached_tokens': int(bucket['cached_tokens']),
                'cache_creation_tokens': int(bucket['cache_creation_tokens']),
            }
            item = estimate_cost(usage_for_cost, pricing)
            if item is not None:
                cur = item['currency']
                cost_by_currency[cur] = cost_by_currency.get(cur, 0.0) + item['cost']
                cost_steps = int(bucket['cost_eligible_steps'])
    return cost_steps


def session_usage(db, session, *, pricing_by_profile=None, default_profile_id=None, db_path=None):
    """Whole-session accounting, independent of message pagination or controller lifetime."""
    totals = dict(steps=0, input_reported_steps=0, output_reported_steps=0,
                  total_reported_steps=0, **empty_usage())
    cost_by_currency: dict[str, float] = {}
    cost_reported_steps = 0

    state = None
    try:
        state = db.execute(
            'SELECT dirty, max_step_rowid, max_run_rowid FROM session_usage_state WHERE session_id=?',
            (session,),
        ).fetchone()
    except sqlite3.OperationalError:
        state = None

    if state is not None and int(state['dirty']) == 0:
        max_step = int(state['max_step_rowid'])
        max_run = int(state['max_run_rowid'])
        bucket_rows = db.execute(
            'SELECT profile_id, ' + ', '.join(USAGE_BUCKET_COLS) + ' '
            'FROM session_usage_buckets WHERE session_id=?',
            (session,),
        ).fetchall()
        for brow in bucket_rows:
            cost_reported_steps += _merge_bucket_into_totals(
                totals,
                brow,
                profile_id=brow['profile_id'],
                pricing_by_profile=pricing_by_profile,
                default_profile_id=default_profile_id,
                cost_by_currency=cost_by_currency,
            )
        tail_sql = (
            'SELECT st.usage_json, st.request_json FROM runs r JOIN steps st ON st.run_id=r.id '
            'WHERE r.session_id=? AND r.rowid>=? AND st.rowid>?'
            if pricing_by_profile else
            'SELECT st.usage_json FROM runs r JOIN steps st ON st.run_id=r.id '
            'WHERE r.session_id=? AND r.rowid>=? AND st.rowid>?'
        )
        tail_rows = db.execute(tail_sql, (session, max_run, max_step)).fetchall()
        if tail_rows:
            archive_shim = _make_archive_shim(db, db_path) if pricing_by_profile else None
            for row in tail_rows:
                tmp_bucket = _empty_bucket()
                _accumulate_step(tmp_bucket, row['usage_json'])
                pid = (
                    _step_profile(row['request_json'], default_profile_id=None, archive_shim=archive_shim) or ''
                    if pricing_by_profile else ''
                )
                cost_reported_steps += _merge_bucket_into_totals(
                    totals,
                    tmp_bucket,
                    profile_id=pid,
                    pricing_by_profile=pricing_by_profile,
                    default_profile_id=default_profile_id,
                    cost_by_currency=cost_by_currency,
                )
    else:
        archive_shim = _make_archive_shim(db, db_path) if pricing_by_profile else None
        sql = ('SELECT st.usage_json, st.request_json FROM steps st JOIN runs r ON r.id=st.run_id '
               'WHERE r.session_id=?'
               if pricing_by_profile else
               'SELECT st.usage_json FROM steps st JOIN runs r ON r.id=st.run_id WHERE r.session_id=?')
        for row in db.execute(sql, (session,)):
            tmp_bucket = _empty_bucket()
            _accumulate_step(tmp_bucket, row['usage_json'])
            pid = (
                _step_profile(row['request_json'], default_profile_id=None, archive_shim=archive_shim) or ''
                if pricing_by_profile else ''
            )
            cost_reported_steps += _merge_bucket_into_totals(
                totals,
                tmp_bucket,
                profile_id=pid,
                pricing_by_profile=pricing_by_profile,
                default_profile_id=default_profile_id,
                cost_by_currency=cost_by_currency,
            )

    if cost_by_currency:
        totals['cost_reported_steps'] = cost_reported_steps
        if len(cost_by_currency) == 1:
            currency, amount = next(iter(cost_by_currency.items()))
            totals['estimated_cost'] = round(amount, 6)
            totals['cost_currency'] = currency
        else:
            totals['cost_by_currency'] = {k: round(v, 6) for k, v in sorted(cost_by_currency.items())}
    return totals


def empty_usage():
    return dict.fromkeys(
        (*TOKEN_KEYS, 'cached_tokens', 'cache_creation_tokens', 'cache_input_tokens',
         'cache_reported_steps', 'reported_steps'),
        0,
    )


def add_usage(target, usage):
    target['reported_steps'] += bool(usage)
    for key, value in usage.items():
        target[key] += value
