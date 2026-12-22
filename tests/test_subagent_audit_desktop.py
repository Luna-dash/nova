"""Independent audit Batch 3 regressions: default_subagent_model validation & explicit follow_main,
event_notifications live_only child streaming without sync storms, shared D2 session grants,
snapshot telemetry/origin_call_id/failure accuracy, and CodeGraph poll check gating."""
import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from model_fixture import write_config
from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.delegation.service import WorkerProfile
from nova.delegation.tools import DelegationTools
from nova.desktop import DesktopBridge, event_notifications
from nova.desktop_delegation import select as select_subagent, settings as delegation_settings
from nova.store.sqlite import Store
from nova.tools.registry import Registry
from nova.tools.workspace import workspace_tools


class SubagentAuditDesktopTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        (self.ws / 'a.txt').write_text('hello', encoding='utf-8')
        self.cfg_dir = write_config(self.root / 'cfg')
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.ws)

    def _bridge(self, **overrides):
        args = SimpleNamespace(
            home=self.root / 'home', config_dir=self.cfg_dir, workspace=self.ws, deny_path=[],
            max_steps=8, run_timeout=15, question_timeout=5, max_tokens=1024,
            enable_code_run=True, enable_file_writes=True, enable_web=False, enable_gui=False,
            approval_mode='trusted', cli_options=frozenset(),
            **overrides,
        )
        bridge = DesktopBridge(self.store, args, demo=True)
        self.addAsyncCleanup(bridge.close)
        return bridge

    async def test_default_subagent_model_validation_and_explicit_follow_main_override(self):
        bridge = self._bridge()
        # Reject non-string / nonexistent profile ids.
        with self.assertRaises(ValueError):
            await bridge.handle({'op': 'save_runtime_options', 'options': {'default_subagent_model': 123}})
        with self.assertRaises(ValueError):
            await bridge.handle({'op': 'save_runtime_options', 'options': {'default_subagent_model': 'nonexistent-profile'}})

        # Valid profile succeeds and appears as snapshot default_model for unconfigured sessions.
        saved = await bridge.handle({'op': 'save_runtime_options', 'options': {'default_subagent_model': 'main'}})
        self.assertEqual(saved['default_subagent_model'], 'main')
        snap1 = bridge.snapshot(self.session)['subagents']
        self.assertEqual(snap1['default_model'], 'main')
        self.assertFalse(snap1['follow_main'])

        # Explicitly selecting null ("跟随当前主模型") overrides global default_subagent_model!
        await select_subagent(bridge, self.session, None)
        cfg = delegation_settings(self.store, self.session)
        self.assertTrue(cfg['follow_main'])
        snap2 = bridge.snapshot(self.session)['subagents']
        self.assertTrue(snap2['follow_main'])
        self.assertIsNone(snap2['default_model'])

    async def test_event_notifications_emits_live_only_for_child_streaming_and_shares_session_grants(self):
        bridge = self._bridge()
        started = asyncio.Event()
        release = asyncio.Event()

        def make_worker():
            async def gen(request):
                started.set()
                await release.wait()
                return ModelReply('child report')
            return SimpleNamespace(generate=AsyncMock(side_effect=gen), aclose=AsyncMock())

        delegate = DelegationTools(self.store, WorkerProfile('readonly', 'fast-model'), make_worker, mode='auto')

        async def parent_gen(request):
            if parent.model.generate.await_count == 1:
                return ModelReply(calls=(ToolCall('c1', 'subagent_run', {
                    'task': 'Inspect file', 'summary': '检查文件', 'background': True,
                }),))
            if delegate.host and any(not t.done() for t in delegate.host.tasks.values()):
                return ModelReply(calls=(ToolCall('w1', 'subagent_wait', {}),))
            return ModelReply('parent done')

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
            parent.send('start')
            bridge.host.start(self.session, capture_errors=True)
            await asyncio.wait_for(started.wait(), 3)
            # Let initial DB events flush.
            await asyncio.sleep(0.35)
            packets.clear()

            child_id = next(iter(delegate.host.controllers))
            child_ctrl = delegate.host.controllers[child_id]
            # Verify shared _session_approval_grants object identity.
            self.assertIs(child_ctrl._session_approval_grants, parent._session_approval_grants)
            # Verify decided approval is filtered out of snapshot.
            child_ctrl.approval = {'id': 'ap1', 'decision': True, 'snapshot': {'tool': 'code_run'}}
            snap = bridge.snapshot(self.session)['subagents']
            self.assertIsNone(snap['children'][0]['approval'])
            self.assertTrue(snap['children'][0]['origin_call_id'])
            child_ctrl.approval = None

            # Trigger pure child streaming tick -> must emit live_only=True with subagent_live, NOT full event!
            child_ctrl.live = {'run_id': child_ctrl.active, 'phase': 'model', 'text': 'streaming chunk'}
            child_ctrl.live_revision += 1
            await asyncio.sleep(0.3)

            live_pkts = [p for p in packets if p.get('session') == self.session and p.get('live_only')]
            full_pkts = [p for p in packets if p.get('session') == self.session and not p.get('live_only')]
            self.assertTrue(live_pkts, packets)
            self.assertEqual(full_pkts, [])
            self.assertEqual(live_pkts[-1]['subagent_live'][child_id]['text'], 'streaming chunk')

            release.set()
            await asyncio.wait_for(bridge.tasks[self.session], 5)
        finally:
            unsubscribe()
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)

    async def test_snapshot_handles_naive_timestamps_unended_runs_and_codegraph_poll_check_gate(self):
        bridge = self._bridge(enable_codegraph_plugin=True)
        # Verify project_codegraph_status does NOT call enter() unless check=True.
        with patch.object(bridge.codegraph, 'enter') as spy_enter:
            await bridge.handle({'op': 'project_codegraph_status', 'session': self.session})
            spy_enter.assert_not_called()
            await bridge.handle({'op': 'project_codegraph_status', 'session': self.session, 'check': True})
            spy_enter.assert_called_once_with(self.session)

        # Create a delegation with a naive timestamp and no run_ended event -> snapshot must not crash or tick!
        self.store.enqueue(self.session, 'root')
        parent_run = self.store.claim(self.session)
        step = self.store.start_step(parent_run, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('c1', 'subagent_run', {'task': 'old task'}),)), {})
        call_id = self.store.calls(parent_run)[-1]['id']
        self.store.dispatch(call_id, may_have_effect=True)
        from nova.delegation.service import DelegationService, READ_TOOLS
        svc = DelegationService(self.store, [WorkerProfile('readonly', 'm1')],
                                parent_tools=lambda _: READ_TOOLS, budget_scope=lambda r: 'b:' + r)
        rec = svc.create(origin_run_id=parent_run, origin_call_id=call_id, profile='readonly', task='old task')
        child_run = self.store.claim_next(rec['child_session_id'], managed_root=parent_run).run_id
        # Inject naive ISO timestamp & no run_ended event.
        self.store.db.execute("UPDATE runs SET created_at='2026-01-01T00:00:00', status='waiting_approval' WHERE id=?", (child_run,))
        snap = bridge.snapshot(self.session)['subagents']
        self.assertEqual(len(snap['children']), 1)
        self.assertEqual(snap['children'][0]['status'], 'interrupted')
        self.assertIsNone(snap['children'][0]['elapsed_seconds'])
