"""Run and step execution records for Store."""
from datetime import datetime, timezone
import json
from pathlib import Path

from nova.store.records import _without_attachment_data, encode, uid

RECOVERABLE_TIMEOUT_CALL_SQL = (
    "CASE WHEN c.tool_name='code_run' AND c.state='failed' "
    "AND json_valid(c.result_json) THEN "
    "COALESCE("
    "json_extract(c.result_json, '$.reason')='timeout' "
    "AND json_type(c.result_json, '$.process_tree_terminated')='true', "
    "0) ELSE 0 END"
)
UNRESOLVED_UNKNOWN_CALL_SQL = f"c.effect='unknown' AND NOT {RECOVERABLE_TIMEOUT_CALL_SQL}"


class RunMixin:
    """Mixin for Store; relies on self.db, self.transaction() and self._event()."""

    _UNRESOLVED_UNKNOWN_CALL_SQL = UNRESOLVED_UNKNOWN_CALL_SQL

    @staticmethod
    def _is_recoverable_timeout_call(call):
        if call.get('tool_name') != 'code_run' or call.get('state') != 'failed':
            return False
        raw = call.get('result_json')
        if not raw:
            return False
        try:
            result = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            return False
        return (isinstance(result, dict)
                and result.get('reason') == 'timeout'
                and result.get('process_tree_terminated') is True)

    def unresolved_reviews(self, session):
        """Find unresolved uncertain effects in overlapping workspaces or owned child delegations."""
        workspace = Path(self.workspace(session)).resolve()
        caps = self.capabilities
        if caps.delegation_origin_session:
            owned_sql = 'EXISTS (SELECT 1 FROM delegations d WHERE d.child_session_id=r.session_id AND d.origin_session_id=?)'
            params = (session,)
        elif caps.delegations:
            owned_sql = (
                'EXISTS (SELECT 1 FROM delegations d JOIN runs pr ON pr.id=d.origin_run_id '
                'WHERE d.child_session_id=r.session_id AND pr.session_id=?)'
            )
            params = (session,)
        else:
            owned_sql = '0'
            params = ()
        candidates = self.db.execute(f"""
            SELECT r.id, s.workspace,
                   {owned_sql} AS owned_child
            FROM runs r JOIN sessions s ON s.id=r.session_id
            WHERE r.id IN (
                SELECT id FROM runs WHERE status='needs_review'
                UNION
                SELECT st.run_id FROM calls c JOIN steps st ON st.id=c.step_id
                WHERE {self._UNRESOLVED_UNKNOWN_CALL_SQL}
            )
            AND NOT EXISTS (SELECT 1 FROM events e WHERE e.run_id=r.id AND e.kind='review_resolved')
            ORDER BY r.rowid
        """, params)
        return [r['id'] for r in candidates
                if r['owned_child']
                or workspace.is_relative_to(Path(r['workspace']).resolve())
                or Path(r['workspace']).resolve().is_relative_to(workspace)]

    def _session_owns_review_run(self, session, run_id):
        """Return True when run belongs directly to session or to a child delegation owned by session."""
        run_session = self.run(run_id)['session_id']
        if run_session == session:
            return True
        if not self.capabilities.delegations:
            return False
        row = self.db.execute(
            'SELECT r.session_id FROM delegations d JOIN runs r ON r.id=d.origin_run_id '
            'WHERE d.child_session_id=? LIMIT 1',
            (run_session,),
        ).fetchone()
        return row is not None and row['session_id'] == session

    def latest_owned_unresolved_review(self, session):
        """Return the latest unresolved review run owned by session (or its child delegations)."""
        pending = [
            r for r in self.unresolved_reviews(session)
            if self._session_owns_review_run(session, r)
        ]
        return pending[-1] if pending else None

    def resolve_review(self, session, run, note):
        if not isinstance(note, str) or not note.strip() or len(note) > 10000:
            raise ValueError('A bounded review note is required')
        with self.transaction():
            if (run not in self.unresolved_reviews(session)
                    or not self._session_owns_review_run(session, run)):
                raise ValueError('No unresolved review in this session')
            target = self.run(run)
            if target['status'] in ('running', 'waiting_user', 'waiting_approval', 'stopping'):
                raise ValueError('Recover or finish the active run before resolving review')
            payload = {'note': note}
            if target['session_id'] != session:
                payload['resolved_by_session'] = session
            self._event(target['session_id'], run, 'review_resolved', payload)

    def run(self, run):
        row = self.db.execute('SELECT * FROM runs WHERE id=?', (run,)).fetchone()
        if row is None:
            raise ValueError('Unknown run')
        return dict(row)

    def other_active_root_session(self, session):
        """Return another session ID with an active root run, or None."""
        row = self.db.execute(
            "SELECT session_id FROM runs WHERE session_id != ? "
            "AND status IN ('running','waiting_user','waiting_approval','stopping') "
            "AND parent_run_id IS NULL LIMIT 1",
            (session,),
        ).fetchone()
        return row['session_id'] if row else None

    def latest_run_brief(self, session):
        """Return {id, status, end_reason} for the latest run in session, or None."""
        row = self.db.execute(
            'SELECT id, status, end_reason FROM runs WHERE session_id=? ORDER BY rowid DESC LIMIT 1',
            (session,),
        ).fetchone()
        return dict(row) if row is not None else None

    def run_brief(self, run_id):
        """Return {id, status, end_reason} for a specific run ID, or None."""
        row = self.db.execute(
            'SELECT id, status, end_reason FROM runs WHERE id=?',
            (run_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    def run_briefs(self, session, run_ids):
        """Return ordered {id, status, end_reason} records for run_ids belonging to session."""
        ids = tuple(run_ids)
        if not ids:
            return []
        placeholders = ','.join('?' for _ in ids)
        rows = self.db.execute(
            f'SELECT id, status, end_reason FROM runs WHERE session_id=? AND id IN ({placeholders}) ORDER BY rowid',
            (session, *ids),
        ).fetchall()
        return [dict(r) for r in rows]

    def projection_calls(self, session, *, message_seqs=(), after=None, through=None, run_ids=None):
        """Return tool call rows attached to assistant message_seqs or changed within (after, through]."""
        clauses = []
        args = [session]
        seqs = tuple(message_seqs)
        if seqs:
            clauses.append('m.seq IN (' + ','.join('?' for _ in seqs) + ')')
            args.extend(seqs)
        has_window = after is not None and (through is None or after < through)
        if has_window:
            clauses.append('(c.intent_seq>? AND c.intent_seq<=? OR c.result_seq>? AND c.result_seq<=?)')
            args.extend((after, through, after, through))
        if not clauses:
            return []
        run_filter = ''
        if run_ids is not None:
            scoped = tuple(dict.fromkeys(rid for rid in run_ids if rid))
            if not scoped:
                return []
            run_filter = ' AND r.id IN (' + ','.join('?' for _ in scoped) + ')'
            args.extend(scoped)
        rows = self.db.execute(
            'SELECT c.*, s.run_id, m.seq AS message_seq FROM calls c '
            'JOIN steps s ON s.id=c.step_id JOIN runs r ON r.id=s.run_id '
            "JOIN messages m ON m.step_id=s.id AND m.role='assistant' "
            'WHERE r.session_id=? AND (' + ' OR '.join(clauses) + ')' + run_filter + ' '
            'ORDER BY m.seq, c.ordinal',
            args,
        ).fetchall()
        return [dict(r) for r in rows]

    def _sync_session_usage_cache(self, session):
        if self._read_only or not self.capabilities.usage_cache:
            return
        from nova.usage import sync_session_usage_cache
        sync_session_usage_cache(self.db, session, db_path=self.path)

    def ensure_session_usage_cache(self, session):
        """Materialize or catch up the per-profile session usage cache outside read_snapshot()."""
        if self._read_only or not self.capabilities.usage_cache:
            return
        if self.db.in_transaction:
            return
        state = self.db.execute(
            'SELECT dirty, max_step_rowid, max_run_rowid FROM session_usage_state WHERE session_id=?',
            (session,),
        ).fetchone()
        if state is not None and int(state['dirty']) == 0:
            has_finalized_tail = self.db.execute(
                'SELECT 1 FROM runs r JOIN steps st ON st.run_id=r.id '
                "WHERE r.session_id=? AND r.rowid>=? AND st.rowid>? AND st.state!='request_started' LIMIT 1",
                (session, int(state['max_run_rowid']), int(state['max_step_rowid'])),
            ).fetchone()
            if has_finalized_tail is None:
                return
        with self.transaction():
            self._sync_session_usage_cache(session)

    def usage_history_rows(self, *, include_request_json=False):
        """Return ordered run/step usage history rows across all sessions."""
        req_col = ', st.request_json' if include_request_json else ''
        rows = self.db.execute(
            f"""
            WITH step_times AS (
                SELECT json_extract(payload_json, '$.step_id') AS step_id,
                       MIN(created_at) AS date
                FROM events WHERE kind='request_started' GROUP BY step_id
            )
            SELECT recent.id, recent.session_id, recent.created_at, s.workspace,
                   st.id AS step_id, st.usage_json{req_col}, COALESCE(t.date, recent.created_at) AS step_date
            FROM (
                SELECT id, session_id, created_at, rowid AS run_order
                FROM runs ORDER BY created_at DESC, rowid DESC
            ) recent JOIN sessions s ON s.id=recent.session_id
            LEFT JOIN steps st ON st.run_id=recent.id
            LEFT JOIN step_times t ON t.step_id=st.id
            ORDER BY recent.created_at DESC, recent.run_order DESC, st.ordinal
            """
        ).fetchall()
        return [dict(r) for r in rows]

    def usage_rollup_rows(self):
        """Return persisted daily usage aggregates retained after session hard purges."""
        if not self.capabilities.usage_rollups:
            return []
        rows = self.db.execute(
            'SELECT * FROM usage_rollups ORDER BY day_utc DESC, workspace, profile_id'
        ).fetchall()
        return [dict(r) for r in rows]

    def execution_status(self, run):
        """Read-only frontend snapshot. Retries do not create extra turns.

        Elapsed wall time includes user/approval waits and freezes at run end.
        Existing timestamps/events also make this available after reconnect.
        """
        record = self.run(run)
        end = self.db.execute(
            "SELECT created_at FROM events WHERE run_id=? AND kind IN ('run_ended','recovered_for_review') ORDER BY seq DESC LIMIT 1",
            (run,)).fetchone()
        started = datetime.fromisoformat(record['created_at'])
        finished = datetime.fromisoformat(end[0]) if end else None
        elapsed = max(0.0, ((finished or datetime.now(timezone.utc)) - started).total_seconds())
        step = self.db.execute(
            'SELECT ordinal,state FROM steps WHERE run_id=? ORDER BY ordinal DESC LIMIT 1',
            (run,)).fetchone()
        phase = record['status']
        if phase == 'running':
            phase = 'model' if step and step['state'] == 'request_started' else 'preparing'
            if self.db.execute("""SELECT 1 FROM calls c JOIN steps s ON s.id=c.step_id
                    WHERE s.run_id=? AND c.state='dispatch_intent' LIMIT 1""", (run,)).fetchone():
                phase = 'tool'
        return {'run_id': run, 'status': record['status'], 'phase': phase,
                'turn': step['ordinal'] + 1 if step else 0,
                'elapsed_seconds': round(elapsed, 3), 'started_at': record['created_at'],
                'finished_at': end[0] if end else None}

    def start_step(self, run, request, *, input_ids=()):
        with self.transaction():
            record = self.run(run)
            if record['status'] != 'running':
                raise ValueError('Run is not running')
            from nova.store.archive import deduplicate_request
            step = uid()
            ordinal = self.db.execute('SELECT COUNT(*) FROM steps WHERE run_id=?', (run,)).fetchone()[0]
            stored_request = deduplicate_request(self, _without_attachment_data(request))
            self.db.execute('INSERT INTO steps VALUES (?,?,?,?,?,NULL)',
                            (step, run, ordinal, encode(stored_request), 'request_started'))
            for input_id in dict.fromkeys(input_ids):
                linked = self.db.execute(
                    'SELECT i.session_id FROM inputs i JOIN input_messages im ON im.input_id=i.id WHERE i.id=?',
                    (input_id,)).fetchone()
                if linked is None or linked['session_id'] != record['session_id']:
                    raise ValueError('Request input is not projected in this session')
                self.db.execute('INSERT INTO input_request_receipts VALUES (?,?,NULL)', (input_id, step))
            self._event(record['session_id'], run, 'request_started', {'step_id': step})
        from nova.store.archive import automatic
        automatic(self)
        return step

    def dsml_rejections(self, run):
        return self.db.execute("SELECT count(*) FROM events WHERE run_id=? AND kind='model_reply_rejected'",
                               (run,)).fetchone()[0]

    def reject_dsml_reply(self, step, reply, *, retry):
        """Audit rejected text/usage without publishing assistant/tool protocol."""
        with self.transaction():
            row = self.db.execute('SELECT * FROM steps WHERE id=?', (step,)).fetchone()
            if row is None or row['state'] != 'request_started' or reply.calls:
                raise ValueError('Only an uncommitted no-call reply may be rejected')
            record = self.run(row['run_id'])
            self.db.execute("UPDATE steps SET state='failed',usage_json=? WHERE id=?",
                            (encode(reply.usage), step))
            self._sync_session_usage_cache(record['session_id'])
            self._event(record['session_id'], record['id'], 'model_reply_rejected', {
                'step_id': step, 'reason': 'dsml_leak', 'text': reply.text, 'retry': retry})
            if retry:
                self._message(record['session_id'], record['id'], 'user',
                    '[Protocol correction] Your last response contained malformed DSML tool markup. '
                    'No tools were executed for that rejected response. Continue the task using '
                    'native structured tool calls, not DSML/XML in content. If no tool is needed, '
                    'provide a normal final answer. Do not repeat previously completed actions.')

    def commit_reply(self, step, reply, versions):
        from hashlib import sha256
        with self.transaction():
            row = self.db.execute('SELECT * FROM steps WHERE id=?', (step,)).fetchone()
            if row is None or row['state'] != 'request_started':
                raise ValueError('Step cannot receive a reply')
            record = self.run(row['run_id'])
            self.db.execute("UPDATE steps SET state='completed',usage_json=? WHERE id=?",
                            (encode(reply.usage), step))
            self._sync_session_usage_cache(record['session_id'])
            self.db.execute('UPDATE input_request_receipts SET observed_step_id=? WHERE projected_step_id=?',
                            (step, step))
            from dataclasses import asdict
            content = asdict(reply)
            self._message(record['session_id'], record['id'], 'assistant', content, step)
            for i, call in enumerate(reply.calls):
                args = encode(call.args)
                call_id = uid()
                self.db.execute('INSERT INTO calls (id,step_id,ordinal,provider_call_id,tool_name,tool_version,args_json,args_hash,state,effect,intent_seq,result_seq,result_json) VALUES (?,?,?,?,?,?,?,?,?,?,NULL,NULL,NULL)',
                                (call_id, step, i, call.id, call.name, versions.get(call.name, 'unknown'),
                                 args, sha256(args.encode()).hexdigest(), 'planned', 'none'))
                if self._has_history_fts:
                    rowid = self.db.execute('SELECT rowid FROM calls WHERE id=?', (call_id,)).fetchone()[0]
                    self._index_call_fts(call_id, record['session_id'], record['id'], call.name, 'planned', args, None, rowid)

    def calls(self, run):
        return [dict(r) for r in self.db.execute(
            'SELECT calls.* FROM calls JOIN steps ON calls.step_id=steps.id WHERE steps.run_id=? ORDER BY steps.ordinal,calls.ordinal', (run,))]

    def model_retry_event(self, run, kind, payload):
        if kind not in ('scheduled', 'started', 'succeeded', 'failed', 'exhausted', 'cancelled', 'fallback'):
            raise ValueError('Invalid model retry event')
        with self.transaction():
            record = self.run(run)
            self._event(record['session_id'], run, 'model_retry_' + kind, payload)

    def approval_history(self, run, kind):
        """Ordered host approval facts; authorization interpretation stays outside Store."""
        if kind not in ('approval_decided', 'approval_assessed'):
            raise ValueError('Invalid approval history kind')
        return [{'seq': row['seq'], 'payload': json.loads(row['payload_json'])}
                for row in self.db.execute(
                    'SELECT seq,payload_json FROM events WHERE run_id=? AND kind=? ORDER BY seq',
                    (run, kind))]

    def denied_approval_requests(self, run):
        """Original requests associated with explicit human denials in this run."""
        return [json.loads(row[0]) for row in self.db.execute(
            "SELECT requested.payload_json FROM events requested JOIN events decided "
            "ON requested.run_id=decided.run_id "
            "AND json_extract(requested.payload_json, '$.id')=json_extract(decided.payload_json, '$.id') "
            "WHERE requested.run_id=? AND requested.kind='approval_requested' "
            "AND decided.kind='approval_decided' AND json_extract(decided.payload_json, '$.allow')=0",
            (run,))]

    def smart_approval_event(self, run, payload):
        with self.transaction():
            record = self.run(run)
            self._event(record['session_id'], run, 'approval_assessed', payload)

    def approval_event(self, run, kind, payload):
        if kind not in ('approval_requested', 'approval_decided', 'approval_closed'):
            raise ValueError('Invalid approval event')
        with self.transaction():
            record = self.run(run)
            if kind != 'approval_decided':
                self.db.execute('UPDATE runs SET status=? WHERE id=?',
                                ('waiting_approval' if kind == 'approval_requested' else 'running', run))
            self._event(record['session_id'], run, kind, payload)

    def dispatch(self, call_id, *, may_have_effect=True):
        with self.transaction():
            call = self.db.execute('SELECT calls.*,steps.run_id FROM calls JOIN steps ON calls.step_id=steps.id WHERE calls.id=?', (call_id,)).fetchone()
            if call is None or call['state'] != 'planned':
                raise ValueError('Call is not dispatchable')
            record = self.run(call['run_id'])
            if record['status'] != 'running':
                raise ValueError('Run is not running')
            if self.db.execute(
                'SELECT 1 FROM calls c JOIN steps s ON s.id=c.step_id '
                f'WHERE s.run_id=? AND {self._UNRESOLVED_UNKNOWN_CALL_SQL}',
                (record['id'],),
            ).fetchone():
                raise ValueError('Current run has an uncertain result; start a new run to inspect it')
            seq = self._event(record['session_id'], record['id'], 'dispatch_intent', {'call_id': call_id, 'may_have_effect': may_have_effect})
            self.db.execute("UPDATE calls SET state='dispatch_intent',effect=?,intent_seq=? WHERE id=?",
                            ('unknown' if may_have_effect else 'none', seq, call_id))

    def _result(self, call_id, state, effect, result, *, receipt=None):
        if receipt is not None:
            from nova.project.git import validate_receipt
            validate_receipt(receipt)
        call = self.db.execute('SELECT calls.*,steps.run_id FROM calls JOIN steps ON calls.step_id=steps.id WHERE calls.id=?', (call_id,)).fetchone()
        if call is None or call['state'] not in ('planned', 'dispatch_intent'):
            raise ValueError('Call already settled or missing')
        if (call['state'] == 'planned') != (state == 'not_started'):
            raise ValueError('Invalid call transition')
        if state not in ('not_started', 'succeeded', 'failed', 'cancelled', 'unknown'):
            raise ValueError('Not a terminal call state')
        run = self.run(call['run_id'])
        seq = self._event(run['session_id'], run['id'], 'call_result', {'call_id': call_id, 'state': state})
        encoded_result = encode(result)
        self.db.execute('UPDATE calls SET state=?,effect=?,result_seq=?,result_json=?,receipt_json=? WHERE id=?',
                        (state, effect, seq, encoded_result,
                         encode(receipt) if receipt is not None else None, call_id))
        if self._has_history_fts:
            rowid = self.db.execute('SELECT rowid FROM calls WHERE id=?', (call_id,)).fetchone()[0]
            self._index_call_fts(call_id, run['session_id'], run['id'], call['tool_name'],
                                 state, call['args_json'], encoded_result, rowid)
        self._message(run['session_id'], run['id'], 'tool',
                      dict(call_id=call['provider_call_id'], state=state, effect=effect, result=result),
                      call['step_id'], index=False)

    def result(self, call_id, state, effect, result, *, receipt=None):
        with self.transaction():
            self._result(call_id, state, effect, result, receipt=receipt)

    def skip_planned(self, run, reason):
        with self.transaction():
            for call in self.calls(run):
                if call['state'] == 'planned':
                    self._result(call['id'], 'not_started', 'none', {'reason': reason})

    def settle_step(self, step, state):
        if state not in ('interrupted', 'failed'):
            raise ValueError('Invalid step state')
        with self.transaction():
            self.db.execute("UPDATE steps SET state=? WHERE id=? AND state='request_started'", (state, step))
            row = self.db.execute(
                'SELECT r.session_id FROM steps st JOIN runs r ON r.id=st.run_id WHERE st.id=?',
                (step,),
            ).fetchone()
            if row is not None:
                self._sync_session_usage_cache(row['session_id'])

    def latest_run_id(self, session):
        row = self.db.execute('SELECT id FROM runs WHERE session_id=? ORDER BY rowid DESC LIMIT 1',
                              (session,)).fetchone()
        return row['id'] if row else None

    def task_outcome(self, run):
        row = self.db.execute(
            "SELECT payload_json FROM events WHERE run_id=? AND kind='run_ended' ORDER BY seq DESC LIMIT 1",
            (run,)).fetchone()
        return json.loads(row[0]).get('outcome') if row else None

    def finish(self, run, status, reason=None, *, context_interrupted=False,
               context_diagnostic=None):
        """Return the committed status, or stop/steer without ending the run.

        Completion eligibility and its write share the same transaction. Control
        inputs accepted before it take precedence; unrelated tasks do not.
        """
        if status not in ('completed', 'cancelled', 'failed', 'interrupted', 'needs_review'):
            raise ValueError('Not a terminal run state')
        with self.transaction():
            record = self.run(run)
            if record['status'] not in ('running', 'waiting_user', 'waiting_approval', 'stopping'):
                raise ValueError('Run is already terminal')
            if any(c['state'] in ('planned', 'dispatch_intent') for c in self.calls(run)):
                raise ValueError('Unsettled calls')
            if status == 'completed':
                pending = self.pending(run)
                if record['status'] == 'stopping' or any(i['kind'] == 'stop' for i in pending):
                    return 'stop'
                if any(i['kind'] == 'steer' for i in pending):
                    return 'steer'
                if any(i['kind'] == 'message' for i in pending) or self.pending_mailbox(run):
                    return 'message'
            self.db.execute('UPDATE runs SET status=?,end_reason=? WHERE id=?', (status, reason, run))
            if self._has_history_fts:
                rowid = self.db.execute('SELECT rowid FROM runs WHERE id=?', (run,)).fetchone()[0]
                self._index_run_fts(run, record['session_id'], status, reason, rowid)
            if context_interrupted:
                checkpoint = self.context_checkpoint(record['session_id'])
                messages = self.db.execute(
                    'SELECT COUNT(*), MAX(seq) FROM messages WHERE run_id=?', (run,)).fetchone()
                payload = {
                    'run_id': run, 'reason': reason, 'message_count': messages[0],
                    'last_message_seq': messages[1], 'call_count': len(self.calls(run)),
                    'checkpoint_version': checkpoint['version'],
                    'checkpoint_through_seq': checkpoint['through_seq'],
                    'note': checkpoint['note'], 'partial': True,
                    'completed_calls': [c['id'] for c in self.calls(run) if c['state'] == 'succeeded'],
                    'remaining': 'Final task delivery is unfinished',
                    'next_step': 'Inspect /details and /context; use /compact retry after fixing the note failure, then /continue. Verify uncertain effects before repeating tools.'}
                if isinstance(context_diagnostic, dict):
                    allowed = ('input_estimate', 'fixed_estimate', 'limit', 'target',
                               'after_estimate', 'target_overshoot', 'meter', 'meter_exact')
                    safe = {key: context_diagnostic[key] for key in allowed
                            if key in context_diagnostic and
                            isinstance(context_diagnostic[key], (int, float, str, bool))}
                    if safe:
                        payload['diagnostic'] = safe
                self._event(record['session_id'], run, 'context_interrupted', payload)
            outcome = {'status': 'unspecified' if status == 'completed' else 'blocked',
                       'source': 'runtime', 'verified': False,
                       'summary': 'Run ended; task success has not been independently verified',
                       'artifacts': [], 'evidence': [], 'remaining': []}
            # A report is valid only if its request saw the latest applied user input.
            # Result/dispatch time is too late: an older in-flight reply may settle
            # after a steer or answer. Keep the original result for audit.
            latest_input = self.db.execute(
                "SELECT MAX(applied_seq) FROM inputs WHERE run_id=? "
                "AND kind IN ('message','steer','answer') AND state='applied'", (run,)).fetchone()[0]
            current_steps = None if latest_input is None else {
                json.loads(row[0])['step_id'] for row in self.db.execute(
                    "SELECT payload_json FROM events WHERE run_id=? "
                    "AND kind='request_started' AND seq>?", (run, latest_input))}
            # Successful reports are durable tool results, not inferred from prose.
            for call in self.calls(run):
                if (call['tool_name'] == 'report_task' and call['state'] == 'succeeded'
                        and (current_steps is None or call['step_id'] in current_steps)):
                    result = json.loads(call['result_json'])
                    outcome.update(result, source='model_declaration', verified=False)
            if status != 'completed':
                outcome.update(status='blocked', source='runtime',
                               remaining=['Task interrupted before final delivery'])
            self._event(record['session_id'], run, 'run_ended',
                        {'status': status, 'reason': reason, 'outcome': outcome})
            if status != 'completed' and not self.db.execute(
                    "SELECT 1 FROM inputs WHERE run_id=? AND kind='stop'", (run,)).fetchone():
                self._event(record['session_id'], None, 'queue_held', {})
            # Reject any undelivered mailbox inputs belonging to delegations of this now-terminal run,
            # so orphaned kind='message' rows never wedge an idle parent session.
            orphan_rows = self.db.execute(
                "SELECT m.input_id FROM mailbox_envelopes m "
                "JOIN inputs i ON i.id=m.input_id "
                "JOIN delegations d ON d.id=m.delegation_id "
                "WHERE m.target_session_id=? AND i.state='queued' "
                "AND (d.origin_run_id=? OR d.closed_seq IS NOT NULL)",
                (record['session_id'], run),
            ).fetchall()
            for orow in orphan_rows:
                self.db.execute(
                    "UPDATE mailbox_envelopes SET rejected_reason=COALESCE(rejected_reason, 'delegation_closed') "
                    'WHERE input_id=?',
                    (orow['input_id'],),
                )
                self.db.execute(
                    "UPDATE inputs SET state='rejected' WHERE id=? AND state='queued'",
                    (orow['input_id'],),
                )
        return status

    def interrupt_steps(self, run):
        with self.transaction():
            self.db.execute("UPDATE steps SET state='interrupted' WHERE run_id=? AND state='request_started'", (run,))
            row = self.db.execute('SELECT session_id FROM runs WHERE id=?', (run,)).fetchone()
            if row is not None:
                self._sync_session_usage_cache(row['session_id'])

    def inflight_effect(self, call):
        if call['tool_name'] == 'ask_user':
            return 'none'
        event = self.db.execute("SELECT payload_json FROM events WHERE seq=? AND kind='dispatch_intent' AND run_id=(SELECT run_id FROM steps WHERE id=?)",
                                (call['intent_seq'], call['step_id'])).fetchone()
        # Legacy intents did not declare effects: preserve conservative recovery.
        return 'none' if event and json.loads(event[0]).get('may_have_effect') is False else 'unknown'

    def recover(self):
        """Call only while holding HomeLock. Never redispatch interrupted work."""
        recovered = []
        with self.transaction():
            active = self.db.execute("SELECT * FROM runs WHERE status IN ('running','waiting_user','waiting_approval','stopping')").fetchall()
            for run in active:
                # A crash after accepting stop must not leave a terminal run with a queued control.
                self.apply_inputs(run['id'], 'stop')
                # Settle unconsumed question answers identically to normal ask_user teardown.
                for answer_item in self.pending(run['id'], 'answer'):
                    seq = self._event(
                        run['session_id'],
                        run['id'],
                        'input_rejected',
                        {'input_id': answer_item['id'], 'reason': 'process_interrupted'},
                    )
                    self.db.execute(
                        "UPDATE inputs SET state='rejected',applied_seq=? WHERE id=?",
                        (seq, answer_item['id']),
                    )
                calls = self.calls(run['id'])
                uncertain = any(
                    c['effect'] == 'unknown' and not self._is_recoverable_timeout_call(c)
                    for c in calls
                )
                for call in calls:
                    if call['state'] == 'planned':
                        self._result(call['id'], 'not_started', 'none', {'reason': 'process_interrupted'})
                    elif call['state'] == 'dispatch_intent':
                        effect = self.inflight_effect(call)
                        uncertain |= effect == 'unknown'
                        self._result(call['id'], 'unknown' if effect == 'unknown' else 'cancelled',
                                     effect, {'reason': 'process_interrupted'})
                self.db.execute("UPDATE steps SET state='interrupted' WHERE run_id=? AND state='request_started'", (run['id'],))
                self.db.execute('UPDATE runs SET status=?,end_reason=? WHERE id=?',
                                ('needs_review' if uncertain else 'interrupted', 'process_interrupted', run['id']))
                if self._has_history_fts:
                    rowid = self.db.execute('SELECT rowid FROM runs WHERE id=?', (run['id'],)).fetchone()[0]
                    self._index_run_fts(run['id'], run['session_id'],
                                        'needs_review' if uncertain else 'interrupted',
                                        'process_interrupted', rowid)
                self._event(run['session_id'], run['id'], 'recovered_for_review', {'uncertain': uncertain})
                self._event(run['session_id'], None, 'queue_held', {})
                recovered.append(run['id'])
            # Clean up any open delegations whose parent run is now terminal (e.g. crashed while queued),
            # as well as any already-closed delegations that still hold unclaimed queued inputs.
            stale_delegations = self.db.execute(
                'SELECT d.id, d.child_session_id, d.origin_run_id, d.closed_seq FROM delegations d '
                'WHERE d.closed_seq IS NULL OR EXISTS ('
                '  SELECT 1 FROM delegation_inputs di JOIN inputs i ON i.id=di.input_id '
                "  WHERE di.delegation_id=d.id AND i.state='queued' AND i.run_id IS NULL)"
            ).fetchall()
            for link in stale_delegations:
                parent = self.run(link['origin_run_id'])
                if link['closed_seq'] is None and parent['status'] in ('running', 'waiting_user', 'waiting_approval', 'stopping'):
                    continue
                queued_inputs = self.db.execute(
                    "SELECT d.input_id FROM delegation_inputs d JOIN inputs i ON i.id=d.input_id "
                    "WHERE d.delegation_id=? AND i.state='queued' AND i.run_id IS NULL",
                    (link['id'],),
                ).fetchall()
                for qrow in queued_inputs:
                    self.cancel_input(link['child_session_id'], qrow['input_id'])
                if queued_inputs:
                    self._event(link['child_session_id'], None, 'queue_held', {})
                if link['closed_seq'] is None and not any(
                    a['status'] in ('running', 'waiting_user', 'waiting_approval', 'stopping')
                    for a in self.delegation_attempts(link['id'])
                ):
                    self.close_delegation(link['id'])
            # Reject any remaining undelivered mailbox inputs whose delegation is closed
            # or whose target session has no active run after crash recovery.
            stale_mail = self.db.execute(
                "SELECT m.input_id FROM mailbox_envelopes m "
                "JOIN inputs i ON i.id=m.input_id "
                "JOIN delegations d ON d.id=m.delegation_id "
                "WHERE i.state='queued' AND (d.closed_seq IS NOT NULL OR NOT EXISTS ("
                "  SELECT 1 FROM runs r WHERE r.session_id=m.target_session_id "
                "  AND r.status IN ('running','waiting_user','waiting_approval','stopping')))"
            ).fetchall()
            for mrow in stale_mail:
                self.db.execute(
                    "UPDATE mailbox_envelopes SET rejected_reason=COALESCE(rejected_reason, 'delegation_closed') "
                    'WHERE input_id=?',
                    (mrow['input_id'],),
                )
                self.db.execute(
                    "UPDATE inputs SET state='rejected' WHERE id=? AND state='queued'",
                    (mrow['input_id'],),
                )
            # Converge any workspace file restore plan interrupted mid-apply so stale objects
            # are never pinned forever and workspace file observations are invalidated.
            if self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='file_restore_plans'"
            ).fetchone() is not None:
                applying_plans = self.db.execute(
                    "SELECT id, session_id, target_id FROM file_restore_plans WHERE state='applying' ORDER BY rowid"
                ).fetchall()
                for plan_row in applying_plans:
                    sid = plan_row['session_id']
                    target_cp = self.db.execute(
                        'SELECT workspace FROM file_checkpoints WHERE id=?',
                        (plan_row['target_id'],),
                    ).fetchone()
                    undo_cp = self.db.execute(
                        "SELECT id FROM file_checkpoints WHERE session_id=? AND phase='pre_restore' "
                        'ORDER BY rowid DESC LIMIT 1',
                        (sid,),
                    ).fetchone()
                    details = {
                        'status': 'partial',
                        'error': 'process_interrupted',
                        'completed': [],
                        'undo': undo_cp['id'] if undo_cp is not None else None,
                        'target': plan_row['target_id'],
                    }
                    self.db.execute(
                        "UPDATE file_restore_plans SET state='partial' WHERE id=?",
                        (plan_row['id'],),
                    )
                    self._event(sid, None, 'files_restored', details)
                    self.invalidate_file_observations(sid, details)
                    ws = target_cp['workspace'] if target_cp is not None else self.session_info(sid).get('workspace')
                    if ws:
                        try:
                            self.record_workspace_file_invalidation(sid, ws, details)
                        except OSError:
                            pass
        return recovered

    def runs(self, session):
        return [dict(r) for r in self.db.execute('SELECT * FROM runs WHERE session_id=? ORDER BY created_at, rowid', (session,))]

    def waiting(self, run, question):
        with self.transaction():
            record = self.run(run)
            self.db.execute('UPDATE runs SET status=? WHERE id=?',
                            ('waiting_user' if question else 'running', run))
            self._event(record['session_id'], run, 'question_opened' if question else 'question_closed', question or {})
