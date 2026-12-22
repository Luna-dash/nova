"""Phase 2 regressions: 4-tool surface, foreground parallel sync, original-context resume, follow-main-model defaults."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from model_fixture import data, write_config
from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.delegation.service import WorkerProfile
from nova.delegation.tools import DelegationTools, configured_delegation
from nova.desktop import DesktopBridge
from nova.model.fake import FakeModel
from nova.runtime import make_model
from nova.store.sqlite import Store
from nova.tools.registry import Registry
from nova.tools.workspace import workspace_tools


class SubagentPhase2Tests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        (self.ws / 'alpha.txt').write_text('alpha fact: 42', encoding='utf-8')
        (self.ws / 'beta.txt').write_text('beta fact: 99', encoding='utf-8')
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.ws)

    async def test_foreground_parallel_subagent_run_returns_direct_reports_in_one_turn(self):
        both_started = asyncio.Event()
        entered = 0

        def make_worker():
            async def gen(request):
                nonlocal entered
                entered += 1
                if entered >= 2:
                    both_started.set()
                await asyncio.wait_for(both_started.wait(), 3)
                task_text = json.dumps(request.messages, ensure_ascii=False)
                if 'alpha' in task_text:
                    return ModelReply('ALPHA-RESULT: 42')
                return ModelReply('BETA-RESULT: 99')
            return SimpleNamespace(generate=AsyncMock(side_effect=gen), aclose=AsyncMock())

        bridge = DelegationTools(self.store, WorkerProfile('readonly', 'm1'), make_worker, mode='auto')
        parent_requests = []

        async def parent_gen(request):
            parent_requests.append(request)
            if len(parent_requests) == 1:
                return ModelReply(calls=(
                    ToolCall('c1', 'subagent_run', {'task': 'inspect alpha', 'role': 'research', 'summary': '查 alpha'}),
                    ToolCall('c2', 'subagent_run', {'task': 'inspect beta', 'role': 'research', 'summary': '查 beta'}),
                ))
            return ModelReply('Synthesized alpha=42 and beta=99')

        parent = Controller(
            self.store, self.session, SimpleNamespace(generate=AsyncMock(side_effect=parent_gen)),
            Registry(workspace_tools()), timeout=10, plugins=(bridge,),
        )
        parent.send('investigate both in parallel')
        await asyncio.wait_for(parent.drain(), 8)

        # Only 2 parent model turns total (fan-out + synthesize): zero wait/report round-trips.
        self.assertEqual(len(parent_requests), 2)
        self.assertEqual(self.store.run(parent.last_run)['status'], 'completed')
        tool_msgs = [m['content']['result'] for m in parent_requests[1].messages if m.get('role') == 'tool']
        self.assertEqual(len(tool_msgs), 2)
        reports = sorted(r['report'] for r in tool_msgs)
        self.assertEqual(reports, ['ALPHA-RESULT: 42', 'BETA-RESULT: 99'])
        # Foreground direct return does not duplicate results into mailbox.
        result_envelopes = self.store.db.execute(
            "SELECT COUNT(*) FROM mailbox_envelopes WHERE kind='result'"
        ).fetchone()[0]
        self.assertEqual(result_envelopes, 0)

    async def test_original_context_resume_via_subagent_send_preserves_history_and_refreshes_evidence(self):
        worker_requests = []

        def make_worker():
            async def gen(request):
                worker_requests.append(request)
                n = len(worker_requests)
                if n == 1:
                    return ModelReply(calls=(ToolCall('r1', 'file_read', {'path': 'alpha.txt'}),))
                if n == 2:
                    return ModelReply('First pass: alpha is 42')
                if n == 3:
                    # Resumed turn MUST see Attempt 1 history AND read beta.txt.
                    history_blob = json.dumps(request.messages, ensure_ascii=False)
                    self.assertIn('alpha fact: 42', history_blob)
                    self.assertIn('First pass: alpha is 42', history_blob)
                    return ModelReply(calls=(ToolCall('r2', 'file_read', {'path': 'beta.txt'}),))
                return ModelReply('Second pass: alpha=42 and beta=99')
            return SimpleNamespace(generate=AsyncMock(side_effect=gen), aclose=AsyncMock())

        bridge = DelegationTools(self.store, WorkerProfile('readonly', 'm1'), make_worker, mode='auto')
        parent_requests = []
        captured_id = {}

        async def parent_gen(request):
            parent_requests.append(request)
            step = len(parent_requests)
            if step == 1:
                return ModelReply(calls=(ToolCall('launch', 'subagent_run', {
                    'task': 'Read alpha.txt', 'role': 'research', 'summary': '读 alpha',
                }),))
            if step == 2:
                tool_res = next(m['content']['result'] for m in reversed(request.messages) if m.get('role') == 'tool')
                captured_id['id'] = tool_res['delegation_id']
                self.assertEqual(tool_res['report'], 'First pass: alpha is 42')
                self.assertEqual(tool_res['attempts'], 1)
                # Populate evidence snapshot before resume to verify cache invalidation.
                return ModelReply(calls=(ToolCall('ev1', 'subagent_wait', {
                    'delegation_id': captured_id['id'], 'view': 'evidence',
                }),))
            if step == 3:
                return ModelReply(calls=(ToolCall('resume', 'subagent_send', {
                    'delegation_id': captured_id['id'], 'text': 'Now also read beta.txt and combine both',
                }),))
            if step == 4:
                tool_res = next(m['content']['result'] for m in reversed(request.messages) if m.get('role') == 'tool')
                self.assertTrue(tool_res['resumed'])
                self.assertEqual(tool_res['attempts'], 2)
                self.assertEqual(tool_res['report'], 'Second pass: alpha=42 and beta=99')
                return ModelReply(calls=(ToolCall('ev2', 'subagent_wait', {
                    'delegation_id': captured_id['id'], 'view': 'evidence',
                }),))
            return ModelReply('All done')

        parent = Controller(
            self.store, self.session, SimpleNamespace(generate=AsyncMock(side_effect=parent_gen)),
            Registry(workspace_tools()), timeout=10, plugins=(bridge,),
        )
        parent.send('read alpha then follow up on beta')
        await asyncio.wait_for(parent.drain(), 8)

        self.assertEqual(self.store.run(parent.last_run)['status'], 'completed')
        self.assertEqual(len(self.store.delegation_attempts(captured_id['id'])), 2)
        ev2 = next(m['content']['result'] for m in reversed(parent_requests[-1].messages) if m.get('role') == 'tool')
        evidence_items = json.loads(ev2['text'])
        self.assertEqual([item['args']['path'] for item in evidence_items], ['alpha.txt', 'beta.txt'])
        # After parent run closes, delegation is closed and cannot be resumed.
        with self.assertRaisesRegex(ValueError, 'closed'):
            self.store.enqueue_delegation_resume(captured_id['id'], parent.last_run, 'too late', dedup_key='late')

    async def test_foreground_question_interrupts_cleanly_and_subagent_send_answers(self):
        def make_worker():
            replies = iter([
                ModelReply(calls=(ToolCall('q1', 'ask_user', {'question': 'Which file?', 'candidates': ['alpha.txt', 'beta.txt']}),)),
                ModelReply('Answered with alpha.txt'),
            ])
            return SimpleNamespace(generate=AsyncMock(side_effect=lambda _req: next(replies)), aclose=AsyncMock())

        bridge = DelegationTools(self.store, WorkerProfile('readonly', 'm1'), make_worker, mode='auto')
        parent_requests = []

        async def parent_gen(request):
            parent_requests.append(request)
            step = len(parent_requests)
            if step == 1:
                return ModelReply(calls=(ToolCall('launch', 'subagent_run', {'task': 'inspect chosen file'}),))
            if step == 2:
                tool_res = next(m['content']['result'] for m in reversed(request.messages) if m.get('role') == 'tool')
                self.assertTrue(tool_res['interrupted'])
                self.assertEqual(tool_res['reason'], 'awaiting_answer')
                q = tool_res['questions'][0]
                return ModelReply(calls=(ToolCall('ans', 'subagent_send', {
                    'delegation_id': tool_res['delegation_id'],
                    'envelope_id': q['envelope_id'],
                    'option_id': q['options'][0]['id'],
                }),))
            if step == 3:
                return ModelReply(calls=(ToolCall('w', 'subagent_wait', {}),))
            return ModelReply('Completed after answering')

        parent = Controller(
            self.store, self.session, SimpleNamespace(generate=AsyncMock(side_effect=parent_gen)),
            Registry(workspace_tools()), timeout=10, plugins=(bridge,),
        )
        parent.send('ask and answer')
        await asyncio.wait_for(parent.drain(), 8)
        self.assertEqual(self.store.run(parent.last_run)['status'], 'completed')
        wait_res = next(m['content']['result'] for m in reversed(parent_requests[-1].messages) if m.get('role') == 'tool')
        self.assertEqual(wait_res['workers'][0]['report_preview'], 'Answered with alpha.txt')

    async def test_follow_main_model_for_cli_and_desktop_runtime_options(self):
        cfg = write_config(self.root / 'cfg', data())
        model = make_model(SimpleNamespace(config_dir=cfg, cli_options=frozenset()))
        self.addAsyncCleanup(model.aclose)

        # CLI: --subagent-mode auto without --subagent-model follows main_spec.
        cli_bridge = configured_delegation(
            SimpleNamespace(config_dir=cfg, subagent_mode='auto', subagent_model=None),
            self.store, main_spec=model.spec,
        )
        self.assertIsNotNone(cli_bridge)
        self.assertEqual(cli_bridge.profile.model_profile, model.spec.profile_id)
        self.assertEqual(cli_bridge.limits['max_workers'], 3)
        self.assertEqual(cli_bridge.limits['max_requests'], 4)

        # Desktop: global default_subagent_mode & subagent_host_execute persist & hot-sync.
        args = SimpleNamespace(
            home=self.root / 'home', config_dir=cfg, workspace=self.ws, deny_path=[],
            max_steps=8, run_timeout=15, question_timeout=5, max_tokens=1024,
            enable_code_run=True, enable_file_writes=True, enable_web=False, enable_gui=False,
            approval_mode='trusted', cli_options=frozenset(),
        )
        bridge = DesktopBridge(self.store, args, demo=False)
        self.addAsyncCleanup(bridge.close)
        opts = await bridge.handle({'op': 'runtime_options'})
        self.assertEqual(opts['default_subagent_mode'], 'auto')
        self.assertIsNone(opts['default_subagent_model'])
        self.assertTrue(opts['subagent_host_execute'])

        saved = await bridge.handle({
            'op': 'save_runtime_options',
            'options': {'default_subagent_mode': 'off', 'subagent_host_execute': False},
        })
        self.assertEqual(saved['default_subagent_mode'], 'off')
        self.assertFalse(saved['subagent_host_execute'])
        snap = await bridge.handle({'op': 'snapshot', 'session': self.session})
        self.assertEqual(snap['subagents']['mode'], 'off')
        saved_on = await bridge.handle({
            'op': 'save_runtime_options',
            'options': {'default_subagent_mode': 'auto'},
        })
        self.assertEqual(saved_on['default_subagent_mode'], 'auto')
        snap = await bridge.handle({'op': 'snapshot', 'session': self.session})
        self.assertEqual(snap['subagents']['mode'], 'auto')
        self.assertTrue(snap['subagents']['follow_main'])
        self.assertIsNone(snap['subagents']['selection'])
        # FakeModel smoke check: default spec resolves to main model when model=None.
        resolved = bridge._resolve_default_subagent_spec(SimpleNamespace(spec=model.spec))
        self.assertEqual(resolved.profile_id, model.spec.profile_id)
        self.assertIsInstance(FakeModel([]), FakeModel)
