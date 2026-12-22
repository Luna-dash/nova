"""Phase 3 regressions: batched desktop_delegation snapshot telemetry and child live event forwarding."""
import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.delegation.service import WorkerProfile
from nova.delegation.tools import DelegationTools
from nova.desktop import DesktopBridge, event_notifications
from nova.store.sqlite import Store
from nova.tools.registry import Registry
from nova.tools.workspace import workspace_tools


class SubagentPhase3Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        (self.ws / 'a.txt').write_text('hello', encoding='utf-8')
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.ws)

    async def test_snapshot_includes_telemetry_and_event_notifications_forward_child_progress(self):
        started = asyncio.Event()
        release = asyncio.Event()

        def make_worker():
            async def gen(request):
                started.set()
                await release.wait()
                return ModelReply('child finished report', usage={'input_tokens': 120, 'output_tokens': 30, 'total_tokens': 150})
            return SimpleNamespace(generate=AsyncMock(side_effect=gen), aclose=AsyncMock())

        delegate = DelegationTools(self.store, WorkerProfile('readonly', 'fast-model'), make_worker, mode='auto')

        async def parent_gen(request):
            if parent.model.generate.await_count == 1:
                return ModelReply(calls=(ToolCall('c1', 'subagent_run', {
                    'task': 'Inspect file a.txt thoroughly',
                    'summary': '检查 a.txt',
                    'role': 'research',
                    'background': True,
                }),))
            if delegate.host and any(not t.done() for t in delegate.host.tasks.values()):
                return ModelReply(calls=(ToolCall('w1', 'subagent_wait', {}),))
            return ModelReply('parent done')

        args = SimpleNamespace(
            home=self.root / 'home', config_dir=self.root / 'cfg', workspace=self.ws, deny_path=[],
            max_steps=8, run_timeout=15, question_timeout=5, max_tokens=1024,
            enable_code_run=True, enable_file_writes=True, enable_web=False, enable_gui=False,
            approval_mode='trusted', cli_options=frozenset(),
        )
        bridge = DesktopBridge(self.store, args, demo=True)
        self.addAsyncCleanup(bridge.close)
        parent = Controller(
            self.store, self.session, SimpleNamespace(generate=AsyncMock(side_effect=parent_gen)),
            Registry(workspace_tools()), timeout=10, plugins=(delegate,),
        )
        bridge.host.register(parent)

        packets = []
        async def capture(packet):
            packets.append(packet)

        unsubscribe, watch = event_notifications(self.store, bridge, capture)
        watcher = asyncio.create_task(watch())
        try:
            parent.send('delegate research')
            bridge.host.start(self.session, capture_errors=True)
            await asyncio.wait_for(started.wait(), 3)

            # Mutate child live progress and verify watcher forwards an update for parent session.
            child_id = next(iter(delegate.host.controllers))
            child_ctrl = delegate.host.controllers[child_id]
            child_ctrl.live = {'run_id': child_ctrl.active, 'phase': 'tool', 'tool': 'file_read', 'text': 'reading a.txt'}
            child_ctrl.live_revision += 1

            snap_live = bridge.snapshot(self.session)['subagents']
            self.assertEqual(len(snap_live['children']), 1)
            c = snap_live['children'][0]
            self.assertEqual(c['summary'], '检查 a.txt')
            self.assertEqual(c['role'], 'research')
            self.assertEqual(c['mode'], 'readonly')
            self.assertEqual(c['model'], 'fast-model')
            self.assertEqual(c['attempts'], 1)
            self.assertEqual(c['steps'], 1)
            self.assertIsNotNone(c['elapsed_seconds'])
            self.assertEqual(c['live']['tool'], 'file_read')

            # Wait briefly for watcher cycle to notice child live revision & DB events.
            await asyncio.sleep(0.3)
            self.assertTrue(any(p['session'] == self.session for p in packets))

            release.set()
            await asyncio.wait_for(bridge.tasks[self.session], 5)
            snap_done = bridge.snapshot(self.session)['subagents']
            done_child = snap_done['children'][0]
            self.assertEqual(done_child['status'], 'completed')
            self.assertEqual(done_child['report'], 'child finished report')
            self.assertEqual(done_child['usage']['input_tokens'], 120)
            self.assertEqual(done_child['usage']['output_tokens'], 30)
            self.assertEqual(done_child['usage']['total_tokens'], 150)
        finally:
            unsubscribe()
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
