"""Read-only metric extraction from one isolated trial ``state.db``.

Timing buckets follow the 2026-11-08 daily validation method:
- model: ``request_started`` -> next assistant ``message`` of the same run
- gate:  assistant message -> first ``dispatch_intent`` of that step (approval + pre-dispatch hooks)
- tool:  union of ``dispatch_intent`` -> ``call_result`` intervals
- other: run wall time minus the above (context prep/compaction, post hooks, memory, persistence)

Token and cost totals cover the full execution tree: main agent ``steps``, delegated subagent
``steps``, and auxiliary compaction ``context_note_attempt`` events (including failed retries
and unpublished/discarded candidates). Calls where the provider reported no token counts are
tracked explicitly under ``unknown_usage_attempts`` rather than treated as zero cost.
"""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import datetime
from pathlib import Path


def _ts(text):
    return datetime.fromisoformat(text).timestamp()


def _union(intervals):
    total, end = 0.0, None
    for start, stop in sorted(intervals):
        if end is None or start > end:
            total += stop - start
            end = stop
        elif stop > end:
            total += stop - end
            end = stop
    return total


def _step_profile_id(raw_req, *, shim=None) -> str | None:
    if not raw_req:
        return None
    req = None
    try:
        if shim is not None:
            from nova.store import archive
            req = archive.load(shim, raw_req)
        else:
            req = json.loads(raw_req)
    except Exception:
        req = None
    model = req.get('model') if isinstance(req, dict) else None
    if isinstance(model, dict):
        fb = model.get('fallback') if isinstance(model.get('fallback'), dict) else {}
        ident = fb.get('active') or model.get('profile_id')
        return str(ident) if ident else None
    return None


def _accumulate_usage_and_cost(entries, *, pricing_by_profile=None):
    """Aggregate ``(raw_usage, profile_id, explicit_known_or_none)`` items into totals and cost."""
    from nova.usage import add_usage, empty_usage, estimate_cost, normalize_usage

    totals = empty_usage()
    cost_by_currency: dict[str, float] = {}
    cost_calls = 0
    unknown_calls = 0
    for raw_usage, profile_id, explicit_known in entries:
        usage = normalize_usage(raw_usage)
        if 'total_tokens' not in usage and 'prompt_tokens' in usage and 'completion_tokens' in usage:
            usage['total_tokens'] = usage['prompt_tokens'] + usage['completion_tokens']
        known = (
            bool(explicit_known)
            if explicit_known is not None else
            any(k in usage for k in ('prompt_tokens', 'completion_tokens', 'total_tokens'))
        )
        if not known:
            unknown_calls += 1
        add_usage(totals, usage)
        if pricing_by_profile and known and profile_id:
            pricing = pricing_by_profile.get(str(profile_id))
            if pricing:
                item = estimate_cost(usage, pricing)
                if item is not None:
                    cur = item['currency']
                    cost_by_currency[cur] = cost_by_currency.get(cur, 0.0) + item['cost']
                    cost_calls += 1
    return totals, cost_by_currency, cost_calls, unknown_calls


def _merge_usage(*buckets):
    from nova.usage import empty_usage

    merged = empty_usage()
    for bucket in buckets:
        for key, value in bucket.items():
            if key in merged and isinstance(value, int):
                merged[key] += value
    return merged


def _merge_costs(*cost_maps) -> dict[str, float]:
    merged: dict[str, float] = {}
    for cmap in cost_maps:
        for cur, amount in cmap.items():
            merged[cur] = merged.get(cur, 0.0) + amount
    return merged


def _token_summary(usage: dict) -> dict:
    prompt = usage['prompt_tokens']
    cached = usage['cached_tokens']
    return {
        'prompt_tokens': prompt,
        'completion_tokens': usage['completion_tokens'],
        'total_tokens': usage['total_tokens'],
        'cached_tokens': cached,
        'cache_creation_tokens': usage['cache_creation_tokens'],
        'cache_input_tokens': usage['cache_input_tokens'],
        'reported_steps': usage['reported_steps'],
        'cached_input_ratio': round(cached / prompt, 4) if prompt > 0 else None,
    }


def _model_ids(db, db_path, run_ids):
    """Best effort model IDs from request snapshots (archived snapshots are resolved)."""
    ids = Counter()
    try:
        from nova.store import archive
    except ImportError:  # pragma: no cover - harness always runs with nova importable
        archive = None

    class _Shim:
        path = Path(db_path)

    shim = _Shim()
    shim.db = db
    for run in run_ids:
        for (raw,) in db.execute('SELECT request_json FROM steps WHERE run_id=? ORDER BY ordinal', (run,)):
            try:
                req = archive.load(shim, raw) if archive else json.loads(raw)
            except Exception:  # noqa: BLE001 - metrics are best effort
                continue
            model = req.get('model') if isinstance(req, dict) else None
            if isinstance(model, dict):
                fallback = model.get('fallback') if isinstance(model.get('fallback'), dict) else {}
                ident = fallback.get('active') or model.get('profile_id') or model.get('model')
                if ident:
                    ids[str(ident)] += 1
    return dict(ids)


