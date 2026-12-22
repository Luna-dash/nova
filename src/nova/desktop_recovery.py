"""Read-only session recovery facts, independent of timeline pagination."""
from nova.store.runs import RECOVERABLE_TIMEOUT_CALL_SQL
from nova.task_lineage import task_state


def task_maintenance(store, run):
    """Project durable task checkpoint state only; never inspect files or invoke maintenance."""
    root, state = task_state(store, run)
    ledger = state.get('ledger')
    if ledger:
        ledger = {key: ledger.get(key) for key in ('path', 'evidence', 'run_id')}
        ledger.update(verification='model_reported_receipt', observation=None)
        # Only correlate a finalized host observation from the receipt's own run.
        # Exact path matching avoids assuming aliases refer to the same file.
        receipt_run = ledger['run_id']
        if receipt_run and store.run(receipt_run)['session_id'] == store.run(run)['session_id']:
            outcome = store.task_outcome(receipt_run) or {}
            verification = (outcome.get('content') or {}).get('file_verification') or {}
            observed = next((item for item in verification.get('files', [])
                             if item.get('path') == ledger['path']), None)
            if observed:
                ledger['observation'] = {key: observed.get(key) for key in
                                         ('status', 'bytes', 'sha256')}
                ledger['observation']['observed_at'] = verification.get('observed_at')
    checkpoint = state.get('checkpoint')
    refresh = state.get('needs_refresh') if checkpoint else None
    return {'task_id': root, 'run_id': run, 'checkpoint': checkpoint,
            'checkpoint_run': state.get('checkpoint_run'),
            'source_through_seq': state.get('source_through_seq'),
            'needs_refresh': refresh,
            'refresh_basis': ('input_applied' if refresh is True else
                              'checkpoint_saved' if refresh is False else 'unknown'),
            'ledger': ledger}


def recovery_status(store, session, latest, *, manager=None, limit=12):
    limit = max(1, min(int(limit), 50))
    inputs = dict(store.db.execute(
        'SELECT state, COUNT(*) FROM inputs WHERE session_id=? GROUP BY state',
        (session,)).fetchall())
    pending = (
        store.db.execute(
            "SELECT id,kind,state,run_id,accepted_seq FROM inputs WHERE session_id=? "
            "AND state='queued' ORDER BY accepted_seq LIMIT ?", (session, limit)
        ).fetchall()
        if inputs.get('queued', 0)
        else []
    )
    from nova.store.capabilities import store_capabilities
    caps = store_capabilities(store)
    if not caps.delegations:
        child_rows = []
    elif caps.delegation_origin_session:
        child_rows = store.db.execute(
            'SELECT child_session_id FROM delegations WHERE origin_session_id=?', (session,)
        ).fetchall()
    else:
        child_rows = store.db.execute(
            'SELECT d.child_session_id FROM delegations d JOIN runs r ON r.id=d.origin_run_id '
            'WHERE r.session_id=?', (session,)
        ).fetchall()
    owned_sessions = [session] + [row[0] for row in child_rows]
    sess_ph = ','.join('?' for _ in owned_sessions)
    unknown_from = f'''FROM calls c
        CROSS JOIN steps s ON s.id=c.step_id
        CROSS JOIN runs r ON r.id=s.run_id
        WHERE (c.effect='unknown' OR c.state='unknown')
        AND r.session_id IN ({sess_ph})
        AND NOT {RECOVERABLE_TIMEOUT_CALL_SQL}
        AND NOT EXISTS (SELECT 1 FROM events e
                        WHERE e.run_id=r.id AND e.kind='review_resolved')'''
    unknown_count = store.db.execute('SELECT COUNT(*) ' + unknown_from, owned_sessions).fetchone()[0]
    unknown = (
        store.db.execute(
            'SELECT c.id,c.tool_name,c.state,c.effect,s.run_id ' + unknown_from +
            ' ORDER BY r.rowid DESC,s.ordinal,c.ordinal LIMIT ?', (*owned_sessions, limit)
        ).fetchall()
        if unknown_count
        else []
    )
    approvals = store.db.execute(f'''SELECT a.id,a.state,c.tool_name,c.state AS call_state,s.run_id
        FROM approvals a
        CROSS JOIN calls c ON c.id=a.call_id
        CROSS JOIN steps s ON s.id=c.step_id
        CROSS JOIN runs r ON r.id=s.run_id
        WHERE a.state='pending' AND r.session_id IN ({sess_ph})
        ORDER BY r.rowid DESC,s.ordinal,c.ordinal''', owned_sessions).fetchall()
    checkpoint = store.context_checkpoint(session)
    newer = store.db.execute('SELECT COUNT(*) FROM messages WHERE session_id=? AND seq>?',
                            (session, checkpoint['through_seq'])).fetchone()[0]
    last = latest and dict(latest)
    if last:
        # Only the store's finalized outcome knows whether a declaration survived
        # later user corrections. Never infer success from assistant prose.
        last['outcome'] = store.task_outcome(last['id'])
        last['review_resolved'] = bool(store.db.execute(
            "SELECT 1 FROM events WHERE run_id=? AND kind='review_resolved' LIMIT 1",
            (last['id'],),
        ).fetchone())
    unresolved_reviews = [
        run_id for run_id in store.unresolved_reviews(session)
        if store._session_owns_review_run(session, run_id)
    ]
    budget = getattr(manager, 'budget', None) if manager is not None else None
    return {
        'latest_run': last,
        'unresolved_reviews': unresolved_reviews,
        'task': task_maintenance(store, last['id']) if last else None,
        'inputs': {'accepted': sum(inputs.values()), 'applied': inputs.get('applied', 0),
                   'queued': inputs.get('queued', 0), 'rejected': inputs.get('rejected', 0),
                   'pending': [dict(row) for row in pending],
                   'has_more': inputs.get('queued', 0) > len(pending)},
        'unknown_calls': {'count': unknown_count, 'items': [dict(row) for row in unknown],
                          'has_more': unknown_count > len(unknown)},
        'approvals': {'count': len(approvals), 'items': [dict(row) for row in approvals[:limit]],
                      'has_more': len(approvals) > limit},
        'note': {'version': checkpoint['version'], 'through_seq': checkpoint['through_seq'],
                 'trimmed_seq': checkpoint['trimmed_seq'], 'newer_messages': newer,
                 'latest_event_seq': store.latest_event_seq(session),
                 # Deferred work is currently process-local, not a durable event.
                 # Missing diagnostics after restart do not mean maintenance succeeded.
                 'live_diagnostic': None if manager is None else {
                     'building': manager.task is not None and not manager.task.done(),
                     'publication': manager.last.get('publication'),
                     'deferrals': getattr(manager, 'deferrals', 0),
                     'input_estimate': manager.last.get('input_estimate'),
                     'prepare': getattr(budget, 'prepare', None),
                     'trigger': getattr(budget, 'trigger', None),
                     'target': getattr(budget, 'target', None),
                     'profile': (getattr(manager, 'budget_diagnostic', None) or {}).get('profile'),
                     'trigger_source': (getattr(manager, 'budget_diagnostic', None) or {}).get('trigger_source'),
                     'meter_scale': round(getattr(manager, '_meter_scale', 1.0), 2)}},
    }
