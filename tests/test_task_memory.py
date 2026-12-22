"""Durable task checkpoints and bounded maintenance, without network services."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from nova.context.contributions import ContextContributions
from nova.context.manager import ContextManager
from nova.core.hooks import HookEvent, Pass
from nova.core.task_memory import ID, REVISION, TaskMemoryPolicy, task_context
from nova.task_lineage import task_root
from nova.store.sqlite import Store


class TaskMemoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'state.db'
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.close())
        self.session = self.store.create_session(self.tmp.name)
        self.store.enqueue(self.session, 'Implement the feature and verify it')
        self.run = self.store.claim(self.session)
        self.policy = TaskMemoryPolicy(self.store)
        self.args = dict(goal='Feature', acceptance='Checks pass', stage='testing',
                         verified='Unit checks pass', remaining='Integration', next='Run integration')

    async def save(self, **extra):
        return await self.policy.execute({**self.args, **extra}, SimpleNamespace(run_id=self.run))

    async def boundary(self, step, name='model.before_request', run=None):
        return await self.policy.handle(HookEvent(name, self.session, run or self.run,
                                                  str(step), 0), None)

    async def test_checkpoint_survives_reopen_and_explicit_continuation(self):
        receipt = await self.save()
        self.assertEqual(receipt.content['status'], 'persisted')
        self.assertFalse(receipt.content['published'])
        before = task_context(self.store, self.run)
        self.store.finish(self.run, 'interrupted', 'restart')
        self.store.close()
        self.store = Store(self.path)
        self.policy = TaskMemoryPolicy(self.store)
        self.store.enqueue_continuation(self.session)
        continued = self.store.claim(self.session)
        self.assertEqual(task_root(self.store, continued), self.run)
        self.assertEqual(task_context(self.store, continued), before)
        self.assertIn('not authorization', before['warning'])
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 0)

    async def test_correction_marks_checkpoint_stale_until_updated(self):
        await self.save()
        await self.boundary('correction', 'input.applied')
        self.assertTrue(task_context(self.store, self.run)['needs_refresh'])
        # Isolated TaskMemoryPolicy does not emit periodic reminders on model.before_request.
        self.assertEqual(self.policy.describe().hooks[0].spec.events, ('input.applied',))
        self.assertIsInstance(await self.boundary(1), Pass)
        self.args['goal'] = 'Corrected goal'
        await self.save()
        current = task_context(self.store, self.run)
        self.assertFalse(current['needs_refresh'])
        self.assertEqual(current['checkpoint']['goal'], 'Corrected goal')

    async def test_isolated_policy_never_injects_periodic_reminders(self):
        for step in range(1, 35):
            self.assertIsInstance(await self.boundary(step), Pass)

    async def test_new_task_and_session_do_not_inherit_checkpoint(self):
        await self.save()
        self.store.finish(self.run, 'completed')
        self.store.enqueue(self.session, 'Unrelated task')
        other = self.store.claim(self.session)
        self.assertEqual(task_root(self.store, other), other)
        self.assertIsNone(task_context(self.store, other))
        self.store.finish(other, 'completed')
        session = self.store.create_session(self.tmp.name)
        self.store.enqueue(session, 'New session task')
        fresh = self.store.claim(session)
        self.assertIsNone(task_context(self.store, fresh))
        self.store.set_hook_state(other, ID, REVISION, {'checkpoint': self.args})
        self.assertIsNone(task_context(self.store, fresh))

    async def test_context_budget_counts_checkpoint_and_ledger_is_only_a_receipt(self):
        manager = ContextManager(self.store, self.session,
                                 contributions=ContextContributions(self.store, (self.policy,)))
        before = manager.preview(self.run)['input_estimate']
        ledger = {'path': 'artifacts/task.md', 'evidence': 'file write tool receipt'}
        await self.save(ledger=ledger)
        view = manager.request_messages(self.run)
        self.assertEqual(view[-1]['content']['task_checkpoint']['checkpoint']['goal'], 'Feature')
        self.assertGreater(manager.preview(self.run)['input_estimate'], before)
        self.assertEqual(task_context(self.store, self.run)['ledger']['verification'],
                         'model_reported_receipt')
        self.assertFalse((Path(self.tmp.name) / ledger['path']).exists())
        await manager.aclose()

    async def test_needs_refresh_flag_alone_does_not_reinject_duplicate_checkpoint(self):
        from nova.core.task_memory import task_messages
        contributions = ContextContributions(self.store, (self.policy,))
        await self.save()
        # First delivery emits the checkpoint snapshot and persists it.
        self.assertEqual(len(task_messages(self.store, self.run)), 1)
        contributions.persist(self.run)
        self.assertEqual(task_messages(self.store, self.run), [])

        # input.applied flips needs_refresh=True: task_context reflects it,
        # but task_messages MUST NOT re-inject an identical copy of the checkpoint.
        await self.boundary('followup', 'input.applied')
        self.assertTrue(task_context(self.store, self.run)['needs_refresh'])
        self.assertEqual(task_messages(self.store, self.run), [])

        # Updating substantive checkpoint content DOES emit the updated snapshot.
        self.args['stage'] = 'delivery'
        await self.save()
        updated = task_messages(self.store, self.run)
        self.assertEqual(len(updated), 1)
        self.assertEqual(updated[0]['content']['task_checkpoint']['checkpoint']['stage'], 'delivery')
