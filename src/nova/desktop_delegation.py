"""Desktop-only settings and safe projections for subagent delegation."""
from dataclasses import asdict
import json


def settings(store, session, *, default_mode='auto'):
    store.session_info(session)
    row = store.db.execute('SELECT spec_json FROM session_delegation_settings WHERE session_id=?',
                           (session,)).fetchone()
    value = json.loads(row[0]) if row else None
    if not value:
        return {'mode': default_mode, 'model': None, 'follow_main': False}
    # Legacy rows contain the bare frozen ResolvedModel.
    if 'profile_id' in value:
        return {'mode': 'auto', 'model': value, 'follow_main': False}
    raw_mode = value.get('mode')
    if raw_mode == 'explicit':
        raw_mode = 'auto'
    from nova.delegation.policy import validate_mode
    validate_mode(raw_mode)
    model = value.get('model')
    explicit_follow = bool(value.get('follow_main', False)) and model is None
    return {'mode': raw_mode, 'model': model, 'follow_main': explicit_follow}


def saved_spec(store, session):
    return settings(store, session)['model']


def saved_mode(store, session, *, default='auto'):
    return settings(store, session, default_mode=default)['mode']


def selection(store, session):
    spec = saved_spec(store, session)
    return {'profile': spec['profile_id'], 'model': spec['model_id']} if spec else None


_UNCHANGED = object()


async def select(bridge, session, profile=_UNCHANGED, *, mode=None, inherit_global=False):
    from nova.model.profiles import load_model_config
    from nova.model.resolve import resolve_model
    from nova.delegation.policy import validate_mode
    if hasattr(bridge, '_require_active_session'):
        bridge._require_active_session(session)
    if session in getattr(bridge, '_compacting_sessions', ()):
        raise ValueError('当前会话正在整理上下文，请等待完成后再切换子代理设置')
    default_mode = bridge._default_subagent_mode() if hasattr(bridge, '_default_subagent_mode') else 'auto'
    current = settings(bridge.store, session, default_mode=default_mode)
    run = bridge.store.latest_run_id(session)
    owned_reviews = [
        r for r in bridge.store.unresolved_reviews(session)
        if bridge.store._session_owns_review_run(session, r)
    ]
    if (bridge.busy(session) or bridge.store.queued_input_ids(session)
            or owned_reviews
            or (run and bridge.store.run(run)['status'] in
                ('running', 'waiting_user', 'waiting_approval', 'stopping'))):
        raise ValueError('请先结束当前任务、处理队列或待核查事项，再切换子代理设置')
    if profile == '__inherit_global__':
        inherit_global = True
        profile = _UNCHANGED
    if not inherit_global and profile is not _UNCHANGED and profile is not None and (not isinstance(profile, str) or not profile):
        raise ValueError('请选择已配置的模型')
    spec = current['model']
    follow_main = current['follow_main']
    if inherit_global:
        # Clear any session-local model override so the session inherits the global default.
        spec = None
        follow_main = False
    elif profile is None:
        # Explicitly choose to follow the session's main model (even if a global default_subagent_model is set).
        spec = None
        follow_main = True
    elif profile is not _UNCHANGED:
        spec = asdict(resolve_model(load_model_config(bridge.args.config_dir), profile_id=profile))
        follow_main = False
    if mode is None:
        mode = current['mode']
    validate_mode(mode)
    if hasattr(bridge, 'discard_controller'):
        await bridge.discard_controller(session)
    else:
        await bridge.host.discard(session)
    bridge.store.set_delegation_selection(session, {'mode': mode, 'model': spec, 'follow_main': follow_main})
    return selection(bridge.store, session)


def live_bridge(bridge, session):
    controller = bridge.controllers.get(session)
    plugins = getattr(controller, 'plugins', None) if controller else None
    return plugins.get('subagents') if plugins is not None else None


