"""Read-only session projections, timeline sync, sidebar queries, and validation helpers."""
from __future__ import annotations

from dataclasses import asdict
import json
from pathlib import Path
import sys
from typing import Any

from nova import desktop_delegation
from nova.attachments import AttachmentService
from nova.bridge_policy import bridge_path_policy
from nova.desktop_recovery import recovery_status
from nova.directories import checked_directory
from nova.material_status import material_status
from nova.usage import add_usage, empty_usage, normalize_usage, session_usage


def clipboard_files() -> list[str]:
    if sys.platform != 'win32':
        return []
    import ctypes
    from ctypes import wintypes

    user = ctypes.WinDLL('user32', use_last_error=True)
    shell = ctypes.WinDLL('shell32', use_last_error=True)
    user.GetClipboardData.argtypes = [wintypes.UINT]
    user.GetClipboardData.restype = wintypes.HANDLE
    shell.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
    shell.DragQueryFileW.restype = wintypes.UINT
    if not user.OpenClipboard(None):
        raise ValueError('clipboard_busy')
    try:
        handle = user.GetClipboardData(15)  # CF_HDROP
        if not handle:
            return []
        paths: list[str] = []
        for index in range(shell.DragQueryFileW(handle, 0xFFFFFFFF, None, 0)):
            size = shell.DragQueryFileW(handle, index, None, 0)
            buffer = ctypes.create_unicode_buffer(size + 1)
            shell.DragQueryFileW(handle, index, buffer, size + 1)
            paths.append(buffer.value)
        return paths
    finally:
        user.CloseClipboard()


def attachment_service(bridge: Any) -> AttachmentService:
    protected, denied, file_scope, trusted_paths = bridge_path_policy(bridge.args)
    return AttachmentService(
        bridge.store,
        bridge.store.path.parent / 'attachments',
        denied_paths=denied,
        protected_paths=protected,
        file_scope=file_scope,
        trusted_paths=trusted_paths,
    )


def require_active_session(bridge: Any, session: str) -> dict[str, Any]:
    info = bridge.store.session_info(session)
    if info.get('deleted_at') is not None:
        raise ValueError('session_deleted: 会话已删除')
    return info


def other_active_session(bridge: Any, session: str) -> str | None:
    for other_sid in tuple(bridge.tasks):
        if other_sid != session and bridge.busy(other_sid):
            return other_sid
    return bridge.store.other_active_root_session(session)


def page_limit(value: Any, maximum: int = 256) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError('invalid_page_limit')
    return min(value, maximum)


