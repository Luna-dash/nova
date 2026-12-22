"""Session-wide, read-only recovery projection contracts."""
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

from nova.desktop_recovery import recovery_status
from nova.store.sqlite import Store


class RecoveryStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'state.db'
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.close())
        self.session = self.store.create_session(self.tmp.name)

    def view(self, **kw):
        latest = self.store.db.execute(
            'SELECT id,status,end_reason FROM runs WHERE session_id=? ORDER BY rowid DESC LIMIT 1',
            (self.session,)).fetchone()
        return recovery_status(self.store, self.session, latest, **kw)

    def test_empty_and_reads_never_write(self):
        before = list(self.store.db.iterdump())
        for _ in range(3):
            r = self.view()
            self.assertIsNone(r['latest_run'])
            self.assertEqual(r['inputs']['accepted'], 0)
            self.assertEqual(r['unknown_calls']['count'], 0)
            self.assertEqual(r['note']['version'], 0)
            self.assertIsNone(r['note']['live_diagnostic'])
        self.assertEqual(before, list(self.store.db.iterdump()))

    def test_input_counts_bounded_details_and_session_isolation(self):
        other = self.store.create_session(self.tmp.name)
        self.store.enqueue(other, 'other task')
        for i in range(15):
            self.store.enqueue(self.session, f'task {i}')
        run = self.store.claim(self.session)
        self.store.cancel_input(self.session, self.view()['inputs']['pending'][0]['id'])
        before = list(self.store.db.iterdump())
        r = self.view(limit=3)
        self.assertEqual(r['inputs']['accepted'], 15)
        self.assertEqual(r['inputs']['applied'], 1)
        self.assertEqual(r['inputs']['rejected'], 1)
        self.assertEqual(r['inputs']['queued'], 13)
        self.assertEqual(len(r['inputs']['pending']), 3)
        self.assertTrue(r['inputs']['has_more'])
        self.assertEqual(r['latest_run']['id'], run)
        self.assertEqual(before, list(self.store.db.iterdump()))

    def test_note_coverage_new_material_and_restart(self):
        self.store.enqueue(self.session, 'original goal')
        run = self.store.claim(self.session)
        records = self.store.context_records(run)
        note = self.store.publish_context(self.session, 0, records, 'Goal, not delivery.', {})
        self.store.finish(run, 'completed')
        self.store.enqueue(self.session, 'new goal')
        self.store.claim(self.session)
        manager = SimpleNamespace(task=None, last={'publication': 'deferred'}, deferrals=2)
        live = self.view(manager=manager)
        self.assertEqual(live['note']['through_seq'], note['through_seq'])
        self.assertEqual(live['note']['version'], 1)
        self.assertEqual(live['note']['newer_messages'], 1)
        self.assertEqual(live['note']['live_diagnostic']['publication'], 'deferred')
        self.store.close()
        self.store = Store(self.path)
        restarted = self.view()
        self.assertIsNone(restarted['note']['live_diagnostic'])
        self.assertEqual({k: v for k, v in restarted['note'].items() if k != 'live_diagnostic'},
                         {k: v for k, v in live['note'].items() if k != 'live_diagnostic'})

    def test_old_unknown_and_pending_approval_survive_newer_run_and_resolution(self):
        self.store.enqueue(self.session, 'first')
        old = self.store.claim(self.session)
        step = self.store.start_step(old, {})
        for i in range(15):
            self.store.db.execute('''INSERT INTO calls
                (id,step_id,ordinal,provider_call_id,tool_name,tool_version,args_json,args_hash,state,effect)
                VALUES (?,?,?,?,?,?,?,?,'unknown','unknown')''',
                (f'call-{i}', step, i, f'provider-{i}', 'write_file', '1', '{}', 'hash'))
        self.store.db.execute('''INSERT INTO approvals
            (id,call_id,binding_hash,policy_version,expires_at,state)
            VALUES ('approval','call-0','hash','1','2099-01-01','pending')''')
        self.store.finish(old, 'needs_review')
        # A newer terminal run must not hide unresolved historical effects.
        self.store.db.execute("INSERT INTO runs (id,session_id,status,config_json,created_at) VALUES ('newer',?,'completed','{}','now')", (self.session,))
        r = self.view(limit=3)
        self.assertEqual(r['latest_run']['id'], 'newer')
        self.assertEqual(r['unknown_calls']['count'], 15)
        self.assertEqual(len(r['unknown_calls']['items']), 3)
        self.assertTrue(r['unknown_calls']['has_more'])
        self.assertEqual(r['approvals']['count'], 1)
        self.store.db.execute("UPDATE approvals SET state='invalidated'")
        self.store._event(self.session, old, 'review_resolved', {'note': 'Checked independently'})
        resolved = self.view()
        self.assertEqual(resolved['unknown_calls']['count'], 0)
        self.assertEqual(resolved['approvals']['count'], 0)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM calls WHERE effect='unknown'").fetchone()[0], 15)

    def test_runtime_outcome_is_not_a_model_declaration(self):
        self.store.enqueue(self.session, 'task')
        run = self.store.claim(self.session)
        self.store.finish(run, 'completed')
        r = self.view()
        self.assertEqual(r['latest_run']['status'], 'completed')
        self.assertNotEqual(r['latest_run']['outcome']['source'], 'model_declaration')
        before = list(self.store.db.iterdump())
        self.view()
        self.assertEqual(before, list(self.store.db.iterdump()))

    def test_task_maintenance_is_read_only_durable_and_task_scoped(self):
        self.store.enqueue(self.session, 'first task')
        run = self.store.claim(self.session)
        state = {'checkpoint': {'goal': 'First goal', 'next': 'Verify'},
                 'checkpoint_run': run, 'needs_refresh': True,
                 'ledger': {'path': 'task.md', 'evidence': 'receipt', 'run_id': run}}
        self.store.set_hook_state(run, 'task.checkpoint', '1', state)
        before = list(self.store.db.iterdump())
        view = self.view()['task']
        self.assertEqual(view['task_id'], run)
        self.assertTrue(view['needs_refresh'])
        self.assertEqual(view['refresh_basis'], 'input_applied')
        self.assertIsNone(view['ledger']['observation'])
        self.assertEqual(before, list(self.store.db.iterdump()))
        self.store.finish(run, 'interrupted', 'restart')
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(self.view()['task'], view)
        self.store.enqueue_continuation(self.session)
        continued = self.store.claim(self.session)
        inherited = self.view()['task']
        self.assertEqual(inherited['task_id'], run)
        self.assertEqual(inherited['checkpoint'], state['checkpoint'])
        self.store.finish(continued, 'completed')
        self.store.enqueue(self.session, 'unrelated task')
        fresh = self.store.claim(self.session)
        clean = self.view()['task']
        self.assertEqual(clean['task_id'], fresh)
        self.assertIsNone(clean['checkpoint'])
        self.assertIsNone(clean['needs_refresh'])
        self.assertIsNone(clean['ledger'])

    def test_task_refresh_unknown_and_saved_and_file_observation(self):
        from unittest.mock import patch
        self.store.enqueue(self.session, 'task')
        run = self.store.claim(self.session)
        self.assertEqual(self.view()['task']['refresh_basis'], 'unknown')
        state = {'checkpoint': {'goal': 'Goal', 'next': 'Check'}, 'needs_refresh': False,
                 'ledger': {'path': 'task.md', 'run_id': run, 'evidence': 'receipt'}}
        self.store.set_hook_state(run, 'task.checkpoint', '1', state)
        outcome = {'content': {'file_verification': {'observed_at': 'yesterday',
                   'files': [{'path': 'task.md', 'status': 'observed', 'bytes': 4, 'sha256': 'abc'}]}}}
        with patch.object(self.store, 'task_outcome', return_value=outcome):
            view = self.view()['task']
        self.assertEqual(view['refresh_basis'], 'checkpoint_saved')
        self.assertEqual(view['ledger']['verification'], 'model_reported_receipt')
        self.assertEqual(view['ledger']['observation']['status'], 'observed')
        self.assertEqual(view['ledger']['observation']['observed_at'], 'yesterday')
        outcome['content']['file_verification']['files'][0]['path'] = 'different.md'
        with patch.object(self.store, 'task_outcome', return_value=outcome):
            self.assertIsNone(self.view()['task']['ledger']['observation'])

    def test_real_checkpoint_policy_and_correction_projection(self):
        import asyncio
        from nova.core.task_memory import TaskMemoryPolicy
        from nova.core.hooks import HookEvent
        self.store.enqueue(self.session, 'task')
        run = self.store.claim(self.session)
        policy = TaskMemoryPolicy(self.store)
        args = dict(goal='Goal', acceptance='Checks pass', stage='Testing',
                    verified='Unit checks', remaining='Integration', next='Run checks')
        asyncio.run(policy.execute(args, SimpleNamespace(run_id=run)))
        self.assertEqual(self.view()['task']['refresh_basis'], 'checkpoint_saved')
        self.assertEqual(self.view()['task']['checkpoint'], args)
        asyncio.run(policy.handle(HookEvent('input.applied', self.session, run, 'correction', 0), None))
        self.assertEqual(self.view()['task']['refresh_basis'], 'input_applied')
        asyncio.run(policy.execute(dict(args, goal='Corrected'), SimpleNamespace(run_id=run)))
        self.assertFalse(self.view()['task']['needs_refresh'])
        self.assertEqual(self.view()['task']['checkpoint']['goal'], 'Corrected')


if __name__ == '__main__':
    unittest.main()
