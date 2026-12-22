"""Durable delegation relationships; no worker scheduling or model execution."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nova.store.sqlite import Store


class DelegationStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'state.db'
        self.store = Store(self.path)
        self.addCleanup(self.store.close)
        self.parent = self.store.create_session(self.tmp.name)
        self.store.enqueue(self.parent, 'parent task')
        self.run = self.store.claim(self.parent)
        self.step = self.store.start_step(self.run, {})
        self.store.db.execute(
            "INSERT INTO calls (id,step_id,ordinal,provider_call_id,tool_name,tool_version,args_json,args_hash,state,effect,intent_seq,result_seq,result_json) VALUES ('delegate-call',?,0,'provider-call','subagent_run','1',"
            "'{}','hash','planned','none',NULL,NULL,NULL)", (self.step,))
        self.kwargs = dict(origin_run_id=self.run, origin_call_id='delegate-call',
                           task='read source', profile_snapshot={'name': 'research'},
                           effective_policy={'write': False}, budget_scope_id='root-budget')

    def events(self, session):
        return [dict(row) for row in self.store.db.execute(
            'SELECT * FROM events WHERE session_id=? ORDER BY seq', (session,))]

    def create(self, **overrides):
        return self.store.create_delegation(**(self.kwargs | overrides))

    def end_parent(self):
        self.store.db.execute("UPDATE calls SET state='not_started' WHERE id='delegate-call'")
        self.store.finish(self.run, 'completed')

    def test_close_uses_origin_sequence_when_parent_far_ahead_of_child(self):
        for i in range(40):
            self.store.enqueue(self.parent, f'queued {i}')
        ident = self.create()
        link = self.store.delegation(ident)
        self.assertGreater(link['created_seq'], self.events(link['child_session_id'])[-1]['seq'])
        self.store.close_delegation(ident)
        closed = self.store.delegation(ident)['closed_seq']
        self.assertGreater(closed, link['created_seq'])
        self.assertEqual(self.events(self.parent)[-1]['seq'], closed)
        self.assertEqual(self.events(self.parent)[-1]['kind'], 'delegation_closed')
        self.assertEqual(self.events(link['child_session_id'])[-1]['kind'], 'delegation_closed')
        before = len(self.events(self.parent))
        self.store.close_delegation(ident)
        self.assertEqual(len(self.events(self.parent)), before)

    def test_atomic_creation_frozen_snapshots_and_idempotency(self):
        ident = self.create()
        record = self.store.delegation(ident)
        self.assertEqual(record['root_run_id'], self.run)
        self.assertEqual(record['origin_run_id'], self.run)
        self.assertEqual(record['profile_snapshot'], {'name': 'research'})
        self.assertEqual(record['effective_policy'], {'write': False})
        self.kwargs['profile_snapshot']['name'] = 'mutated'
        self.assertEqual(self.store.delegation(ident)['profile_snapshot'], {'name': 'research'})
        self.kwargs['profile_snapshot']['name'] = 'research'
        before = len(self.events(self.parent))
        self.assertEqual(self.create(), ident)
        self.assertEqual(len(self.events(self.parent)), before)
        self.assertEqual(len(self.store.sessions()), 2)
        self.assertEqual(len(self.store.inputs(record['child_session_id'])), 1)
        self.assertEqual(self.store.delegation_attempts(ident), [])
        for change in ({'task': 'different'}, {'effective_policy': {'write': True}},
                       {'budget_scope_id': 'another'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.create(**change)
        self.assertEqual(self.store.db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_claim_writes_parent_and_attempt_atomically_and_keeps_global_gate(self):
        ident = self.create()
        child = self.store.delegation(ident)['child_session_id']
        receipt = self.store.inputs(child)[0]
        self.assertEqual(self.store.claim_next(child).status, 'busy')
        self.assertEqual(self.store.delegation_attempts(ident), [])
        self.end_parent()
        result = self.store.claim_next(child)
        self.assertEqual(result.status, 'claimed')
        self.assertEqual(self.store.run(result.run_id)['parent_run_id'], self.run)
        attempts = self.store.delegation_attempts(ident)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0]['child_run_id'], result.run_id)
        self.assertEqual(attempts[0]['triggering_input_id'], receipt['id'])
        self.assertEqual(attempts[0]['attempt_no'], 1)
        self.assertEqual(attempts[0]['status'], 'running')
        self.store.finish(result.run_id, 'completed')
        self.assertEqual(self.store.delegation_attempts(ident)[0]['status'], 'completed')
        self.assertEqual(self.create(), ident)  # Replay still works after parent termination.
        with Store(self.path) as reopened:
            self.assertEqual(reopened.delegation(ident), self.store.delegation(ident))
            self.assertEqual(reopened.delegation_attempts(ident), self.store.delegation_attempts(ident))

    def test_nested_delegation_keeps_root_and_immediate_parent(self):
        ident = self.create()
        child = self.store.delegation(ident)['child_session_id']
        self.end_parent()
        child_run = self.store.claim_next(child).run_id
        step = self.store.start_step(child_run, {})
        self.store.db.execute(
            "INSERT INTO calls (id,step_id,ordinal,provider_call_id,tool_name,tool_version,args_json,args_hash,state,effect,intent_seq,result_seq,result_json) VALUES ('nested-call',?,0,'nested-provider','subagent_run','1',"
            "'{}','hash','planned','none',NULL,NULL,NULL)", (step,))
        nested = self.create(origin_run_id=child_run, origin_call_id='nested-call')
        record = self.store.delegation(nested)
        self.assertEqual(record['root_run_id'], self.run)
        self.assertEqual(record['origin_run_id'], child_run)
        self.store.db.execute("UPDATE calls SET state='not_started' WHERE id='nested-call'")
        self.store.finish(child_run, 'completed')
        grandchild_run = self.store.claim_next(record['child_session_id']).run_id
        self.assertEqual(self.store.run(grandchild_run)['parent_run_id'], child_run)
        self.assertEqual(self.store.delegation_attempts(nested)[0]['child_run_id'], grandchild_run)
        self.assertEqual(self.store.db.execute('PRAGMA foreign_key_check').fetchall(), [])

    def test_creation_failure_rolls_back_session_input_and_audit(self):
        original = self.store.accept
        before = self.events(self.parent)

        def fail_after_accept(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError('injected after input')

        with patch.object(self.store, 'accept', fail_after_accept), self.assertRaises(RuntimeError):
            self.create()
        self.assertEqual(len(self.store.sessions()), 1)
        self.assertEqual(self.events(self.parent), before)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM delegations').fetchone()[0], 0)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM inputs').fetchone()[0], 1)
        self.create()  # Failed transaction did not reserve the idempotency identity.

    def test_origin_call_must_belong_to_parent(self):
        other = self.store.create_session(self.tmp.name)
        self.store.db.execute("INSERT INTO runs VALUES ('other-run',?,NULL,'completed',NULL,'{}','now')", (other,))
        with self.assertRaises(ValueError):
            self.create(origin_run_id='other-run')
        self.assertEqual(len(self.store.sessions()), 2)

    def test_new_work_requires_live_parent(self):
        self.end_parent()
        with self.assertRaises(ValueError):
            self.create()
        self.assertEqual(len(self.store.sessions()), 1)

    def test_claim_failure_rolls_back_run_input_message_and_attempt(self):
        ident = self.create()
        child = self.store.delegation(ident)['child_session_id']
        self.end_parent()
        before = self.events(child)
        original = self.store._message

        def fail_after_message(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError('injected after message')

        with patch.object(self.store, '_message', fail_after_message), self.assertRaises(RuntimeError):
            self.store.claim_next(child)
        self.assertEqual(self.events(child), before)
        self.assertEqual(self.store.runs(child), [])
        self.assertEqual(self.store.delegation_attempts(ident), [])
        self.assertEqual(self.store.inputs(child)[0]['state'], 'queued')
        self.assertEqual(self.store.claim_next(child).status, 'claimed')

    def test_unbound_child_task_cannot_bypass_relationship(self):
        ident = self.create()
        child = self.store.delegation(ident)['child_session_id']
        self.store.cancel_input(child, self.store.inputs(child)[0]['id'])
        self.store.enqueue(child, 'unbound task')
        self.end_parent()
        with self.assertRaises(ValueError):
            self.store.claim_next(child)
        self.assertEqual(self.store.runs(child), [])

    def test_corrupt_input_binding_is_rejected_before_run_creation(self):
        ident = self.create()
        child = self.store.delegation(ident)['child_session_id']
        other = self.store.create_session(self.tmp.name)
        self.store.db.execute("INSERT INTO runs VALUES ('wrong-parent',?,NULL,'completed',NULL,'{}','now')", (other,))
        self.store.db.execute("UPDATE delegation_inputs SET parent_run_id='wrong-parent'")
        self.end_parent()
        with self.assertRaises(ValueError):
            self.store.claim_next(child)
        self.assertEqual(self.store.runs(child), [])
        self.assertEqual(self.store.delegation_attempts(ident), [])

    def test_managed_admission_requires_exact_readonly_policy(self):
        import json
        ident = self.create()
        child = self.store.delegation(ident)['child_session_id']
        self.store.bind_delegation_directories(ident, {
            'workspace': str(Path(self.tmp.name).resolve()), 'access_paths': [],
            'results_dir': None, 'revision': 1}, call_id='delegate-call')
        policy = {'version': 1, 'tools': ['file_read'], 'write': False,
                  'delegate': False, 'ask_user': False, 'external_paths': False}
        for bad in ({**policy, 'tools': ['code_run']},
                    {**policy, 'tools': []}, {**policy, 'write': True},
                    {**policy, 'extra': True}):
            with self.subTest(policy=bad):
                self.store.db.execute('UPDATE delegations SET effective_policy_json=? WHERE id=?',
                                      (json.dumps(bad), ident))
                with self.assertRaises(ValueError):
                    self.store.claim_next(child, managed_root=self.run)
                self.assertEqual(self.store.delegation_attempts(ident), [])
                self.assertEqual(self.store.runs(child), [])
        self.store.db.execute('UPDATE delegations SET effective_policy_json=? WHERE id=?',
                              (json.dumps(policy), ident))
        claimed = self.store.claim_next(child, managed_root=self.run)
        self.assertEqual(claimed.status, 'claimed')
        self.assertEqual(self.store.run(claimed.run_id)['parent_run_id'], self.run)
        foreign = self.store.create_session(self.tmp.name)
        self.store.enqueue(foreign, 'unrelated')
        self.assertEqual(self.store.claim_next(foreign).status, 'busy')
