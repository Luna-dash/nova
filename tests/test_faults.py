import asyncio
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry, Tool


class FaultTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(Path(self.tmp.name))

    async def test_result_storage_failure_closes_gate(self):
        seen = []
        async def effect(args, context):
            seen.append(args['n'])
            return {}
        model = FakeModel([ModelReply(calls=(ToolCall('a', 'effect', {'n': 1}), ToolCall('b', 'effect', {'n': 2})))])
        c = Controller(self.store, self.session, model, Registry([Tool('effect', effect)]))
        c.send('work')
        with patch.object(self.store, 'result', side_effect=sqlite3.OperationalError('disk full')):
            with self.assertRaises(sqlite3.OperationalError):
                await c.drain()
        self.assertEqual(seen, [1])
        self.assertTrue(c.halted)
        with self.assertRaises(RuntimeError):
            c.send('more')
        self.store.recover()
        self.assertEqual(self.store.run(c.last_run)['status'], 'needs_review')

    async def test_stop_accepts_plain_input_before_settling(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def slow(request):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()
                raise
        c = Controller(self.store, self.session, FakeModel([slow, ModelReply('resumed')]), Registry())
        c.send('work')
        task = asyncio.create_task(c.drain())
        await asyncio.wait_for(started.wait(), 2)
        c.stop()
        try:
            receipt = c.send('explicit new intent')
            self.assertEqual(self.store.input(self.session, receipt.input_id)['state'], 'queued')
        finally:
            release.set()
            await asyncio.wait_for(task, 2)
        self.assertEqual(self.store.input(self.session, receipt.input_id)['state'], 'applied')
        self.assertEqual(self.store.run(c.last_run)['status'], 'completed')

    async def test_external_cancel_keeps_uncertain_effect_for_review(self):
        started = asyncio.Event()
        async def effect(args, context):
            started.set()
            await asyncio.Event().wait()
        c = Controller(self.store, self.session,
                       FakeModel([ModelReply(calls=(ToolCall('a', 'effect'),))]),
                       Registry([Tool('effect', effect)]))
        c.send('work')
        task = asyncio.create_task(c.drain())
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.store.calls(c.last_run)[0]['state'], 'unknown')
        self.assertEqual(self.store.run(c.last_run)['status'], 'needs_review')