def event_cursor(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError('invalid_event_cursor')
    return value


def workspace_path(value: str) -> str:
    value = value.strip()
    if not value:
        return ''
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError('请输入文件夹的完整路径')
    try:
        return str(checked_directory(path))
    except ValueError as exc:
        raise ValueError(f'工作目录不可用：{exc}') from exc


def memory_workspace(bridge: Any, session: str | None) -> str | None:
    if not session:
        return None
    try:
        return bridge.store.session_info(session)['workspace']
    except KeyError:
        return None


def memory_warning(health: dict[str, Any]) -> str:
    parts = []
    if health.get('legacy_files'):
        parts.append(
            f"发现 {len(health['legacy_files'])} 份旧版记忆文件，可在当前页一键备份并迁移，或运行 `nova memory migrate --apply`。"
        )
    if health.get('warnings'):
        parts.append('; '.join(health['warnings']))
    return ' '.join(parts)


def sidebar_status(bridge: Any, info: dict[str, Any]) -> str:
    session = info['id']
    ctrl = bridge.controllers.get(session)
    if ctrl:
        from nova.approvals import ApprovalFacade

        if ctrl.approval or ApprovalFacade(ctrl).pending():
            return 'waiting_approval'
        if ctrl.question:
            return 'waiting_user'
        plugins = getattr(ctrl, 'plugins', None)
        delegate = plugins.get('subagents') if plugins is not None else None
        host = getattr(delegate, 'host', None)
        if host is not None and any(host.questions(ident) for ident in tuple(host.tasks)):
            return 'waiting_user'
    if bridge.busy(session):
        return 'stopping' if info.get('last_run_status') == 'stopping' else 'running'
    if bridge.errors.get(session):
        return 'failed'
    if info.get('unresolved_reviews'):
        return 'needs_review'
    if info.get('queued_count'):
        return 'queued'
    last_status = info.get('last_run_status')
    return 'idle' if last_status == 'needs_review' else (last_status or 'idle')


def model_settings(bridge: Any) -> dict[str, Any]:
    from nova.model.profiles import load_model_config
    from nova.model.resolve import resolve_model
    from nova.model.thinking import supported_efforts

    config = load_model_config(bridge.args.config_dir)
    options = []
    for ident in config.models:
        spec = resolve_model(config, profile_id=ident)
        presets = supported_efforts(spec)
        options.append({
            'id': ident,
            'model': spec.model_id,
            'channel': spec.channel_id,
            'protocol': spec.protocol,
            'efforts': list(presets),
            'default_effort': spec.reasoning_effort,
        })
    return {
        'models': options,
        'default_profile': resolve_model(config).profile_id,
        'session_models': config.run.get('session_models', list(config.models)),
    }


def selection_spec(bridge: Any, profile: Any, effort: Any = None) -> dict[str, Any]:
    from nova.model.profiles import load_model_config
    from nova.model.resolve import resolve_model
    from nova.model.thinking_auto import EFFORT_LEVELS

    config = load_model_config(bridge.args.config_dir)
    if not isinstance(profile, str) or profile not in config.models:
        raise ValueError('请选择已配置的模型')
    if effort is not None and (
        not isinstance(effort, str)
        or effort not in (config.models[profile].reasoning or {}).get('options', EFFORT_LEVELS)
    ):
        raise ValueError('该模型不支持此思考档位')
    cli = getattr(bridge.args, 'cli_options', frozenset())
    overrides = {
        key: getattr(bridge.args, key)
        for key in ('max_tokens', 'timeout', 'read_timeout', 'context_safety', 'reasoning_effort')
        if key in cli
    }
    if 'no_usage' in cli:
        overrides['stream_usage'] = not bridge.args.no_usage
    if effort is not None:
        overrides['reasoning_effort'] = effort
    spec = resolve_model(config, profile_id=profile, overrides=overrides)
    return {'profile_id': profile, 'source': 'explicit', 'spec': asdict(spec)}


def maintenance_warning(bridge: Any, session: str) -> dict[str, Any] | None:
    failure = bridge.store.latest_context_note_failure(session)
    if failure is None:
        return None
    seq, payload, published_since = failure
    from nova.context.diagnostics import NoteBuildError

    diagnostic = payload.get('diagnostic', {})
    safe = NoteBuildError(
        **{k: v for k, v in diagnostic.items() if k in {'category', 'stage', 'retryable', 'elapsed', 'code'}}
    ).payload()
    return dict(seq=seq, diagnostic=safe, published_since=published_since)


_PRICING_CONFIG_CACHE: dict[tuple[str, tuple[tuple[int, int] | None, ...]], tuple[dict[str, Any] | None, str | None]] = {}


def _pricing_and_default_profile(cfg_dir: Any) -> tuple[dict[str, Any] | None, str | None]:
    if cfg_dir is None:
        return None, None
    base = Path(cfg_dir)
    sig_parts: list[tuple[int, int] | None] = []
    for name in ('channels.toml', 'models.toml', 'settings.toml'):
        try:
            st = (base / name).stat()
            sig_parts.append((st.st_mtime_ns, st.st_size))
        except OSError:
            sig_parts.append(None)
    cache_key = (str(base), tuple(sig_parts))
    cached = _PRICING_CONFIG_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        from nova.model.profiles import load_model_config, model_pricing_map

        mcfg = load_model_config(cfg_dir)
        value = (model_pricing_map(mcfg) or None, mcfg.selection.get('main'))
    except Exception:
        value = (None, None)
    if len(_PRICING_CONFIG_CACHE) >= 16:
        _PRICING_CONFIG_CACHE.clear()
    _PRICING_CONFIG_CACHE[cache_key] = value
    return value


def controls(bridge: Any, session: str) -> dict[str, Any]:
    info = require_active_session(bridge, session)
    saved = json.loads(info.pop('main_model_json', None) or 'null')
    latest = bridge.store.latest_run_brief(session)
    ctrl = bridge.controllers.get(session)
    error = bridge.errors.get(session)
    if not error and latest and latest['status'] == 'failed':
        error = latest['end_reason']
    project = None
    if getattr(bridge.args, 'enable_projects', False):
        from nova.project.tools import project_summary

        project = project_summary(bridge.store, session)
    pricing_by_profile, default_profile = _pricing_and_default_profile(
        getattr(bridge.args, 'config_dir', None)
    )
    model_fallback = None
    if ctrl is not None and callable(getattr(getattr(ctrl, 'model', None), 'snapshot', None)):
        try:
            snap = ctrl.model.snapshot()
            fb = snap.get('fallback') if isinstance(snap, dict) else None
            if isinstance(fb, dict) and fb.get('profiles'):
                model_fallback = {
                    **fb,
                    'is_fallback': fb.get('active') != fb['profiles'][0],
                }
        except Exception:
            model_fallback = None
    recovery = recovery_status(
        bridge.store, session, latest, manager=getattr(ctrl, 'context_manager', None)
    )
    queued_count = (
        bridge.store.queued_task_count(session)
        if recovery['inputs'].get('queued', 0)
        else 0
    )
    return dict(
        usage=session_usage(
            bridge.store.db,
            session,
            pricing_by_profile=pricing_by_profile,
            default_profile_id=(saved['profile_id'] if saved else default_profile),
            db_path=bridge.store.path,
        ),
        project=project,
        session=info,
        approval_mode=bridge.store.approval_mode(session),
        file_scope=getattr(bridge.args, 'file_scope', 'workspace') or 'workspace',
        trusted_paths_count=len(getattr(bridge.args, 'trusted_paths', ()) or ()),
        model_selection=(
            {'profile': saved['profile_id'], 'effort': saved['spec'].get('reasoning_effort')}
            if saved else None
        ),
        model_fallback=model_fallback,
        busy=bridge.busy(session),
        live=dict(ctrl.live) if ctrl and getattr(ctrl, 'live', None) else None,
        materials=material_status(bridge.store, session),
        recovery=recovery,
        maintenance_warning=maintenance_warning(bridge, session),
        subagents=desktop_delegation.snapshot(bridge, session),
        question=ctrl.question if ctrl else None,
        approval=ctrl.approval if ctrl else None,
        error=error,
        queued_count=queued_count,
    )


def message_rows(
    bridge: Any,
    session: str,
    *,
    before: int | None = None,
    after: int | None = None,
    through: int | None = None,
    limit: int = 120,
) -> list[dict[str, Any]]:
    return bridge.store.visible_message_rows(
        session, before=before, after=after, through=through, limit=limit,
    )


def projection(
    bridge: Any,
    session: str,
    rows: list[Any],
    *,
    after: int | None = None,
    through: int | None = None,
    run_ids: Any = (),
) -> dict[str, Any]:
    messages = [
        dict(
            id=r['seq'],
            run=r['run_id'],
            role=r['role'],
            content=json.loads(r['content_json']),
            interrupted=bool(r['interrupted']),
            created_at=r['created_at'],
        )
        for r in rows
    ]
    seqs = [r['seq'] for r in rows if r['role'] == 'assistant']
    scoped_runs = (
        (set(run_ids) | {r['run_id'] for r in rows if r['run_id']})
        if after is not None
        else None
    )
    calls = bridge.store.projection_calls(
        session, message_seqs=seqs, after=after, through=through, run_ids=scoped_runs,
    )
    ids = set(run_ids) | {r['run_id'] for r in rows} | {c['run_id'] for c in calls}
    runs = bridge.store.run_briefs(session, ids)
    from nova.tools.steps import session_run_steps

    run_steps = session_run_steps(bridge.store, session, ids) if ids else {}
    return dict(messages=messages, calls=calls, runs=runs, run_steps=run_steps)


def history(bridge: Any, session: str, before: int | None = None, limit: int = 120) -> dict[str, Any]:
    limit = page_limit(limit)
    if before is not None:
        before = event_cursor(before)
    with bridge.store.read_snapshot():
        rows = message_rows(bridge, session, before=before, limit=limit + 1)
        has_more = len(rows) > limit
        rows = rows[-limit:]
        return dict(
            **projection(bridge, session, rows),
            history={'before': rows[0]['seq'] if rows else before, 'has_more': has_more},
        )


def snapshot(bridge: Any, session: str, limit: int = 120) -> dict[str, Any]:
    if hasattr(bridge.store, 'ensure_session_usage_cache'):
        bridge.store.ensure_session_usage_cache(session)
    with bridge.store.read_snapshot():
        page = history(bridge, session, limit=limit)
        latest = bridge.store.latest_run_id(session)
        if latest and not any(r['id'] == latest for r in page['runs']):
            row = bridge.store.run_brief(latest)
            if row is not None:
                page['runs'].append(row)
            from nova.tools.steps import session_run_steps

            page['run_steps'].update(session_run_steps(bridge.store, session, (latest,)))
        return dict(**controls(bridge, session), **page, cursor=bridge.store.latest_event_seq(session))


def sync(bridge: Any, session: str, cursor: int, limit: int = 128) -> dict[str, Any]:
    cursor, limit = event_cursor(cursor), page_limit(limit)
    if hasattr(bridge.store, 'ensure_session_usage_cache'):
        bridge.store.ensure_session_usage_cache(session)
    with bridge.store.read_snapshot():
        latest = bridge.store.latest_event_seq(session)
        events = bridge.store.sync_event_cursor_page(session, cursor, limit=limit)
        page = events[:limit]
        if cursor > latest or any(e['seq'] != cursor + i + 1 for i, e in enumerate(page)):
            return {'reset': True}
        end = page[-1]['seq'] if page else cursor
        if end < latest and not events:
            return {'reset': True}
        if end == cursor:
            proj: dict[str, Any] = {'messages': [], 'calls': [], 'runs': [], 'run_steps': {}}
        else:
            rows = message_rows(bridge, session, after=cursor, through=end, limit=limit)
            proj = projection(
                bridge,
                session,
                rows,
                after=cursor,
                through=end,
                run_ids={e['run_id'] for e in page if e['run_id']},
            )
        return dict(
            reset=False,
            from_cursor=cursor,
            next_cursor=end,
            has_more=len(events) > limit,
            **controls(bridge, session),
            **proj,
        )


def sidebar_data(bridge: Any, section: Any, session: str | None = None) -> dict[str, Any]:
    if section == 'memories':
        from nova.memory import Memory

        try:
            mem = Memory.for_runtime(bridge.args, bridge.store, initialize=False)
            workspace = memory_workspace(bridge, session)
            health = mem.health(workspace=workspace)
            found = mem.search(workspace=workspace, include_archived=True, limit=50)
            parts = []
            for entry in found['entries']:
                if entry['archived']:
                    continue
                parts.append(f"## {entry['title']} ({entry['kind']})\n{entry['summary']}")
            return {
                'text': '\n\n'.join(parts),
                'entries': found['entries'],
                'health': health,
                'warning': memory_warning(health),
                'read_only': True,
            }
        except (OSError, ValueError):
            return {'text': '', 'entries': [], 'warning': '记忆目录尚未初始化或不可用', 'read_only': True}
    if section == 'usage':
        from nova.usage import _step_profile, estimate_cost

        pricing_by_profile = None
        default_profile = None
        cfg_dir = getattr(bridge.args, 'config_dir', None)
        if cfg_dir is not None:
            try:
                from nova.model.profiles import load_model_config, model_pricing_map

                mcfg = load_model_config(cfg_dir)
                pricing_by_profile = model_pricing_map(mcfg) or None
                default_profile = mcfg.selection.get('main')
            except Exception:
                pricing_by_profile = None
        archive_shim = None
        if pricing_by_profile and bridge.store.path is not None:
            class _ArchiveShim:
                def __init__(self, path, conn):
                    self.path = Path(path)
                    self.db = conn

            archive_shim = _ArchiveShim(bridge.store.path, bridge.store.db)

        totals = empty_usage()
        step_count = 0
        history_rows = bridge.store.usage_history_rows(include_request_json=bool(pricing_by_profile))
        history_map: dict[str, dict[str, Any]] = {}
        run_costs: dict[str, dict[str, float]] = {}
        total_costs: dict[str, float] = {}
        samples: list[dict[str, Any]] = []
        for row in history_rows:
            item = history_map.setdefault(
                row['id'],
                {
                    'run': row['id'],
                    'session': row['session_id'],
                    'date': row['created_at'],
                    'workspace': row['workspace'],
                    'steps': 0,
                    **empty_usage(),
                },
            )
            has_step = row['step_id'] is not None
            if has_step:
                step_count += 1
                item['steps'] += 1
            usage = normalize_usage(row['usage_json']) if has_step else None
            if usage:
                add_usage(totals, usage)
                add_usage(item, usage)
                sample: dict[str, Any] = {'run': row['id'], 'date': row['step_date'], **empty_usage()}
                add_usage(sample, usage)
                if pricing_by_profile:
                    profile_id = _step_profile(
                        row['request_json'], default_profile_id=default_profile, archive_shim=archive_shim,
                    )
                    pricing = pricing_by_profile.get(profile_id) if profile_id else None
                    cost_item = estimate_cost(usage, pricing) if pricing else None
                    if cost_item is not None:
                        cur = cost_item['currency']
                        amt = cost_item['cost']
                        sample['estimated_cost'] = round(amt, 6)
                        sample['cost_currency'] = cur
                        rc = run_costs.setdefault(row['id'], {})
                        rc[cur] = rc.get(cur, 0.0) + amt
                        total_costs[cur] = total_costs.get(cur, 0.0) + amt
                samples.append(sample)
        rollup_fn = getattr(bridge.store, 'usage_rollup_rows', None)
        rollup_rows = rollup_fn() if callable(rollup_fn) else ()
        for rrow in rollup_rows:
            r_steps = int(rrow.get('steps') or 0)
            step_count += r_steps
            usage = {
                'prompt_tokens': int(rrow.get('prompt_tokens') or 0),
                'completion_tokens': int(rrow.get('completion_tokens') or 0),
                'total_tokens': int(rrow.get('total_tokens') or 0),
                'cached_tokens': int(rrow.get('cached_tokens') or 0),
                'cache_creation_tokens': int(rrow.get('cache_creation_tokens') or 0),
                'cache_input_tokens': int(rrow.get('cache_input_tokens') or 0),
                'cache_reported_steps': int(rrow.get('cache_reported_steps') or 0),
            }
            reported = int(rrow.get('reported_steps') or 0)
            for key in ('prompt_tokens', 'completion_tokens', 'total_tokens', 'cached_tokens',
                        'cache_creation_tokens', 'cache_input_tokens', 'cache_reported_steps'):
                totals[key] += usage[key]
            totals['reported_steps'] += reported
            if reported > 0 or r_steps > 0:
                profile_id = rrow.get('profile_id') or default_profile
                sample = {
                    'run': f"rollup:{rrow['day_utc']}:{rrow.get('profile_id') or ''}",
                    'date': f"{rrow['day_utc']}T12:00:00+00:00",
                    **empty_usage(),
                }
                for key in ('prompt_tokens', 'completion_tokens', 'total_tokens', 'cached_tokens',
                            'cache_creation_tokens', 'cache_input_tokens', 'cache_reported_steps'):
                    sample[key] = usage[key]
                sample['reported_steps'] = reported
                if pricing_by_profile and profile_id:
                    pricing = pricing_by_profile.get(profile_id)
                    cost_item = estimate_cost(usage, pricing) if pricing else None
                    if cost_item is not None:
                        cur = cost_item['currency']
                        amt = cost_item['cost']
                        sample['estimated_cost'] = round(amt, 6)
                        sample['cost_currency'] = cur
                        total_costs[cur] = total_costs.get(cur, 0.0) + amt
                samples.append(sample)
        for run_id, cdict in run_costs.items():
            if len(cdict) == 1:
                cur, amt = next(iter(cdict.items()))
                history_map[run_id]['estimated_cost'] = round(amt, 6)
                history_map[run_id]['cost_currency'] = cur
        result: dict[str, Any] = {'steps': step_count, **totals, 'history': list(history_map.values()), 'samples': samples}
        if len(total_costs) == 1:
            cur, amt = next(iter(total_costs.items()))
            result['estimated_cost'] = round(amt, 6)
            result['cost_currency'] = cur
        elif total_costs:
            result['cost_by_currency'] = {k: round(v, 6) for k, v in sorted(total_costs.items())}
        return result
    if section == 'capabilities':
        from nova.personas import library_for

        ctrl = bridge.controllers.get(session)
        return {
            'personas': library_for(bridge.store, bridge.args).list(),
            'tools': list(ctrl.tools.schemas(include_deferred=True)) if ctrl else [],
            'tools_loaded': ctrl is not None,
            'session': session if ctrl else None,
        }
    raise ValueError('Unsupported sidebar section')