def snapshot(bridge, session):
    from datetime import datetime, timezone
    from nova.usage import add_usage, empty_usage, normalize_usage
    store = bridge.store
    delegate = live_bridge(bridge, session)
    host = delegate.host if delegate else None
    active_ids = tuple(ident for ident, task in host.tasks.items() if not task.done()) if host else ()
    from nova.store.capabilities import store_capabilities
    caps = store_capabilities(store)
    if not caps.delegations:
        rows = []
    else:
        if caps.delegation_origin_session:
            query = 'SELECT d.* FROM delegations d WHERE d.origin_session_id=?'
        else:
            query = ('SELECT d.* FROM delegations d JOIN runs r ON r.id=d.origin_run_id '
                     'WHERE r.session_id=?')
        if active_ids:
            placeholders = ','.join('?' for _ in active_ids)
            rows = store.db.execute(query + f' AND d.id IN ({placeholders})', (session, *active_ids)).fetchall()
            rows += store.db.execute(query + f' AND d.id NOT IN ({placeholders}) '
                                     'ORDER BY d.created_seq DESC LIMIT 20', (session, *active_ids)).fetchall()
            rows.sort(key=lambda row: row['created_seq'], reverse=True)
        else:
            rows = store.db.execute(query + ' ORDER BY d.created_seq DESC LIMIT 20', (session,)).fetchall()

    # Batch-load attempts, step counts, usage, roles, failure receipts, summaries, and latest attempt assistant text.
    ids = [row['id'] for row in rows]
    child_sessions = [row['child_session_id'] for row in rows]
    origin_calls = [row['origin_call_id'] for row in rows]
    attempts_by_id = {ident: [] for ident in ids}
    roles_by_id = {}
    scenarios_by_id = {}
    start_failure_by_id = {}
    resume_failure_by_id = {}
    summary_by_call = {}
    latest_input_by_id = {}
    msg_by_run = {}
    steps_by_run = {}
    end_time_by_run = {}
    usage_by_session = {}

    if ids:
        id_ph = ','.join('?' for _ in ids)
        cs_ph = ','.join('?' for _ in child_sessions)
        oc_ph = ','.join('?' for _ in origin_calls)

        for arow in store.db.execute(
            f'SELECT a.delegation_id, a.child_run_id, a.attempt_no, r.status, r.end_reason, r.created_at '
            f'FROM delegation_attempts a JOIN runs r ON r.id=a.child_run_id '
            f'WHERE a.delegation_id IN ({id_ph}) ORDER BY a.attempt_no', ids
        ):
            attempts_by_id[arow['delegation_id']].append(dict(arow))

        for srow in store.db.execute(
            f"SELECT delegation_id, kind, content FROM delegation_snapshots "
            f"WHERE kind IN ('role','scenario','start_failure','resume_failure') AND delegation_id IN ({id_ph})", ids
        ):
            if srow['kind'] == 'role':
                roles_by_id[srow['delegation_id']] = srow['content']
            elif srow['kind'] == 'scenario':
                try:
                    parsed_sc = json.loads(srow['content'])
                    if isinstance(parsed_sc, dict):
                        scenarios_by_id[srow['delegation_id']] = parsed_sc
                except ValueError:
                    pass
            elif srow['kind'] == 'start_failure':
                start_failure_by_id[srow['delegation_id']] = srow['content']
            elif srow['kind'] == 'resume_failure':
                resume_failure_by_id[srow['delegation_id']] = srow['content']

        for crow in store.db.execute(
            f'SELECT id, args_json FROM calls WHERE id IN ({oc_ph})', origin_calls
        ):
            try:
                parsed = json.loads(crow['args_json'])
                val = parsed.get('summary') if isinstance(parsed, dict) else None
                if isinstance(val, str) and val.strip():
                    summary_by_call[crow['id']] = val.strip()
            except ValueError:
                pass

        for irow in store.db.execute(
            f'SELECT d.delegation_id, i.state, i.run_id FROM delegation_inputs d '
            f'JOIN inputs i ON i.id=d.input_id WHERE d.delegation_id IN ({id_ph}) '
            f'ORDER BY i.accepted_seq DESC', ids
        ):
            latest_input_by_id.setdefault(irow['delegation_id'], (irow['state'], irow['run_id']))

        latest_run_ids = [alist[-1]['child_run_id'] for alist in attempts_by_id.values() if alist]
        if latest_run_ids:
            run_ph = ','.join('?' for _ in latest_run_ids)
            for mrow in store.db.execute(
                f"SELECT m.run_id, m.content_json FROM messages m "
                f"WHERE m.run_id IN ({run_ph}) AND m.role='assistant' AND m.content_json IS NOT NULL "
                f'ORDER BY m.seq DESC', latest_run_ids
            ):
                rid = mrow['run_id']
                if rid in msg_by_run:
                    continue
                try:
                    parsed = json.loads(mrow['content_json'])
                    if isinstance(parsed, dict):
                        txt = parsed.get('text')
                        has_calls = bool(parsed.get('calls'))
                    else:
                        txt = parsed
                        has_calls = False
                    if isinstance(txt, str) and txt.strip():
                        msg_by_run[rid] = (txt, has_calls)
                except ValueError:
                    pass
            for strow in store.db.execute(
                f'SELECT run_id, COUNT(*) AS cnt FROM steps WHERE run_id IN ({run_ph}) GROUP BY run_id',
                latest_run_ids,
            ):
                steps_by_run[strow['run_id']] = strow['cnt']
            for erow in store.db.execute(
                f"SELECT run_id, MAX(created_at) AS ended_at FROM events "
                f"WHERE run_id IN ({run_ph}) AND kind IN ('run_ended','recovered_for_review') GROUP BY run_id",
                latest_run_ids,
            ):
                end_time_by_run[erow['run_id']] = erow['ended_at']

        for urow in store.db.execute(
            f'SELECT r.session_id, st.usage_json FROM steps st JOIN runs r ON r.id=st.run_id '
            f'WHERE r.session_id IN ({cs_ph}) AND st.usage_json IS NOT NULL', child_sessions
        ):
            usage = normalize_usage(urow['usage_json'])
            if usage:
                if 'total_tokens' not in usage and 'prompt_tokens' in usage and 'completion_tokens' in usage:
                    usage['total_tokens'] = usage['prompt_tokens'] + usage['completion_tokens']
                bucket = usage_by_session.setdefault(urow['session_id'], empty_usage())
                add_usage(bucket, usage)

    def _parse_utc(raw_ts):
        dt = datetime.fromisoformat(raw_ts)
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt

    now_utc = datetime.now(timezone.utc)
    children = []
    for row in rows:
        ident = row['id']
        attempts = attempts_by_id.get(ident, ())
        latest = attempts[-1] if attempts else None
        latest_input = latest_input_by_id.get(ident)
        input_state, input_run_id = latest_input if latest_input else (None, None)
        status = latest['status'] if latest else 'pending'
        active = bool(host and ident in host.tasks and not host.tasks[ident].done())
        questions = host.questions(ident) if active else []
        child = host.controllers.get(ident) if active else None
        raw_approval = child.approval if child and not child.stop_requested else None
        approval = dict(raw_approval) if raw_approval and raw_approval.get('decision') is None else None
        live = dict(child.live) if child and isinstance(getattr(child, 'live', None), dict) else None
        if active:
            status = ('waiting_approval' if approval else 'waiting' if questions else
                      ('running' if child and child.active else 'queued'))
        else:
            if resume_failure_by_id.get(ident):
                status = 'failed'
            elif not latest and start_failure_by_id.get(ident):
                status = 'failed'
            elif input_run_id is None and input_state in ('rejected', 'cancelled'):
                status = 'cancelled'
            elif status in ('running', 'pending', 'waiting_user', 'waiting_approval', 'stopping'):
                status = 'interrupted'
        policy = json.loads(row['effective_policy_json'])
        profile_snap = json.loads(row['profile_snapshot_json'])
        role = roles_by_id.get(ident) or ('general' if policy.get('write') or policy.get('host_execute') else 'research')
        sc_meta = scenarios_by_id.get(ident)
        elapsed = None
        if latest and latest.get('created_at'):
            try:
                started = _parse_utc(latest['created_at'])
                ended_raw = end_time_by_run.get(latest['child_run_id'])
                if active and child and child.active == latest['child_run_id']:
                    ended = now_utc
                elif ended_raw:
                    ended = _parse_utc(ended_raw)
                else:
                    ended = None
                if ended is not None:
                    elapsed = round(max(0.0, (ended - started).total_seconds()), 1)
            except (ValueError, TypeError):
                elapsed = None
        u = usage_by_session.get(row['child_session_id'])
        usage_summary = (
            {'input_tokens': u['prompt_tokens'], 'output_tokens': u['completion_tokens'], 'total_tokens': u['total_tokens']}
            if u else None
        )
        # Separate start/resume failure errors from model-generated report text, and surface end_reason.
        report_text = None
        error_text = None
        if resume_failure_by_id.get(ident):
            error_text = resume_failure_by_id[ident]
        elif not latest and start_failure_by_id.get(ident):
            error_text = start_failure_by_id[ident]
        elif latest and not (input_run_id is None and input_state in ('queued', 'rejected', 'cancelled')):
            entry = msg_by_run.get(latest['child_run_id'])
            if entry is not None:
                txt, has_calls = entry
                if not active or not has_calls:
                    report_text = txt
        end_reason = latest.get('end_reason') if latest else None
        steps_count = (
            0 if (active and not (child and child.active == (latest['child_run_id'] if latest else None)))
            else (steps_by_run.get(latest['child_run_id'], 0) if latest else 0)
        )
        children.append({
            'id': ident,
            'origin_call_id': row['origin_call_id'],
            'parent_run': row['origin_run_id'],
            'task': json.loads(row['request_json']).get('task', ''),
            'summary': summary_by_call.get(row['origin_call_id']),
            'role': role,
            'scenario': sc_meta.get('id') if sc_meta else None,
            'scenario_name': sc_meta.get('name') if sc_meta else None,
            'mode': policy.get('mode', 'readonly'),
            'model': profile_snap.get('model_profile'),
            'attempts': len(attempts),
            'steps': steps_count,
            'elapsed_seconds': elapsed,
            'status': status,
            'end_reason': end_reason,
            'error': error_text,
            'active': active,
            'live': live,
            'usage': usage_summary,
            'questions': questions,
            'approval': approval,
            'report': report_text,
        })
    default_mode = bridge._default_subagent_mode() if hasattr(bridge, '_default_subagent_mode') else 'auto'
    global_default_model = getattr(getattr(bridge, 'args', None), 'default_subagent_model', None)
    cfg = settings(store, session, default_mode=default_mode)
    sel = selection(store, session)
    effective_default_model = None if (sel or cfg['follow_main']) else global_default_model
    follow_main = (sel is None) and (cfg['follow_main'] or not global_default_model)
    return {'selection': sel, 'mode': cfg['mode'],
            'follow_main': follow_main,
            'explicit_follow_main': bool(cfg['follow_main']) and sel is None,
            'default_model': effective_default_model,
            'global_default_model': global_default_model,
            'children': children}


