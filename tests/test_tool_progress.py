import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall, ToolContext, ToolProgress, ToolResult
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.progress import ProgressChannel, format_progress
from nova.tools.registry import Registry, Tool


class ProgressTests(unittest.IsolatedAsyncioTestCase):
    async def test_progress_is_live_scoped_and_not_model_or_durable_content(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            updates, contexts = [], []
            async def execute(args, ctx):
                contexts.append(ctx)
                self.assertEqual(ctx.workspace, Path(directory).resolve())
                self.assertTrue(ctx.emit('display-only-marker'))
                self.assertEqual(updates[-1].call_id, ctx.call_id)
                return ToolResult({'answer': 42})
            model = FakeModel([ModelReply(calls=(ToolCall('c1', 'echo'), ToolCall('c2', 'echo'))),
                               ModelReply(text='done')])
            controller = Controller(store, session, model,
                                    Registry([Tool('echo', execute, may_have_effect=False)]),
                                    on_progress=updates.append)
            controller.send('go')
            await controller.drain()
            self.assertEqual([x.call_id for x in updates],
                             [x['id'] for x in store.calls(controller.last_run)])
            self.assertEqual({x.run_id for x in updates}, {controller.last_run})
            self.assertEqual({x.tool_name for x in updates}, {'echo'})
            self.assertFalse(contexts[0].emit('late'))
            self.assertNotIn('display-only-marker', json.dumps(store.messages(controller.last_run)))
            self.assertNotIn('display-only-marker', repr(model.requests))
            self.assertEqual(store.run(controller.last_run)['status'], 'completed')

    async def test_sink_failure_does_not_turn_success_into_tool_failure(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            count = []
            def broken(event):
                count.append(event)
                raise RuntimeError('terminal failed')
            async def execute(args, ctx):
                self.assertFalse(ctx.emit('first'))
                self.assertFalse(ctx.emit('second'))
                return ToolResult({'written': True}, effect='confirmed')
            model = FakeModel([ModelReply(calls=(ToolCall('c1', 'write'),)), ModelReply(text='done')])
            controller = Controller(store, store.create_session(directory), model,
                                    Registry([Tool('write', execute)]), on_progress=broken)
            controller.send('go')
            with self.assertLogs('nova.tools.progress', level='WARNING'):
                await controller.drain()
            self.assertEqual(len(count), 1)
            self.assertEqual(store.calls(controller.last_run)[0]['state'], 'succeeded')

    async def test_cancel_suppresses_cleanup_updates_and_releases_task(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            ready, contexts, updates, cleaned = asyncio.Event(), [], [], []
            async def execute(args, ctx):
                contexts.append(ctx)
                ctx.emit('started')
                ready.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cleaned.append(True)
                    self.assertFalse(ctx.emit('cleanup'))
            controller = Controller(store, store.create_session(directory),
                FakeModel([ModelReply(calls=(ToolCall('c1', 'wait'),))]),
                Registry([Tool('wait', execute)]), on_progress=updates.append)
            controller.send('go')
            task = asyncio.create_task(controller.drain())
            await asyncio.wait_for(ready.wait(), 2)
            controller.stop()
            await asyncio.wait_for(task, 2)
            self.assertEqual(cleaned, [True])
            self.assertEqual(len(updates), 1)
            self.assertFalse(contexts[0].emit('late'))

    async def test_bounds_wrong_thread_and_completion(self):
        stop, updates = asyncio.Event(), []
        channel = ProgressChannel(updates.append, 'r', 'c', 'echo', stop)
        channel.task = asyncio.current_task()
        self.assertFalse(channel.emit({'bad': 'type'}))
        self.assertFalse(channel.emit('x' * (channel.MAX_TEXT + 1)))
        self.assertFalse(await asyncio.to_thread(channel.emit, 'wrong thread'))
        for _ in range(channel.MAX_UPDATES):
            self.assertTrue(channel.emit('a'))
        self.assertFalse(channel.emit('overflow'))
        self.assertEqual(len(updates), channel.MAX_UPDATES)
        total = ProgressChannel(updates.append, 'r', 'c', 'echo', stop)
        total.task = asyncio.current_task()
        for _ in range(total.MAX_TOTAL // total.MAX_TEXT):
            self.assertTrue(total.emit('x' * total.MAX_TEXT))
        self.assertFalse(total.emit('overflow'))
        total.task = asyncio.create_task(asyncio.sleep(0))
        await total.task
        self.assertFalse(total.emit('after task'))

    async def test_legacy_context_and_no_observer(self):
        ctx = ToolContext(Path('.'), asyncio.Event())
        self.assertFalse(ctx.emit('ignored'))
        channel = ProgressChannel(None, 'r', 'c', 'echo', ctx.cancelled)
        channel.task = asyncio.current_task()
        self.assertFalse(channel.emit('ignored'))

    async def test_exception_closes_progress_channel(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            contexts = []
            async def execute(args, ctx):
                contexts.append(ctx)
                raise ValueError('failed')
            controller = Controller(store, store.create_session(directory), FakeModel([]),
                                    Registry(), on_progress=lambda event: None)
            with self.assertRaises(ValueError):
                await controller._execute(Tool('bad', execute), {},
                    ToolContext(Path(directory), controller._stop, 'r', 'c', 'bad'))
            self.assertFalse(contexts[0].emit('late'))

    async def test_live_entry_routes_progress_to_stderr(self):
        from contextlib import redirect_stdout, redirect_stderr
        from io import StringIO
        from types import SimpleNamespace
        from unittest.mock import patch, AsyncMock
        from nova.app import live

        async def execute(args, ctx):
            ctx.emit('frontend-marker')
            return ToolResult({'done': True})

        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            model = FakeModel([ModelReply(calls=(ToolCall('p', 'progress_test'),)),
                               ModelReply(text='finished')])
            model.aclose = AsyncMock()
            args = SimpleNamespace(session=None, workspace=Path(directory),
                home=Path(directory) / 'home', deny_path=[], max_steps=4,
                run_timeout=5, question_timeout=5, max_tokens=1024,
                command='run', prompt='go', interactive=False)
            for key, value in dict(home=Path('.nova'), model='fixture', context_window=128000,
                    max_tokens=1024, context_safety=2048, enable_file_writes=False,
                    enable_code_run=False, approval_mode='ask').items():
                vars(args).setdefault(key, value)
            stdout, stderr = StringIO(), StringIO()
            with patch('nova.runtime.make_model', return_value=model), \
                 patch('nova.runtime.workspace_tools', return_value=[
                     Tool('progress_test', execute, may_have_effect=False)]), \
                 redirect_stdout(stdout), redirect_stderr(stderr):
                result = await live(store, args)
            self.assertIn('frontend-marker', stderr.getvalue())
            self.assertEqual(stdout.getvalue(), '')
            self.assertNotIn('frontend-marker', json.dumps(result))
            model.aclose.assert_awaited_once()

    def test_terminal_format_escapes_controls(self):
        result = format_progress(ToolProgress('r', 'c', 'echo', 'line\n\x1b[2J'))
        self.assertNotIn('\x1b', result)
        self.assertNotIn('\n', result)
        self.assertIn('\\u001b', result)
