"""Foreground execution ownership; no scheduler or provider calls."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from nova.core.controller import Controller
from nova.core.types import ModelReply
from nova.execution import ExecutionHost
from nova.model.fake import FakeModel
from nova.store.sqlite import Store
from nova.tools.registry import Registry


class ExecutionHostTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'state.db')
        self.addCleanup(self.store.close)
        self.host = ExecutionHost()
        async def cleanup():
            if not self.host._closed:
                await self.host.aclose()
        self.addAsyncCleanup(cleanup)

    def controller(self, replies=(), delay=0):
        session = self.store.create_session(self.tmp.name)
        model = FakeModel(replies, delay=delay)
        model.aclose = AsyncMock()
        ctrl = Controller(self.store, session, model, Registry())
        self.host.register(ctrl)
        return ctrl

    async def test_one_task_per_session_and_independent_sessions_keep_global_gate(self):
        first = self.controller([ModelReply(text='done')], delay=0.1)
        second = self.controller([ModelReply(text='second')])
        first.send('first')
        second.send('second')
        task = self.host.start(first.session)
        self.assertIs(self.host.start(first.session), task)
        while first.active is None:
            await asyncio.sleep(0)
        await self.host.start(second.session)
        self.assertEqual(second.last_claim.status, 'busy')
        self.assertEqual(second.model.requests, [])
        await task
        await self.host.start(second.session)
        self.assertEqual(self.store.run(second.last_run)['status'], 'completed')

    async def test_shutdown_settles_run_before_closing_resources_and_is_idempotent(self):
        ctrl = self.controller([ModelReply(text='late')], delay=10)
        ctrl.context_manager = SimpleNamespace(invalidate=AsyncMock(), aclose=AsyncMock())
        ctrl.send('start')
        task = self.host.start(ctrl.session)
        while ctrl.active is None:
            await asyncio.sleep(0)
        run = ctrl.active
        def closed_after_settled():
            self.assertTrue(task.done())
            self.assertNotIn(self.store.run(run)['status'], ('running', 'stopping'))
        ctrl.model.aclose.side_effect = closed_after_settled
        await self.host.aclose()
        await self.host.aclose()
        ctrl.context_manager.aclose.assert_awaited_once()
        ctrl.model.aclose.assert_awaited_once()
        with self.assertRaisesRegex(RuntimeError, 'closed'):
            self.host.start(ctrl.session)

    async def test_forced_cancel_is_joined_before_resources_close(self):
        started = asyncio.Event()
        settled = asyncio.Event()
        async def drain(input_id=None):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                settled.set()
        ctrl = SimpleNamespace(session='slow', drain=drain, stop=lambda: None,
                               model=SimpleNamespace(aclose=AsyncMock()), context_manager=None)
        self.host.register(ctrl)
        task = self.host.start(ctrl.session)
        await started.wait()
        await self.host.aclose(grace=0)
        self.assertTrue(task.cancelled())
        self.assertTrue(settled.is_set())
        ctrl.model.aclose.assert_awaited_once()

    async def test_errors_are_observable_not_silently_retried(self):
        ctrl = self.controller()
        ctrl.drain = AsyncMock(side_effect=OSError('storage unavailable'))
        with self.assertRaisesRegex(OSError, 'storage unavailable'):
            await self.host.start(ctrl.session)
        self.assertIn('storage unavailable', self.host.errors[ctrl.session])
        await self.host.start(ctrl.session, capture_errors=True)
        self.assertFalse(self.host.busy(ctrl.session))

    async def test_discard_rejects_busy_and_releases_both_resources(self):
        ctrl = self.controller([ModelReply(text='ok')], delay=0.1)
        ctrl.context_manager = SimpleNamespace(invalidate=AsyncMock(), aclose=AsyncMock())
        ctrl.send('work')
        task = self.host.start(ctrl.session)
        with self.assertRaisesRegex(RuntimeError, 'busy'):
            await self.host.discard(ctrl.session)
        with self.assertRaisesRegex(RuntimeError, 'registered'):
            self.host.register(ctrl)
        await task
        await self.host.discard(ctrl.session)
        self.assertNotIn(ctrl.session, self.host.controllers)
        self.assertNotIn(ctrl.session, self.host.tasks)
        ctrl.context_manager.aclose.assert_awaited_once()
        ctrl.model.aclose.assert_awaited_once()

    async def test_cancelled_close_waits_for_cleanup(self):
        ctrl = self.controller()
        entered, release = asyncio.Event(), asyncio.Event()
        async def close_model():
            entered.set()
            await release.wait()
        ctrl.model.aclose.side_effect = close_model
        closing = asyncio.create_task(self.host.aclose())
        await entered.wait()
        closing.cancel()
        await asyncio.sleep(0)
        self.assertFalse(closing.done())
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await closing
        ctrl.model.aclose.assert_awaited_once()
        self.assertEqual(self.host.controllers, {})

    async def test_drain_failure_is_reported_after_resources_close(self):
        ctrl = self.controller()
        ctrl.drain = AsyncMock(side_effect=OSError('drain failure'))
        with self.assertRaisesRegex(OSError, 'drain failure'):
            await self.host.start(ctrl.session)
        with self.assertRaises(ExceptionGroup) as caught:
            await self.host.aclose()
        self.assertIn('drain failure', str(caught.exception.exceptions[0]))
        ctrl.model.aclose.assert_awaited_once()

    async def test_cleanup_failure_does_not_skip_other_resources(self):
        first, second = self.controller(), self.controller()
        first.context_manager = SimpleNamespace(aclose=AsyncMock(side_effect=OSError('close failure')))
        with self.assertRaises(ExceptionGroup):
            await self.host.aclose()
        first.model.aclose.assert_awaited_once()
        second.model.aclose.assert_awaited_once()