async def action(bridge, session, request):
    ident = request.get('delegation_id')
    record = bridge.store.delegation(ident)
    if bridge.store.run(record['origin_run_id'])['session_id'] != session:
        raise ValueError('子任务不属于当前会话')
    if request['op'] == 'subagent_answer':
        receipt = bridge.store.delegation_answer_receipt(
            ident, request.get('question_id'), request.get('text'),
            request.get('dedup_key'), request.get('option_id'))
        if receipt is not None:
            return receipt
    delegate = live_bridge(bridge, session)
    host = delegate.host if delegate else None
    if not host or ident not in host.tasks:
        raise ValueError('子任务已不在当前运行中；不能自动续跑')
    if request['op'] == 'subagent_answer':
        return host.answer(ident, request.get('question_id'), request.get('text'),
                           request.get('dedup_key'), option_id=request.get('option_id'))
    if host.parent.active != record['origin_run_id'] or host.tasks[ident].done():
        raise ValueError('子任务已经结束')
    if request['op'] == 'subagent_message':
        text, key = request.get('text'), request.get('message_id')
        if not isinstance(text, str) or not text.strip() or len(text) > 12000:
            raise ValueError('消息须为1到12000字')
        if not isinstance(key, str) or not key or len(key) > 160:
            raise ValueError('缺少消息编号')
        result = bridge.store.send_delegation_message(
            ident, source_run_id=record['origin_run_id'], kind='message',
            text=text.strip(), dedup_key='desktop:' + key)
        return {'accepted': True, 'envelope_id': result['input_id']}
    host.cancel_child(ident)
    await host.wait(ident)
    return {'accepted': True}
