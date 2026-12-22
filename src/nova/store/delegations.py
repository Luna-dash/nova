"""Durable delegation links, not a scheduler or an authorization boundary.

Only a host service may supply already-resolved profile/policy/budget snapshots.
No tools expose this storage API directly; existing global execution gates remain.
"""
import json

from nova.store.records import encode, uid


class DelegationMixin:
    def is_child_delegation_session(self, session):
        """Return True when session is a child delegation session rather than a top-level user session."""
        if not session or not self.capabilities.delegations:
            return False
        row = self.db.execute(
            'SELECT 1 FROM delegations WHERE child_session_id=? LIMIT 1',
            (session,),
        ).fetchone()
        return row is not None

    def delegation_snapshot(self, ident, kind):
        row = self.db.execute('SELECT content FROM delegation_snapshots WHERE delegation_id=? AND kind=?',
                              (ident, kind)).fetchone()
        return row['content'] if row else None

    def freeze_delegation_snapshot(self, ident, kind, content):
        self.db.execute('INSERT OR IGNORE INTO delegation_snapshots VALUES (?,?,?)', (ident, kind, content))

    def fail_delegation_start(self, ident, error, *, deliver_result=True):
        """A failed handoff must never leave an admissible orphan input."""
        with self.transaction():
            link = self.delegation(ident)
            row = self.db.execute('SELECT input_id FROM delegation_inputs WHERE delegation_id=?', (ident,)).fetchone()
            item = self.input(link['child_session_id'], row['input_id'])
            if item['state'] == 'queued' and item['run_id'] is None:
                self.cancel_input(link['child_session_id'], row['input_id'])
            self.freeze_delegation_snapshot(ident, 'start_failure', error)
            # No child Run exists to send a peer result. This host-only receipt is
            # atomic with rejection/closure and is never a model-authority message.
            if deliver_result:
                from nova.delegation.report import report_page
                from nova.store.records import uid
                key = 'host-start-failure'
                old = self.db.execute(
                    'SELECT 1 FROM mailbox_envelopes WHERE delegation_id=? AND dedup_key=?',
                    (ident, key)).fetchone()
                if not old:
                    target = self.run(link['origin_run_id'])['session_id']
                    receipt = uid()
                    self.accept(target, None, 'message',
                                {'text': encode(report_page(self, ident, limit=2000))}, receipt)
                    self.db.execute('INSERT INTO mailbox_envelopes VALUES (?,?,?,?,?,?,?,?,NULL)',
                                    (receipt, ident, link['origin_run_id'], target, 'result', key, None, None))
            self.close_delegation(ident)

    def fail_delegation_resume(self, ident, input_id, error, *, deliver_result=True):
        """Record a durable resume admission failure without hiding it behind Attempt 1."""
        with self.transaction():
            link = self.delegation(ident)
            item = self.input(link['child_session_id'], input_id)
            if item['state'] == 'queued' and item['run_id'] is None:
                self.cancel_input(link['child_session_id'], input_id)
            self.db.execute(
                "INSERT OR REPLACE INTO delegation_snapshots VALUES (?,'resume_failure',?)",
                (ident, error),
            )
            self._event(link['child_session_id'], None, 'delegation_resume_failed',
                        {'delegation_id': ident, 'input_id': input_id, 'error': error})
            if deliver_result:
                from nova.delegation.report import report_page
                from nova.store.records import uid
                key = 'host-resume-failure:' + input_id
                old = self.db.execute(
                    'SELECT 1 FROM mailbox_envelopes WHERE delegation_id=? AND dedup_key=?',
                    (ident, key)).fetchone()
                if not old:
                    target = self.run(link['origin_run_id'])['session_id']
                    receipt = uid()
                    self.accept(target, None, 'message',
                                {'text': encode(report_page(self, ident, limit=2000))}, receipt)
                    self.db.execute('INSERT INTO mailbox_envelopes VALUES (?,?,?,?,?,?,?,?,NULL)',
                                    (receipt, ident, link['origin_run_id'], target, 'result', key, None, None))

    def set_delegation_selection(self, session, value):
        """Persist the host-validated selection together with its audit event."""
        with self.transaction():
            self.db.execute('INSERT INTO session_delegation_settings VALUES (?,?) '
                            'ON CONFLICT(session_id) DO UPDATE SET spec_json=excluded.spec_json',
                            (session, encode(value)))
            spec = value['model']
            self._event(session, None, 'subagent_model_selected',
                        {'profile_id': spec['profile_id'] if spec else None,
                         'mode': value['mode'], 'enabled': value['mode'] != 'off'})

    def bind_delegation_directories(self, ident, value, *, call_id):
        """Atomically update the child binding and audit both ends of the link."""
        record = self.delegation(ident)
        with self.transaction():
            child = record['child_session_id']
            self.db.execute('UPDATE sessions SET workspace=? WHERE id=?', (value['workspace'], child))
            self.db.execute('DELETE FROM session_access WHERE session_id=?', (child,))
            self.grant_paths(child, {g['path']: g['mode'] for g in value['access_paths']})
            payload = {'delegation_id': ident, 'call_id': call_id, 'directory_context': value}
            self._event(child, None, 'delegation_directories_changed', payload)
            parent = self.run(record['origin_run_id'])['session_id']
            self._event(parent, record['origin_run_id'], 'delegation_directories_changed', payload)

    def delegation_budget_exhausted(self, run, affected, timeout):
        """Audit a host-owned deadline; only interrupted workers get a reason."""
        parent = self.run(run)
        with self.transaction():
            self._event(parent['session_id'], run, 'delegation_budget_exhausted',
                        {'timeout': timeout, 'affected': list(affected)})
            for ident in affected:
                link = self.delegation(ident)
                if link is None or link['origin_run_id'] != run:
                    raise ValueError('Delegation does not belong to this run')
                self._event(link['child_session_id'], None, 'delegation_budget_exhausted',
                            {'delegation_id': ident, 'origin_run_id': run, 'timeout': timeout})

    def create_delegation(self, *, origin_run_id, origin_call_id, task,
                          profile_snapshot, effective_policy, budget_scope_id):
        """Atomically reserve one child session/task per originating tool call."""
        if not isinstance(task, str) or not task.strip():
            raise ValueError('A nonempty delegation task is required')
        if not isinstance(profile_snapshot, dict) or not isinstance(effective_policy, dict):
            raise ValueError('Resolved profile and policy snapshots must be objects')
        if not isinstance(budget_scope_id, str) or not budget_scope_id.strip():
            raise ValueError('A host budget scope is required')
        request = encode(dict(origin_run_id=origin_run_id, origin_call_id=origin_call_id,
                              task=task, profile_snapshot=profile_snapshot,
                              effective_policy=effective_policy, budget_scope_id=budget_scope_id))
        with self.transaction():
            old = self.db.execute('SELECT id,request_json FROM delegations WHERE origin_call_id=?',
                                  (origin_call_id,)).fetchone()
            if old:
                if old['request_json'] != request:
                    raise ValueError('Delegation call reused with different content')
                return old['id']
            parent = self.run(origin_run_id)
            call = self.db.execute('SELECT st.run_id FROM calls c JOIN steps st ON st.id=c.step_id '
                                   'WHERE c.id=?', (origin_call_id,)).fetchone()
            if call is None or call['run_id'] != origin_run_id:
                raise ValueError('Delegation call belongs to another run')
            if parent['status'] not in ('running', 'waiting_user', 'waiting_approval'):
                raise ValueError('Delegation requires a live parent run')
            ancestry = self.db.execute('SELECT root_run_id,closed_seq FROM delegations '
                                       'WHERE child_session_id=?', (parent['session_id'],)).fetchone()
            if ancestry and ancestry['closed_seq'] is not None:
                raise ValueError('Parent delegation is closed')
            root = ancestry['root_run_id'] if ancestry else origin_run_id
            ident = uid()
            child = self.create_session(self.workspace(parent['session_id']))
            seq = self._event(parent['session_id'], origin_run_id, 'delegation_created',
                              {'delegation_id': ident, 'child_session_id': child, 'root_run_id': root,
                               'origin_call_id': origin_call_id})
            if self.capabilities.delegation_origin_session:
                self.db.execute(
                    'INSERT INTO delegations '
                    '(id, root_run_id, origin_run_id, origin_call_id, child_session_id, '
                    'profile_snapshot_json, effective_policy_json, budget_scope_id, request_json, '
                    'created_seq, closed_seq, origin_session_id) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?,NULL,?)',
                    (ident, root, origin_run_id, origin_call_id, child,
                     encode(profile_snapshot), encode(effective_policy), budget_scope_id, request,
                     seq, parent['session_id']),
                )
            else:
                self.db.execute('INSERT INTO delegations VALUES (?,?,?,?,?,?,?,?,?,?,NULL)',
                                (ident, root, origin_run_id, origin_call_id, child,
                                 encode(profile_snapshot), encode(effective_policy), budget_scope_id, request, seq))
            if self._has_history_fts:
                rowid = self.db.execute('SELECT rowid FROM delegations WHERE id=?', (ident,)).fetchone()[0]
                self._index_delegation_fts(ident, parent['session_id'], origin_run_id, 'open', request, rowid)
            receipt = self.enqueue(child, task)
            self.db.execute('INSERT INTO delegation_inputs VALUES (?,?,?)',
                            (receipt.input_id, ident, origin_run_id))
            self._event(child, None, 'delegation_bound',
                        {'delegation_id': ident, 'root_run_id': root, 'origin_run_id': origin_run_id})
        return ident

    def has_session_delegations(self, session) -> bool:
        if not self.capabilities.delegations:
            return False
        if self.capabilities.delegation_origin_session:
            row = self.db.execute(
                'SELECT 1 FROM delegations WHERE origin_session_id=? LIMIT 1', (session,)
            ).fetchone()
            return row is not None
        row = self.db.execute(
            'SELECT 1 FROM delegations d JOIN runs r ON r.id=d.origin_run_id '
            'WHERE r.session_id=? LIMIT 1', (session,)
        ).fetchone()
        return row is not None

    def session_delegation(self, session):
        """Host-recorded parent identity for a delegated child session, if any."""
        if not self.capabilities.delegations:
            return None
        row = self.db.execute(
            'SELECT id, origin_run_id, root_run_id FROM delegations WHERE child_session_id=?',
            (session,)).fetchone()
        return dict(row) if row else None

    def delegation(self, ident):
        row = self.db.execute('SELECT * FROM delegations WHERE id=?', (ident,)).fetchone()
        if row is None:
            raise ValueError('Unknown delegation')
        record = dict(row)
        for name in ('profile_snapshot', 'effective_policy'):
            record[name] = json.loads(record.pop(name + '_json'))
        record.pop('request_json')
        return record

    def delegation_attempts(self, ident):
        """Attempt identity is immutable; execution status comes only from runs."""
        self.delegation(ident)
        return [dict(row) for row in self.db.execute(
            'SELECT a.*,r.status,r.end_reason FROM delegation_attempts a '
            'JOIN runs r ON r.id=a.child_run_id WHERE a.delegation_id=? ORDER BY a.attempt_no', (ident,))]

    def close_delegation(self, ident):
        """Host lifecycle boundary: close only after every child attempt settled."""
        with self.transaction():
            link = self.delegation(ident)
            if link['closed_seq'] is not None:
                return
            if any(item['status'] in ('running', 'waiting_user', 'waiting_approval', 'stopping')
                   for item in self.delegation_attempts(ident)):
                raise ValueError('Cannot close a live delegation')
            # created_seq and closed_seq share the origin session's sequence.
            # Child event counters are independent and cannot be compared to it.
            origin = self.run(link['origin_run_id'])
            seq = self._event(origin['session_id'], None, 'delegation_closed',
                              {'delegation_id': ident})
            self._event(link['child_session_id'], None, 'delegation_closed',
                        {'delegation_id': ident})
            self.db.execute('UPDATE delegations SET closed_seq=? WHERE id=?', (seq, ident))
            self._reject_delegation_mailbox(
                ident,
                keep_start_failure_for_live_origin=origin['status'] in ('running', 'waiting_user', 'waiting_approval'),
            )
            if self._has_history_fts:
                self.db.execute("UPDATE history_fts_meta SET state='closed' WHERE category=3 AND record_id=?", (ident,))

    def _delegation_claim_binding(self, session, input_id):
        """Called under claim's write transaction before creating any run."""
        child = self.db.execute('SELECT * FROM delegations WHERE child_session_id=?',
                                (session,)).fetchone()
        binding = self.db.execute('SELECT * FROM delegation_inputs WHERE input_id=?',
                                  (input_id,)).fetchone()
        if child is None and binding is None:
            return None
        if (child is None or binding is None or child['closed_seq'] is not None
                or binding['delegation_id'] != child['id']
                or binding['parent_run_id'] != child['origin_run_id']):
            raise ValueError('Task is not bound to an open delegation and its parent')
        parent = self.run(binding['parent_run_id'])
        if parent['status'] in ('interrupted', 'needs_review', 'failed', 'cancelled'):
            raise ValueError('Delegation parent run is no longer active')
        ancestry = self.db.execute('SELECT root_run_id FROM delegations WHERE child_session_id=?',
                                   (parent['session_id'],)).fetchone()
        root = ancestry['root_run_id'] if ancestry else parent['id']
        if root != child['root_run_id']:
            raise ValueError('Delegation root does not match parent ancestry')
        settled_attempt = self.db.execute(
            "SELECT 1 FROM work_attempts WHERE delegation_id=? AND state!='active' LIMIT 1",
            (child['id'],),
        ).fetchone()
        if settled_attempt is not None:
            raise ValueError('Delegation work attempt is already settled')
        return dict(binding)

    def _record_delegation_attempt(self, delegation_id, run, input_id):
        ordinal = self.db.execute('SELECT COALESCE(MAX(attempt_no),0)+1 FROM delegation_attempts '
                                  'WHERE delegation_id=?', (delegation_id,)).fetchone()[0]
        self.db.execute('INSERT INTO delegation_attempts VALUES (?,?,?,?)',
                        (delegation_id, run, input_id, ordinal))
        self.db.execute(
            "DELETE FROM delegation_snapshots WHERE delegation_id=? AND kind IN ('evidence','evidence_summary','resume_failure')",
            (delegation_id,),
        )

    def enqueue_delegation_resume(self, ident, origin_run_id, text, *, dedup_key):
        """Atomically enqueue a follow-up turn on an open, settled same-run worker."""
        if not isinstance(text, str) or not text.strip() or len(text) > 16000:
            raise ValueError('Resume message must contain 1..16000 characters')
        if not isinstance(dedup_key, str) or not dedup_key or len(dedup_key) > 200:
            raise ValueError('Invalid resume deduplication key')
        with self.transaction():
            link = self.delegation(ident)
            if link['origin_run_id'] != origin_run_id:
                raise ValueError('Delegation belongs to another parent run')
            if link['closed_seq'] is not None:
                raise ValueError('Delegation is closed')
            # Idempotent retry for the exact same parent tool call.
            prior = self.db.execute(
                "SELECT payload_json FROM events WHERE session_id=? AND kind='delegation_resumed' "
                "AND json_extract(payload_json, '$.dedup_key')=? LIMIT 1",
                (link['child_session_id'], dedup_key),
            ).fetchone()
            if prior is not None:
                payload = json.loads(prior['payload_json'])
                if payload.get('text') != text:
                    raise ValueError('Resume key reused with different content')
                return payload['input_id']
            attempts = self.delegation_attempts(ident)
            if not attempts:
                raise ValueError('Worker never started; create a new subtask instead')
            if any(a['status'] in ('running', 'waiting_user', 'waiting_approval', 'stopping')
                   for a in attempts):
                raise ValueError('Worker is still active')
            queued = self.db.execute(
                "SELECT 1 FROM delegation_inputs d JOIN inputs i ON i.id=d.input_id "
                "WHERE d.delegation_id=? AND i.state='queued' AND i.run_id IS NULL LIMIT 1",
                (ident,),
            ).fetchone()
            if queued is not None:
                raise ValueError('Worker already has a queued resume input')
            latest = attempts[-1]
            if latest['status'] == 'needs_review':
                resolved = self.db.execute(
                    "SELECT 1 FROM events WHERE run_id=? AND kind='review_resolved' LIMIT 1",
                    (latest['child_run_id'],),
                ).fetchone()
                if resolved is None:
                    raise ValueError('Worker requires review resolution before resuming')
            bound_work = self.db.execute(
                'SELECT state FROM work_attempts WHERE delegation_id=? LIMIT 1', (ident,)
            ).fetchone()
            if bound_work is not None and bound_work['state'] != 'active':
                raise ValueError('Project work attempt is no longer active')
            receipt = self.enqueue(link['child_session_id'], text)
            self.db.execute('INSERT INTO delegation_inputs VALUES (?,?,?)',
                            (receipt.input_id, ident, origin_run_id))
            self.db.execute(
                "DELETE FROM delegation_snapshots WHERE delegation_id=? AND kind IN ('evidence','evidence_summary','resume_failure')",
                (ident,),
            )
            self._event(link['child_session_id'], None, 'delegation_resumed', {
                'delegation_id': ident, 'input_id': receipt.input_id,
                'dedup_key': dedup_key, 'text': text,
            })
            return receipt.input_id