def extract(db_path: Path, *, pricing_by_profile=None) -> dict:
    db_path = Path(db_path)
    if not db_path.is_file():
        return {'available': False}
    db = sqlite3.connect(f'file:{db_path.as_posix()}?mode=ro', uri=True)
    try:
        runs = db.execute('SELECT id, parent_run_id, status, end_reason FROM runs').fetchall()
        top = [r for r in runs if r[1] is None]
        child_ids = [r[0] for r in runs if r[1] is not None]
        all_ids = [r[0] for r in runs]
        top_ids = {r[0] for r in top}
        child_id_set = set(child_ids)
        marks = ','.join('?' * len(all_ids)) or "''"
        steps_by_run = Counter(r for (r,) in db.execute(
            f'SELECT run_id FROM steps WHERE run_id IN ({marks})', all_ids))

        class _Shim:
            path = db_path

            def __init__(self, conn):
                self.db = conn

        shim = _Shim(db)
        step_rows = (
            db.execute(
                f'SELECT run_id, usage_json, request_json FROM steps WHERE run_id IN ({marks})',
                all_ids,
            ).fetchall()
            if pricing_by_profile else
            db.execute(
                f'SELECT run_id, usage_json, NULL FROM steps WHERE run_id IN ({marks})',
                all_ids,
            ).fetchall()
        )
        main_entries = [
            (u_raw, _step_profile_id(req_raw, shim=shim) if pricing_by_profile else None, None)
            for run_id, u_raw, req_raw in step_rows
            if run_id in top_ids
        ]
        delegated_entries = [
            (u_raw, _step_profile_id(req_raw, shim=shim) if pricing_by_profile else None, None)
            for run_id, u_raw, req_raw in step_rows
            if run_id in child_id_set
        ]
        main_usage, main_costs, _, main_unknown = _accumulate_usage_and_cost(
            main_entries, pricing_by_profile=pricing_by_profile,
        )
        del_usage, del_costs, _, del_unknown = _accumulate_usage_and_cost(
            delegated_entries, pricing_by_profile=pricing_by_profile,
        )

        # Auxiliary compaction note attempts & publication events (session- or run-scoped).
        compaction_events = db.execute(
            "SELECT kind, payload_json FROM events "
            "WHERE kind IN ('context_note_attempt', 'context_published', 'context_trimmed') "
            "ORDER BY seq",
        ).fetchall()
        published_jobs: set[str] = set()
        compactions_published = 0
        compactions_trimmed = 0
        raw_note_attempts: list[dict] = []
        for kind, payload_json in compaction_events:
            payload = json.loads(payload_json or '{}')
            if kind == 'context_published':
                compactions_published += 1
                if isinstance(payload.get('job_id'), str) and payload['job_id']:
                    published_jobs.add(payload['job_id'])
            elif kind == 'context_trimmed':
                compactions_trimmed += 1
            elif kind == 'context_note_attempt' and isinstance(payload, dict):
                raw_note_attempts.append(payload)

        aux_entries = []
        note_failed_attempts = 0
        note_unpublished_attempts = 0
        note_elapsed_ms = 0
        aux_models: Counter[str] = Counter()
        for item in raw_note_attempts:
            if item.get('status') != 'ok':
                note_failed_attempts += 1
            job_id = item.get('job_id')
            if not (isinstance(job_id, str) and job_id in published_jobs and item.get('status') == 'ok'):
                note_unpublished_attempts += 1
            elapsed = item.get('elapsed_ms')
            if isinstance(elapsed, int) and elapsed > 0:
                note_elapsed_ms += elapsed
            ident = item.get('profile_id') or item.get('model')
            if ident:
                aux_models[str(ident)] += 1
            explicit_known = item.get('usage_known') if isinstance(item.get('usage_known'), bool) else None
            aux_entries.append((item.get('usage'), item.get('profile_id'), explicit_known))

        aux_usage, aux_costs, _, aux_unknown = _accumulate_usage_and_cost(
            aux_entries, pricing_by_profile=pricing_by_profile,
        )

        tree_usage = _merge_usage(main_usage, del_usage, aux_usage)
        tree_costs = _merge_costs(main_costs, del_costs, aux_costs)
        step_unknown = main_unknown + del_unknown
        total_unknown = step_unknown + aux_unknown

        cost_block = None
        if len(tree_costs) == 1:
            currency, total_amount = next(iter(tree_costs.items()))
            cost_block = {
                'estimated': round(total_amount, 6),
                'currency': currency,
                'main': round(main_costs.get(currency, 0.0), 6),
                'delegated': round(del_costs.get(currency, 0.0), 6),
                'auxiliary': round(aux_costs.get(currency, 0.0), 6),
            }

        compaction_block = {
            'attempts': len(raw_note_attempts),
            'published': compactions_published,
            'trimmed': compactions_trimmed,
            'failed_attempts': note_failed_attempts,
            'unpublished_attempts': note_unpublished_attempts,
            'unknown_usage_attempts': aux_unknown,
            'elapsed_s': round(note_elapsed_ms / 1000.0, 2),
            'tokens': _token_summary(aux_usage),
            'models': dict(aux_models),
        }
        if len(aux_costs) == 1:
            aux_cur, aux_amt = next(iter(aux_costs.items()))
            compaction_block['cost'] = {'estimated': round(aux_amt, 6), 'currency': aux_cur}

        calls = db.execute(
            f'SELECT c.tool_name, c.state, c.effect, s.run_id FROM calls c JOIN steps s ON s.id=c.step_id '
            f'WHERE s.run_id IN ({marks})', all_ids).fetchall()
        events = db.execute(
            f'SELECT run_id, kind, payload_json, created_at FROM events WHERE run_id IN ({marks}) '
            f'ORDER BY seq', all_ids).fetchall()
        timing = {'model': 0.0, 'gate': 0.0, 'tool': 0.0, 'other': 0.0, 'run_wall': 0.0}
        approvals = Counter()
        retries = Counter()
        per_run = {}
        for run_id, kind, payload_json, created in events:
            per_run.setdefault(run_id, []).append((kind, json.loads(payload_json or '{}'), _ts(created)))
        for run_id, items in per_run.items():
            for kind, payload, _ in items:
                if kind == 'approval_assessed':
                    approvals[f"assessed_{payload.get('route') or 'unknown'}"] += 1
                    approvals[f"decision_{payload.get('decision') or 'unknown'}"] += 1
                elif kind in ('approval_requested', 'approval_decided'):
                    approvals[kind] += 1
                elif kind.startswith('model_retry_'):
                    retries[kind] += 1
            if run_id not in top_ids:
                continue
            start = next((t for k, _, t in items if k == 'run_started'), items[0][2])
            end = next((t for k, _, t in reversed(items) if k == 'run_ended'), items[-1][2])
            timing['run_wall'] += max(0.0, end - start)
            request_at = assistant_at = None
            dispatch_open = {}
            tool_spans = []
            for kind, payload, t in items:
                if kind == 'request_started':
                    if request_at is not None:  # failed/retried request without assistant reply
                        timing['model'] += t - request_at
                    if assistant_at is not None:  # gate rejected every call (nothing dispatched)
                        timing['gate'] += t - assistant_at
                    request_at, assistant_at = t, None
                elif kind == 'message' and payload.get('role') == 'assistant' and request_at is not None:
                    timing['model'] += t - request_at
                    request_at, assistant_at = None, t
                elif kind == 'dispatch_intent':
                    if assistant_at is not None:
                        timing['gate'] += t - assistant_at
                        assistant_at = None
                    dispatch_open[payload.get('call_id')] = t
                elif kind == 'call_result':
                    began = dispatch_open.pop(payload.get('call_id'), None)
                    if began is not None:
                        tool_spans.append((began, t))
            if request_at is not None:
                # Failed/exhausted final request before run_ended still spent model wait/retry time.
                timing['model'] += max(0.0, end - request_at)
            timing['tool'] += _union(tool_spans)
        timing['other'] = max(0.0, timing['run_wall'] - timing['model'] - timing['gate'] - timing['tool'])
        tools = Counter(c[0] for c in calls)
        main = top[0] if top else None
        return {
            'available': True,
            'run_status': main[2] if main else None,
            'end_reason': main[3] if main else None,
            'top_runs': len(top),
            'child_runs': len(child_ids),
            'steps': sum(steps_by_run[r] for r in top_ids),
            'child_steps': sum(steps_by_run[r] for r in child_ids),
            'tokens': _token_summary(tree_usage),
            'token_breakdown': {
                'main': _token_summary(main_usage),
                'delegated': _token_summary(del_usage),
                'auxiliary': _token_summary(aux_usage),
            },
            'compaction': compaction_block,
            'unknown_usage_attempts': total_unknown,
            'unknown_usage_breakdown': {'steps': step_unknown, 'auxiliary': aux_unknown},
            **({'cost': cost_block} if cost_block is not None else {}),
            'calls': len(calls),
            'call_states': dict(Counter(c[1] for c in calls)),
            'unknown_effects': sum(1 for c in calls if c[2] == 'unknown'),
            'tools': dict(tools.most_common()),
            'timing': {k: round(v, 2) for k, v in timing.items()},
            'approvals': dict(approvals),
            'model_retries': dict(retries),
            'models': _model_ids(db, db_path, sorted(top_ids)),
        }
    finally:
        db.close()


def find_state_db(data_dir: Path) -> Path:
    return Path(data_dir) / 'state' / 'state.db'
