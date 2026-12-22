"""Local completion checks do not issue a separate model review request."""
import json
from pathlib import Path
import tempfile
import unittest

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall, ToolResult
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class CompletionTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_reply_fails_without_retry(self):
        for text in ('', ' \n\t'):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as tmp, Store(Path(tmp)/'state.db') as store:
                requests = []
                class Model:
                    async def generate(self, request):
                        requests.append(request)
                        return ModelReply(text)
                c = Controller(store, store.create_session(tmp), Model(), Registry([]))
                c.send('work')
                await c.drain()
                run = store.run(c.last_run)
                self.assertEqual(run['status'], 'failed')
                failure = json.loads(run['end_reason'])
                self.assertEqual(failure['category'], 'protocol')
                self.assertFalse(failure['retryable'])
                self.assertIn('empty', failure['message'].lower())
                self.assertEqual(len(requests), 1)
                self.assertFalse(any(m['role'] == 'assistant' for m in store.messages(c.last_run)))

    async def test_late_control_input(self):
        for mode in ('stop', 'steer', 'both', 'none'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                class BoundaryStore(Store):
                    injected = False
                    def commit_reply(self, step, reply, versions):
                        super().commit_reply(step, reply, versions)
                        if not self.injected:
                            self.injected = True
                            if mode in ('steer', 'both'):
                                self.accept(c.session, c.active, 'steer', {'text': 'new direction'})
                            if mode in ('stop', 'both'):
                                self.accept(c.session, c.active, 'stop', {})
                with BoundaryStore(Path(tmp)/'state.db') as store:
                    requests = []
                    class Model:
                        async def generate(self, request):
                            requests.append(request)
                            return ModelReply('done')
                    c = Controller(store, store.create_session(tmp), Model(), Registry([]))
                    c.send('work')
                    await c.drain()
                    self.assertEqual(store.run(c.last_run)['status'],
                                     'cancelled' if mode in ('stop', 'both') else 'completed')
                    self.assertEqual(len(requests), 2 if mode == 'steer' else 1)
                    if mode == 'steer':
                        self.assertIn('new direction', str(requests[-1].messages))
                        self.assertEqual(store.pending(c.last_run, 'steer'), [])
                    if mode in ('stop', 'both'):
                        self.assertEqual(store.pending(c.last_run, 'stop'), [])
                    self.assertEqual(store.db.execute("SELECT COUNT(*) FROM events WHERE kind='run_ended'").fetchone()[0], 1)

    async def test_tool_only_reply_and_honest_failure_report(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp)/'state.db') as store:
            requests, effects = [], []
            class Model:
                async def generate(self, request):
                    requests.append(request)
                    if len(requests) == 1:
                        return ModelReply(calls=(ToolCall('a', 'effect'),))
                    return ModelReply('Blocked: the operation failed.')
            async def effect(args, ctx):
                effects.append(True)
                return ToolResult({'error': 'unavailable'}, success=False)
            c = Controller(store, store.create_session(tmp), Model(), Registry([Tool('effect', effect)]))
            c.send('work')
            await c.drain()
            self.assertEqual(store.run(c.last_run)['status'], 'completed')
            self.assertEqual(len(requests), 2)
            self.assertEqual(effects, [True])


class StoreCompletionTests(unittest.TestCase):
    def test_completion_decision_and_isolation(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp)/'state.db') as store:
            session = store.create_session(tmp)
            store.enqueue(session, 'work')
            run = store.claim(session)
            store.enqueue(session, 'next task')
            other = store.create_session(tmp)
            store.enqueue(other, 'other work')
            store.accept(other, None, 'steer', {'text': 'unrelated'})
            self.assertEqual(store.finish(run, 'completed'), 'completed')
            other_run = store.claim(other)
            self.assertIsNotNone(other_run)
            store.accept(other, other_run, 'stop', {})
            self.assertEqual(store.finish(other_run, 'completed'), 'stop')
            self.assertEqual(store.run(other_run)['status'], 'running')

    def test_stopping_and_unsettled_calls(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp)/'state.db') as store:
            session = store.create_session(tmp)
            store.enqueue(session, 'work')
            run = store.claim(session)
            store.db.execute("UPDATE runs SET status='stopping' WHERE id=?", (run,))
            self.assertEqual(store.finish(run, 'completed'), 'stop')
            store.db.execute("UPDATE runs SET status='running' WHERE id=?", (run,))
            step = store.start_step(run, {})
            store.commit_reply(step, ModelReply(calls=(ToolCall('a', 'effect'),)), {'effect': '1'})
            with self.assertRaisesRegex(ValueError, 'Unsettled calls'):
                store.finish(run, 'completed')
            self.assertEqual(store.run(run)['status'], 'running')
