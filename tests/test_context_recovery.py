import tempfile
import unittest
from pathlib import Path

from nova.chat import Conversation, Display
from nova.context.contracts import ContextBudget
from nova.context.manager import ContextManager
from nova.core.controller import Controller
from nova.core.types import ModelReply, BudgetExceeded
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_receipt_survives_reopen_and_does_not_become_answer(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'state.db'
            store = Store(path)
            session = store.create_session(directory)
            store.enqueue(session, 'previous work')
            old = store.claim_next(session).run_id
            step = store.start_step(old, {'id': 'old'})
            store.commit_reply(step, ModelReply(text='recorded findings'), {})
            store.finish(old, 'completed')
            note = 'Unverified finding ' + 'n' * 1800
            store.publish_context(session, 0, store.context_records(old), note, {})
            manager = ContextManager(store, session, budget=ContextBudget.for_model(window=16000))
            model = FakeModel([ModelReply(text='must not run')])
            controller = Controller(store, session, model, Registry(), context_manager=manager)
            output = []
            display = Display(store, session, output.append)
            controller.send('x' * 60000)
            await controller.drain()
            run = controller.last_run
            receipt = store.context_interruption(run)
            self.assertEqual(receipt['note'], note)
            self.assertTrue(receipt['partial'])
            self.assertEqual(store.run(run)['status'], 'interrupted')
            self.assertEqual(model.requests, [])
            self.assertEqual(store.db.execute("SELECT count(*) FROM messages WHERE run_id=? AND role='assistant'", (run,)).fetchone()[0], 0)
            kinds = [r[0] for r in store.db.execute('SELECT kind FROM events WHERE run_id=? ORDER BY seq', (run,))]
            self.assertLess(kinds.index('context_interrupted'), kinds.index('run_ended'))
            display.flush()
            self.assertIn('未经最终核验', '\n'.join(output))
            self.assertIn('仅展示节选', '\n'.join(output))
            await manager.aclose()
            store.close()
            store = Store(path)
            try:
                self.assertEqual(store.context_interruption(run), receipt)
                restored = Controller(store, session, FakeModel([]), Registry())
                output.clear()
                chat = Conversation(store, restored, output.append)
                self.assertTrue(chat.submit('/partial'))
                self.assertIn(note, '\n'.join(output))
                self.assertEqual(store.run(run)['status'], 'interrupted')
            finally:
                store.close()

    async def test_other_budget_failure_has_no_context_receipt(self):
        class StepLimitModel:
            async def generate(self, request):
                raise BudgetExceeded('Model step limit reached')
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / 'state.db')
            try:
                session = store.create_session(directory)
                controller = Controller(store, session, StepLimitModel(), Registry())
                controller.send('hello')
                await controller.drain()
                self.assertEqual(store.run(controller.last_run)['status'], 'failed')
                self.assertIsNone(store.context_interruption(controller.last_run))
            finally:
                store.close()

    async def test_context_interruption_continues_without_replaying_committed_write(self):
        from unittest.mock import patch
        from nova.core.types import ContextBudgetExceeded, ToolCall
        from nova.tools.registry import Tool
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory) / 'state.db')
            manager = None
            try:
                session = store.create_session(directory)
                output = Path(directory) / 'output.txt'
                writes = []

                async def write_once(args, ctx):
                    writes.append(ctx.call_id)
                    output.write_text('committed output', encoding='utf8')
                    return {'path': 'output.txt'}

                manager = ContextManager(store, session,
                    ContextBudget(prepare=4000, trigger=5000, target=3000,
                                  note=700, window=12000, output=1000, safety=1000))
                original_prepare = manager.prepare
                preparations = 0

                async def interrupted_prepare(*args, **kwargs):
                    nonlocal preparations
                    preparations += 1
                    if preparations == 2:
                        manager.last = {'input_estimate': 9000, 'fixed_estimate': 500,
                                        'limit': 8000, 'target': 3000, 'after_estimate': 8500,
                                        'target_overshoot': 5500, 'meter': 'test-meter',
                                        'meter_exact': False, 'provider_error': 'must not persist'}
                        raise ContextBudgetExceeded('injected failure after committed tool result')
                    return await original_prepare(*args, **kwargs)

                model = FakeModel([ModelReply(calls=(ToolCall('write-1', 'write_once', {}),)),
                                   ModelReply(text='Verified existing output; no replay needed')])
                controller = Controller(store, session, model, Registry([Tool('write_once', write_once)]),
                                        context_manager=manager)
                with patch.object(manager, 'prepare', side_effect=interrupted_prepare):
                    controller.send('Write output once and verify it')
                    await controller.drain()
                    interrupted_run = controller.last_run
                    self.assertEqual(store.run(interrupted_run)['status'], 'interrupted')
                    self.assertIsNotNone(store.context_interruption(interrupted_run))
                    self.assertEqual(store.context_interruption(interrupted_run)['diagnostic'], {
                        'input_estimate': 9000, 'fixed_estimate': 500, 'limit': 8000,
                        'target': 3000, 'after_estimate': 8500, 'target_overshoot': 5500,
                        'meter': 'test-meter', 'meter_exact': False})
                    rendered = []
                    Display(store, session, rendered.append).interruption(
                        store.context_interruption(interrupted_run))
                    self.assertTrue(any(line.startswith('[context budget]') and
                                        'input_estimate=9000' in line for line in rendered))
                    self.assertFalse(any('must not persist' in line for line in rendered))
                    self.assertEqual(len(writes), 1)
                    self.assertEqual(store.calls(interrupted_run)[0]['state'], 'succeeded')
                    controller.continue_queue()
                    await controller.drain()
                self.assertEqual(store.run(controller.last_run)['status'], 'completed')
                self.assertEqual(len(writes), 1)
                self.assertEqual(output.read_text(encoding='utf8'), 'committed output')
                self.assertEqual(store.calls(controller.last_run), [])
                self.assertEqual(store.calls(interrupted_run)[0]['state'], 'succeeded')
            finally:
                if manager is not None:
                    await manager.aclose()
                store.close()
