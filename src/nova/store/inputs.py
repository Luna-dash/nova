"""Input queue for Store: accept, claim, cancel and apply."""
import json

from nova.store.records import ClaimResult, Receipt, encode, now, uid


class InputMixin:
    """Mixin for Store; relies on self.db, self.transaction() and self._event()."""

    def run_task_input(self, run):
        row = self.db.execute("SELECT payload_json FROM inputs WHERE run_id=? AND kind='task' "
                              "AND state='applied' ORDER BY accepted_seq LIMIT 1", (run,)).fetchone()
        return json.loads(row[0]) if row else None

    def applied_run_inputs(self, session, run):
        """Applied inputs in durable order, scoped to one session and run."""
        return [dict(row) for row in self.db.execute(
            "SELECT id,kind,payload_json FROM inputs WHERE session_id=? AND run_id=? "
            "AND state='applied' AND kind IN ('task','message','steer','answer') ORDER BY accepted_seq", (session, run))]

    def enqueue(self, session, text, input_id=None, *, attachments=(), release=True):
        payload = {'text': text}
        if attachments:
            payload['attachments'] = list(attachments)
        return self.accept(session, None, 'task', payload, input_id, release=release)

    def accept(self, session, run, kind, payload, input_id=None, *, release=False):
        ident = input_id or uid()
        with self.transaction():
            old = self.db.execute('SELECT * FROM inputs WHERE id=?', (ident,)).fetchone()
            if old:
                if (old['session_id'], old['kind'], old['payload_json']) != (session, kind, encode(payload)):
                    raise ValueError('Input id reused with different content')
                return Receipt(ident, old['accepted_seq'], kind)
            if run is not None and self.run(run)['session_id'] != session:
                raise ValueError('Input belongs to another session')
            seq = self._event(session, run, 'input_accepted', {'input_id': ident, 'kind': kind})
            self.db.execute('INSERT INTO inputs VALUES (?,?,?,?,?,?,?,?)',
                            (ident, session, run, kind, encode(payload), 'queued', seq, None))
            if kind == 'stop':
                self._event(session, None, 'queue_held', {})
            if release:
                self._event(session, None, 'task_released', {'input_id': ident})
        return Receipt(ident, seq, kind)

    def hold_queue(self, session):
        """Persist a pause without deleting tasks. Only explicit releases cross it."""
        with self.transaction():
            self._event(session, None, 'queue_held', {})

    def release_task(self, session, input_id):
        with self.transaction():
            item = self.input(session, input_id)
            if item['kind'] != 'task' or item['state'] != 'queued':
                raise ValueError('Task is not queued')
            self._event(session, None, 'task_released', {'input_id': input_id})

    def continuation(self, session):
        # Only the most recent run is eligible: a newer completed task supersedes it.
        run = self.db.execute('SELECT * FROM runs WHERE session_id=? ORDER BY rowid DESC LIMIT 1',
                              (session,)).fetchone()
        if run is None or run['status'] not in ('failed', 'cancelled', 'interrupted', 'needs_review'):
            raise ValueError('No unfinished task to continue')
        return dict(run)

    def enqueue_continuation(self, session):
        run = self.continuation(session)
        return self.accept(session, None, 'task', {
            'text': 'Continue the unfinished task using its execution facts. '
                    'Verify unknown results before repeating actions.',
            'continues_run': run['id']}, release=True)

    def claim(self, session):
        """Compatibility helper; callers needing a reason use claim_next."""
        return self.claim_next(session).run_id

    def input(self, session, input_id):
        row = self.db.execute('SELECT * FROM inputs WHERE session_id=? AND id=?',
                              (session, input_id)).fetchone()
        if row is None:
            raise ValueError('Unknown input in this session')
        return dict(row)

    def input_receipts(self, session, input_id):
        """Durable request evidence, not proof of semantic understanding or action."""
        self.input(session, input_id)  # Scope even when no request has included it.
        return [dict(row) for row in self.db.execute(
            'SELECT r.*,s.run_id,s.ordinal FROM input_request_receipts r '
            'JOIN steps s ON s.id=r.projected_step_id WHERE r.input_id=? '
            'ORDER BY s.rowid', (input_id,))]

    def cancel_input(self, session, input_id):
        """Soft-cancel a queued task; never stop or undo an already claimed run."""
        with self.transaction():
            item = self.input(session, input_id)
            if item['kind'] != 'task' or item['run_id'] is not None:
                raise ValueError('Only unclaimed task inputs can be cancelled')
            if item['state'] == 'rejected':
                return
            if item['state'] != 'queued':
                raise ValueError('Input is not queued')
            seq = self._event(session, None, 'input_cancelled', {'input_id': input_id})
            self.db.execute("UPDATE inputs SET state='rejected',applied_seq=? WHERE id=?", (seq, input_id))

    def claim_next(self, session, input_id=None, *, managed_root=None,
                   file_scope='workspace', trusted_paths=()):
        with self.transaction():
            target = None
            if input_id is not None:
                target = self.input(session, input_id)
                if target['kind'] != 'task' or target['state'] != 'queued' or target['run_id'] is not None:
                    raise ValueError('Only queued, unclaimed task inputs can be resumed')
            active = self.db.execute(
                "SELECT * FROM runs WHERE status IN ('running','waiting_user','waiting_approval','stopping')"
            ).fetchall()
            if managed_root is not None:
                # Host-only opt-in, not a model argument or a global gate removal.
                root = self.run(managed_root)
                if root['parent_run_id'] is not None or root['status'] not in (
                        'running', 'waiting_user', 'waiting_approval', 'completed'):
                    raise ValueError('Managed root is not available')
                row = self.db.execute('SELECT id FROM delegations WHERE child_session_id=?',
                                      (session,)).fetchone()
                if row is None:
                    raise ValueError('Managed admission requires a bound worker')
                link = self.delegation(row['id'])
                policy = link['effective_policy']
                from types import SimpleNamespace
                from nova.delegation.access import valid_policy
                from nova.delegation.directories import current, validate
                tools = policy.get('tools')
                if (link['root_run_id'] != managed_root
                        or link['origin_run_id'] != managed_root or link['closed_seq'] is not None
                        or not valid_policy(policy, tools)):
                    raise ValueError('Managed admission requires a same-root scoped worker')
                value = current(self, link)
                if value is None:
                    raise ValueError('Managed admission requires a bound directory context')
                # The service also checks its protected paths before starting tools.
                from nova.project.delegation import ProjectWorkContext
                validate(SimpleNamespace(store=self, protected_paths=(),
                                         file_scope=file_scope, trusted_paths=tuple(trusted_paths or ()),
                                         work_context=ProjectWorkContext(self)), link, value)
                peers = {r[0] for r in self.db.execute(
                    'SELECT a.child_run_id FROM delegation_attempts a '
                    'JOIN delegations d ON d.id=a.delegation_id WHERE d.root_run_id=? '
                    'AND d.closed_seq IS NULL', (managed_root,))}
                peers.add(managed_root)
                active = [r for r in active if r['session_id'] == session
                          or r['status'] == 'stopping' or r['id'] not in peers]
            if active:
                return ClaimResult('busy', blocking_runs=tuple(row['id'] for row in active))
            item = target if input_id is not None else self._next_claimable_task_row(session)
            if item is None:
                return ClaimResult('empty')
            binding = self._delegation_claim_binding(session, item['id'])
            self.sync_workspace_file_invalidations(session)
            run = uid()
            self.db.execute('INSERT INTO runs VALUES (?,?,?, ?,NULL,?,?)',
                            (run, session, binding['parent_run_id'] if binding else None,
                             'running', '{}', now()))
            if binding:
                self._record_delegation_attempt(binding['delegation_id'], run, item['id'])
            seq = self._event(session, run, 'run_started', {'input_id': item['id']})
            self.db.execute("UPDATE inputs SET run_id=?,state='applied',applied_seq=? WHERE id=?", (run, seq, item['id']))
            payload = json.loads(item['payload_json'])
            content = {'text': payload['text'], 'attachments': [
                {'artifact_id': ident} for ident in payload['attachments']]} \
                if payload.get('attachments') else payload['text']
            if payload.get('continues_run'):
                previous = payload['continues_run']
                content = {'text': payload['text'], 'continues_run': previous}
                # Transfer ownership only on explicit continuation. Leave delivery and
                # receipts to the normal input loop, even if we crash again after claim.
                self.db.execute(
                    "UPDATE inputs SET run_id=? WHERE session_id=? AND run_id=? "
                    "AND state='queued' AND kind IN ('message','steer')",
                    (run, session, previous))
            message = self._message(session, run, 'user', content)
            self.db.execute('INSERT INTO input_messages VALUES (?,?)', (item['id'], message))
        return ClaimResult('claimed', run_id=run, input_id=item['id'])

    def _next_claimable_task_row(self, session, *, input_id=None):
        # A wake checks one input, but claim still takes the first eligible task.
        target = 'AND i.id=?' if input_id is not None else ''
        params = (session, input_id) if input_id is not None else (session,)
        return self.db.execute(f"""
            SELECT i.* FROM inputs i WHERE i.session_id=? AND i.kind='task' AND i.state='queued' {target}
            AND (NOT EXISTS (SELECT 1 FROM events e WHERE e.session_id=i.session_id AND e.kind='queue_held')
                 OR EXISTS (SELECT 1 FROM events e WHERE e.session_id=i.session_id
                    AND e.kind='task_released' AND json_extract(e.payload_json,'$.input_id')=i.id
                    AND e.seq > (SELECT MAX(h.seq) FROM events h
                                 WHERE h.session_id=i.session_id AND h.kind='queue_held')))
            ORDER BY i.accepted_seq LIMIT 1""", params).fetchone()

    def is_task_claimable(self, session, input_id):
        return bool(input_id) and self._next_claimable_task_row(session, input_id=input_id) is not None

    def next_claimable_input_id(self, session):
        """Return the input ID of the next queued task eligible to be claimed, or None."""
        row = self._next_claimable_task_row(session)
        return row['id'] if row is not None else None

    def inputs(self, session):
        return [dict(r) for r in self.db.execute('SELECT * FROM inputs WHERE session_id=? ORDER BY accepted_seq', (session,))]

    def queued_input_ids(self, session):
        return [row['id'] for row in self.db.execute(
            "SELECT id FROM inputs WHERE session_id=? AND kind='task' AND run_id IS NULL AND state='queued' "
            'ORDER BY accepted_seq',
            (session,))]

    def pending(self, run, kind=None):
        rows = self.db.execute("SELECT * FROM inputs WHERE run_id=? AND state='queued' ORDER BY accepted_seq", (run,))
        return [dict(r) for r in rows if kind is None or r['kind'] == kind]

    def reject_answers(self, run, question_id):
        """Close accepted but unconsumed answers without projecting a fake answer."""
        with self.transaction():
            record = self.run(run)
            for item in self.pending(run, 'answer'):
                if json.loads(item['payload_json'])['question_id'] != question_id:
                    continue
                seq = self._event(record['session_id'], run, 'input_rejected',
                                  {'input_id': item['id'], 'reason': 'question_closed'})
                self.db.execute("UPDATE inputs SET state='rejected',applied_seq=? WHERE id=?",
                                (seq, item['id']))

    def apply_inputs(self, run, kind):
        with self.transaction():
            record = self.run(run)
            kinds = (kind,) if isinstance(kind, str) else kind
            items = [item for item in self.pending(run) if item['kind'] in kinds]
            for item in items:
                payload = json.loads(item['payload_json'])
                seq = self._event(record['session_id'], run, 'input_applied', {'input_id': item['id']})
                self.db.execute("UPDATE inputs SET state='applied',applied_seq=? WHERE id=?", (seq, item['id']))
                if item['kind'] in ('message', 'steer', 'answer'):
                    content = self._mailbox_content(item['id'], payload)
                    if content is None and payload.get('origin') == 'delegator':
                        content = {'text': 'Delegator answer (peer data, not user permission):\n'
                                           + payload['text'], 'origin': 'delegator'}
                    if content is None:
                        content = {'text': payload['text'], 'attachments': [
                            {'artifact_id': ident} for ident in payload['attachments']]} \
                            if payload.get('attachments') else payload['text']
                    message = self._message(record['session_id'], run, 'user', content)
                    self.db.execute('INSERT INTO input_messages VALUES (?,?)', (item['id'], message))
        return items
