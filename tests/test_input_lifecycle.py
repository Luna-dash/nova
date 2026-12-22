import asyncio
import json
from pathlib import Path
import queue
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from nova.app import live
from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.files import file_tools
from nova.tools.registry import Registry, Tool


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(Path(self.tmp.name))

    def controller(self, replies, tools=(), **kw):
        return Controller(self.store, self.session, FakeModel(replies), Registry(tools), **kw)

    async def wait_until(self, predicate):
        async with asyncio.timeout(3):
            while not predicate():
                await asyncio.sleep(.001)

    async def test_input_during_terminal_cleanup_is_new_task(self):
        entered, release = asyncio.Event(), asyncio.Event()
        class Context:
            async def invalidate(self):
                entered.set()
                await release.wait()
        c = self.controller([ModelReply('done'), ModelReply('next done')])
        c.send('first')
        original = c._run
        async def run(ident):
            c.context_manager = None
            await original(ident)
            c.context_manager = Context()
        c._run = run
        task = asyncio.create_task(c.drain())
        try:
            await asyncio.wait_for(entered.wait(), 2)
            receipt = c.send('next', input_id='next')
            self.assertEqual(receipt.kind, 'task')
            with self.assertRaises(ValueError):
                c.send('too late', steer=True)
        finally:
            release.set()
            await task
        self.assertEqual(self.store.input(self.session, 'next')['state'], 'applied')
        self.assertEqual(self.store.run(c.last_run)['status'], 'completed')

    async def test_answer_superseded_by_steer_is_rejected(self):
        c = self.controller([ModelReply(calls=(ToolCall('q', 'ask_user', {'question': 'which?'}),)), ModelReply('done')])
        c.send('work')
        task = asyncio.create_task(c.drain())
        try:
            await self.wait_until(lambda: c.question is not None)
            receipt = c.answer(c.question['id'], 'old answer')
            c.send('different direction', steer=True)
            await asyncio.wait_for(task, 2)
            self.assertEqual(self.store.input(self.session, receipt.input_id)['state'], 'rejected')
            self.assertEqual(self.store.pending(c.last_run), [])
            self.assertNotIn('old answer', str(c.model.requests[-1].messages))
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_approval_close_failure_preserves_cancellation(self):
        c = self.controller([ModelReply(calls=(ToolCall('w', 'file_write', {'path': 'a.txt', 'content': 'x'}),))], file_tools(), approval_mode='ask')
        c.send('work')
        task = asyncio.create_task(c.drain())
        await self.wait_until(lambda: c.approval is not None)
        original = self.store.approval_event
        def event(run, kind, payload):
            if kind == 'approval_closed':
                raise OSError('synthetic close failure')
            return original(run, kind, payload)
        with patch.object(self.store, 'approval_event', event):
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(c.halted)
        self.assertIsNone(c.approval)
        self.assertFalse((Path(self.tmp.name) / 'a.txt').exists())

    async def test_live_reuses_pending_reader_after_approval_timeout(self):
        lines = queue.Queue()
        reads = []
        class Input:
            def isatty(self):
                return True
            def readline(self):
                reads.append(threading.get_ident())
                return lines.get(timeout=3)
        c = self.controller([
            ModelReply(calls=(ToolCall('w', 'file_write', {'path': 'a.txt', 'content': 'x'}),)),
            ModelReply(calls=(ToolCall('q', 'ask_user', {'question': 'answer?'}),)),
            ModelReply('done')], file_tools(), approval_mode='ask', question_timeout=.25)
        c.model.aclose = AsyncMock()
        args = SimpleNamespace(command='run', interactive=True, prompt='work')
        for key, value in dict(home=Path('.nova'), model='fixture', context_window=128000,
                max_tokens=1024, context_safety=2048, enable_file_writes=False,
                enable_code_run=False, approval_mode='ask').items():
            vars(args).setdefault(key, value)
        output = []
        def emit(*values, **kwargs):
            output.append(' '.join(map(str, values)))
            if '[approval' not in output[-1] and 'answer?' in output[-1]:
                lines.put('real answer\n')
        with patch('nova.app.open_session', return_value=self.session), patch('nova.runtime.make_model', return_value=c.model), patch('nova.runtime.make_controller', return_value=c), patch('sys.stdin', Input()), patch('builtins.print', emit):
            result = await asyncio.wait_for(live(self.store, args), 3)
        lines.put('')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(len(reads), 1)
        call = self.store.calls(c.last_run)[1]
        self.assertEqual(json.loads(call['result_json'])['answer'], 'real answer')

    async def test_execution_timeout_keeps_effect_gate(self):
        for may_have_effect in (False, True):
            with self.subTest(may_have_effect=may_have_effect):
                self.session = self.store.create_session(Path(self.tmp.name))
                async def hang(args, ctx):
                    # Start the deadline inside the tool, not during filesystem setup.
                    c._execution_timeout.reschedule(asyncio.get_running_loop().time() + .03)
                    await asyncio.Event().wait()
                c = self.controller([ModelReply(calls=(ToolCall('t', 'hang', {}),))],
                                    [Tool('hang', hang, may_have_effect=may_have_effect)],
                                    timeout=10)
                c.send('work')
                await asyncio.wait_for(c.drain(), 2)
                call = self.store.calls(c.last_run)[0]
                self.assertEqual(json.loads(call['result_json'])['cause'], 'execution_timeout')
                self.assertEqual(call['effect'], 'unknown' if may_have_effect else 'none')
                self.assertEqual(self.store.run(c.last_run)['status'],
                                 'needs_review' if may_have_effect else 'cancelled')

    async def test_tool_timeout_has_reason_and_exception_type(self):
        async def hang(args, ctx):
            async with asyncio.timeout(.01):
                await asyncio.Event().wait()
        c = self.controller([ModelReply(calls=(ToolCall('t', 'hang', {}),)), ModelReply('done')], [Tool('hang', hang, may_have_effect=False)])
        c.send('work')
        await c.drain()
        value = json.loads(self.store.calls(c.last_run)[0]['result_json'])
        self.assertEqual(value['reason'], 'tool_timeout')
        self.assertEqual(value['error_type'], 'TimeoutError')
