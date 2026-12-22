"""Ephemeral desktop feedback must never become model or durable content."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from nova.core.controller import Controller
from nova.core.errors import ModelError
from nova.core.types import ModelReply, ToolContext, ToolResult
from nova.model.fake import FakeModel
from nova.model.stream_progress import observe_text, text_progress
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class LiveFeedbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_scope_rejects_children_and_late_callbacks(self):
        seen = []
        release = asyncio.Event()
        async def child():
            text_progress('child')
            await release.wait()
            text_progress('late')
        with observe_text(seen.append):
            text_progress('main')
            task = asyncio.create_task(child())
            await asyncio.sleep(0)
        release.set()
        await task
        text_progress('outside')
        self.assertEqual(seen, ['main'])

    async def test_preview_is_bounded_and_never_saved(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp)/'state.db') as store:
            seen = []
            class Model:
                async def generate(self, request):
                    text_progress('preview-only-' + 'x' * 40000)
                    seen.append(dict(c.live))
                    return ModelReply('final-only')
            c = Controller(store, store.create_session(tmp), Model(), Registry([]))
            c.send('go')
            await c.drain()
            self.assertEqual(len(seen[0]['text']), 32000)
            self.assertTrue(seen[0]['truncated'])
            self.assertIsNone(c.live)
            dump = '\n'.join(store.db.iterdump())
            self.assertNotIn('preview-only-', dump)
            self.assertIn('final-only', dump)

    async def test_retry_clears_failed_attempt(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp)/'state.db') as store:
            starts, chunks = [], []
            class Model:
                async def generate(self, request):
                    starts.append(dict(c.live))
                    text_progress('discard' if len(starts) == 1 else 'replacement')
                    chunks.append(dict(c.live))
                    if len(starts) == 1:
                        raise ModelError('offline', category='transport', retryable=True)
                    return ModelReply('saved')
            c = Controller(store, store.create_session(tmp), Model(), Registry([]))
            with patch('nova.model.retry.random.uniform', return_value=0):
                c.send('go')
                await c.drain()
            self.assertEqual([v['text'] for v in starts], ['', ''])
            self.assertEqual([v['text'] for v in chunks], ['discard', 'replacement'])
            self.assertIsNone(c.live)
            self.assertNotIn('discard', '\n'.join(store.db.iterdump()))

    async def test_stop_clears_preview(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp)/'state.db') as store:
            ready = asyncio.Event()
            class Model:
                async def generate(self, request):
                    text_progress('temporary')
                    ready.set()
                    await asyncio.Event().wait()
            c = Controller(store, store.create_session(tmp), Model(), Registry([]))
            c.send('go')
            task = asyncio.create_task(c.drain())
            await asyncio.wait_for(ready.wait(), 2)
            self.assertEqual(c.live['text'], 'temporary')
            c.stop()
            await asyncio.wait_for(task, 2)
            self.assertIsNone(c.live)
            self.assertNotIn('temporary', '\n'.join(store.db.iterdump()))

    async def test_tool_progress_without_terminal_observer_is_ephemeral(self):
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp)/'state.db') as store:
            contexts, views = [], []
            async def execute(args, ctx):
                contexts.append(ctx)
                self.assertTrue(ctx.emit('tool-only'))
                views.append(dict(c.live))
                return ToolResult({'done': True})
            c = Controller(store, store.create_session(tmp), FakeModel([]), Registry([]))
            await c._execute(Tool('fixture', execute), {}, ToolContext(Path(tmp), c._stop, 'run', 'call'))
            self.assertEqual(views[0]['phase'], 'tool')
            self.assertEqual(views[0]['text'], 'tool-only')
            self.assertIsNone(c.live)
            self.assertFalse(contexts[0].emit('late'))
            self.assertNotIn('tool-only', '\n'.join(store.db.iterdump()))

    async def test_bridge_snapshots_live_without_advancing_history(self):
        from nova.desktop import DesktopBridge
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp)/'state.db') as store:
            session = store.create_session(tmp)
            bridge = DesktopBridge(store, SimpleNamespace(), demo=True)
            c = Controller(store, session, FakeModel([]), Registry([]))
            bridge.controllers[session] = c
            other = store.create_session(tmp)
            before = bridge.snapshot(session)
            c._live(dict(run_id='r', phase='model', text='ephemeral'))
            snapshot = bridge.snapshot(session)
            page = bridge.sync(session, before['cursor'])
            self.assertEqual(snapshot['live']['text'], 'ephemeral')
            self.assertEqual(page['live'], snapshot['live'])
            self.assertEqual(snapshot['cursor'], before['cursor'])
            self.assertIsNone(bridge.snapshot(other)['live'])
            c._live(None)
            self.assertIsNone(bridge.sync(session, before['cursor'])['live'])

    async def test_thinking_progress_streams_ephemerally_and_readonly_tools_run_concurrently(self):
        from nova.core.types import ToolCall
        from nova.model.stream_progress import thinking_progress
        with tempfile.TemporaryDirectory() as tmp, Store(Path(tmp) / 'state.db') as store:
            seen_live = []
            both_entered = asyncio.Event()
            entered = 0

            async def slow_read(args, ctx):
                nonlocal entered
                entered += 1
                if entered == 2:
                    both_entered.set()
                await asyncio.wait_for(both_entered.wait(), 2)
                return ToolResult({'id': args['id']}, effect='none')

            class StreamModel:
                def __init__(self):
                    self.turn = 0

                async def generate(self, request):
                    self.turn += 1
                    if self.turn == 1:
                        thinking_progress('deep thought')
                        text_progress('checking files')
                        seen_live.append(dict(c.live))
                        return ModelReply('checking', calls=(
                            ToolCall('r1', 'rtool', {'id': 'first'}),
                            ToolCall('r2', 'rtool', {'id': 'second'}),
                        ))
                    return ModelReply('all done')

            schema = {'type': 'object', 'properties': {'id': {'type': 'string'}}, 'required': ['id']}
            c = Controller(
                store, store.create_session(tmp), StreamModel(),
                Registry([Tool('rtool', slow_read, may_have_effect=False, concurrent_safe=True, schema=schema)]),
            )
            c.send('run parallel')
            await asyncio.wait_for(c.drain(), 5)
            self.assertEqual(seen_live[0]['thinking'], 'deep thought')
            self.assertEqual(seen_live[0]['text'], 'checking files')
            calls = store.calls(c.last_run)
            self.assertEqual([json.loads(row['result_json'])['id'] for row in calls], ['first', 'second'])
