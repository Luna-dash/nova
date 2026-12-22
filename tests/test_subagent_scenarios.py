"""Tests for configurable subagent scenarios, pure 2-base roles, prompt isolation, and desktop RPCs."""
import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.delegation.service import DelegationService, READ_TOOLS, WorkerProfile
from nova.delegation.tools import DelegationTools, delegation_for_spec
from nova.desktop import DesktopBridge
from nova.model.fake import FakeModel
from nova.model.profiles import load_model_config
from nova.model.resolve import resolve_model
from nova.runtime import make_controller
from nova.store.sqlite import Store
from nova.subagent_scenarios import (
    DEFAULT_SCENARIOS,
    default_scenarios,
    load_scenarios,
    read_scenarios_state,
    reset_scenarios,
    save_scenarios,
    validate_scenarios,
)
from nova.tools.registry import Registry

from model_fixture import data as fixture_config_data, write_config


class SubagentScenariosTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        (self.ws / 'doc.txt').write_text('sample content\n', encoding='utf-8')
        self.cfg = write_config(self.root / 'config', fixture_config_data())
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(self.ws)

    def _dispatch_run_call(self, run_id, args):
        step = self.store.start_step(run_id, {})
        self.store.commit_reply(step, ModelReply(calls=(ToolCall('c1', 'subagent_run', args),)), {})
        call_id = self.store.calls(run_id)[-1]['id']
        self.store.dispatch(call_id, may_have_effect=True)
        return call_id

    def test_validation_and_persistence_roundtrip(self):
        state = read_scenarios_state(self.cfg)
        self.assertFalse(state['customized'])
        self.assertEqual(len(state['scenarios']), len(DEFAULT_SCENARIOS))
        self.assertEqual([s['id'] for s in state['scenarios']],
                         ['codebase_recon', 'web_research', 'independent_review', 'scoped_delivery'])

        custom = default_scenarios()
        custom.append({
            'id': 'sql_audit',
            'name': 'SQL 审计',
            'base': 'research',
            'enabled': True,
            'when': '需要审查数据库查询和索引瓶颈时使用',
            'prompt': '只读核查 SQL 语句、索引与执行计划，列出风险项与优化建议。',
            'model': 'main',
        })
        saved = save_scenarios(self.cfg, custom, available_models=('main',))
        self.assertTrue(saved['customized'])
        self.assertEqual(len(saved['scenarios']), 5)
        self.assertEqual(load_scenarios(self.cfg)[-1]['id'], 'sql_audit')
        self.assertEqual(load_scenarios(self.cfg)[-1]['model'], 'main')

        # Validation guards
        with self.assertRaisesRegex(ValueError, 'base must be research or general'):
            validate_scenarios([{
                'id': 'bad', 'name': 'Bad', 'base': 'worker', 'enabled': True,
                'when': 'never', 'prompt': '', 'model': None,
            }])
        with self.assertRaisesRegex(ValueError, 'Duplicate scenario id'):
            validate_scenarios([
                {'id': 'dup', 'name': 'A', 'base': 'research', 'enabled': True, 'when': 'w1', 'prompt': ''},
                {'id': 'dup', 'name': 'B', 'base': 'general', 'enabled': True, 'when': 'w2', 'prompt': ''},
            ])
        with self.assertRaisesRegex(ValueError, 'unknown model profile'):
            validate_scenarios([{
                'id': 'm1', 'name': 'M', 'base': 'research', 'enabled': True,
                'when': 'w', 'prompt': '', 'model': 'ghost',
            }], available_models=('main',))
        with self.assertRaisesRegex(ValueError, 'At most 12'):
            validate_scenarios([
                {'id': f's{i}', 'name': f'S{i}', 'base': 'research', 'enabled': True, 'when': 'w', 'prompt': ''}
                for i in range(13)
            ])

        # Reset restores defaults
        reset = reset_scenarios(self.cfg)
        self.assertFalse(reset['customized'])
        self.assertEqual(len(reset['scenarios']), len(DEFAULT_SCENARIOS))

    async def test_prompt_layering_keeps_blocks0_clean_and_isolates_scenario_prompt_to_child(self):
        unique_when = 'WHEN_MARKER_AUDIT_8841'
        unique_prompt = 'SECRET_CHILD_METHOD_9927'
        scenarios = [
            {
                'id': 'custom_review',
                'name': '定制审校',
                'base': 'research',
                'enabled': True,
                'when': unique_when,
                'prompt': unique_prompt,
                'model': None,
            },
            {
                'id': 'disabled_one',
                'name': '已停用场景',
                'base': 'research',
                'enabled': False,
                'when': 'DISABLED_WHEN_MARKER_0000',
                'prompt': 'DISABLED_PROMPT_0000',
                'model': None,
            },
        ]
        child_requests = []

        def make_child():
            async def gen(req):
                child_requests.append(req)
                return ModelReply('audit done')
            return SimpleNamespace(generate=AsyncMock(side_effect=gen), aclose=AsyncMock())

        bridge = DelegationTools(
            self.store, WorkerProfile('readonly', 'm1'), make_child,
            mode='auto', scenarios=scenarios,
        )
        parent_model = FakeModel([
            ModelReply(calls=(ToolCall('c1', 'subagent_run', {
                'task': 'Check doc.txt for issues',
                'scenario': 'custom_review',
                'summary': '审校文档',
            }),)),
            ModelReply('all good'),
        ])
        parent_model.spec = SimpleNamespace(
            context_window=128000, context_safety=2048, output_reserve=4096,
            vision=False, protocol='oai_chat', max_tokens=4096,
        )
        args = SimpleNamespace(
            home=self.root / 'home', config_dir=self.cfg, workspace=self.ws,
            deny_path=[], max_steps=6, run_timeout=15, question_timeout=5, max_tokens=1024,
            enable_code_run=True, enable_file_writes=True, enable_web=False, enable_gui=False,
            enable_codegraph=False, approval_mode='trusted', subagent_host_execute=True,
        )
        ctrl = make_controller(self.store, self.session, parent_model, args, delegation=bridge)
        try:
            frame = ctrl.request_frame()
            sys_content = frame.prefix.prepend([])[0]['content']
            blocks = sys_content['blocks']
            # Cross-session static cache block[0] contains ZERO scenario text.
            self.assertNotIn(unique_when, blocks[0])
            self.assertNotIn(unique_prompt, blocks[0])
            # Session block[1] carries ONLY the short `when` trigger line of enabled scenarios, NEVER child prompt.
            self.assertIn(unique_when, blocks[1])
            self.assertNotIn(unique_prompt, blocks[1])
            self.assertNotIn('DISABLED_WHEN_MARKER_0000', blocks[1])

            run_tool = next(t for t in frame.tools if t['name'] == 'subagent_run')
            self.assertEqual(run_tool['parameters']['properties']['scenario']['enum'], ['custom_review'])
            self.assertEqual(run_tool['parameters']['properties']['role']['enum'], ['research', 'general'])

            ctrl.send('please review doc')
            await asyncio.wait_for(ctrl.drain(), 8)

            # Child receives frozen scenario prompt in system blocks[1] and per-task focus + directory_context
            # in user-role worker_context so parallel siblings share identical blocks[1] KV-cache prefixes.
            self.assertEqual(len(child_requests), 1)
            child_sys = child_requests[0].messages[0]['content']['text']
            self.assertIn(unique_prompt, child_sys)
            self.assertNotIn('审校文档', child_sys)
            worker_ctx_msgs = [
                m['content']['worker_context'] for m in child_requests[0].messages[1:]
                if m.get('role') == 'user' and isinstance(m.get('content'), dict) and 'worker_context' in m['content']
            ]
            self.assertEqual(len(worker_ctx_msgs), 1)
            self.assertEqual(worker_ctx_msgs[0]['focus'], '审校文档')
            self.assertIn('directory_context', worker_ctx_msgs[0])
            child_tool_names = {t['name'] for t in child_requests[0].tools}
            self.assertNotIn('file_write', child_tool_names)
            self.assertNotIn('code_run', child_tool_names)
        finally:
            await ctrl.context_manager.aclose()

    def test_scenario_base_mismatch_and_disabled_scenario_are_rejected(self):
        self.store.enqueue(self.session, 'root')
        run_id = self.store.claim(self.session)
        scenarios = [
            {
                'id': 'review_only', 'name': '审校', 'base': 'research', 'enabled': True,
                'when': '核查时用', 'prompt': '只读核查', 'model': None,
            },
            {
                'id': 'paused_sc', 'name': '暂停', 'base': 'research', 'enabled': False,
                'when': '暂停', 'prompt': '停用', 'model': None,
            },
        ]
        service = DelegationService(
            self.store, [WorkerProfile('readonly', 'm1')],
            parent_tools=lambda _: READ_TOOLS | {'file_write', 'file_patch', 'code_run'},
            budget_scope=lambda r: 'b:' + r,
            allow_execution=True,
            scenarios=scenarios,
        )
        # Attempt to escalate a research scenario by pairing it with role=general
        bad_args = {'task': 'edit', 'scenario': 'review_only', 'role': 'general'}
        c1 = self._dispatch_run_call(run_id, bad_args)
        with self.assertRaisesRegex(ValueError, 'requires role=research'):
            service.create(origin_run_id=run_id, origin_call_id=c1, profile='readonly', **bad_args)
        self.store.result(c1, 'failed', 'none', {'error': 'rejected'})

        # Disabled scenario rejected
        dis_args = {'task': 'run paused', 'scenario': 'paused_sc'}
        c2 = self._dispatch_run_call(run_id, dis_args)
        with self.assertRaisesRegex(ValueError, 'Unknown or disabled subagent scenario'):
            service.create(origin_run_id=run_id, origin_call_id=c2, profile='readonly', **dis_args)

    def test_per_scenario_model_profile_registers_without_network(self):
        cfg_data = fixture_config_data()
        cfg_data['models']['fast'] = dict(cfg_data['models']['main'], model_id='fast-test-model')
        cfg_dir = write_config(self.root / 'cfg-multi', cfg_data)
        custom = default_scenarios()
        custom[0]['model'] = 'fast'
        save_scenarios(cfg_dir, custom, available_models=('main', 'fast'))

        spec = resolve_model(load_model_config(cfg_dir), profile_id='main')
        bridge = delegation_for_spec(self.store, spec, config_dir=cfg_dir)
        self.assertIn('scenario:fast', bridge.service.profiles)
        self.assertEqual(bridge.service.profiles['scenario:fast'].model_profile, 'fast')
        pid, _ = bridge._profile_for_scenario('codebase_recon')
        self.assertEqual(pid, 'scenario:fast')
        pid_default, _ = bridge._profile_for_scenario('web_research')
        self.assertEqual(pid_default, 'default')

    async def test_desktop_rpc_roundtrip_and_snapshot_projection(self):
        args = SimpleNamespace(
            home=self.root / 'home', config_dir=self.cfg, workspace=self.ws, deny_path=[],
            max_steps=8, run_timeout=15, question_timeout=5, max_tokens=1024,
            enable_code_run=True, enable_file_writes=True, enable_web=False, enable_gui=False,
            approval_mode='trusted', cli_options=frozenset(),
        )
        bridge = DesktopBridge(self.store, args, demo=False)
        self.addAsyncCleanup(bridge.close)

        initial = await bridge.handle({'op': 'subagent_scenarios'})
        self.assertFalse(initial['customized'])
        self.assertEqual(len(initial['scenarios']), 4)

        # Register an idle controller to verify save_subagent_scenarios discards idle controllers.
        idle_model = SimpleNamespace(aclose=AsyncMock())
        idle_ctrl = Controller(self.store, self.session, idle_model, Registry())
        bridge.host.register(idle_ctrl)

        edited = list(initial['scenarios'])
        edited[0] = {**edited[0], 'name': '仓库速查', 'enabled': False}
        saved = await bridge.handle({'op': 'save_subagent_scenarios', 'scenarios': edited})
        self.assertTrue(saved['customized'])
        self.assertEqual(saved['scenarios'][0]['name'], '仓库速查')
        self.assertFalse(saved['scenarios'][0]['enabled'])
        idle_model.aclose.assert_awaited_once()
        self.assertNotIn(self.session, bridge.controllers)

        # Create a delegation with a scenario and verify desktop snapshot projects scenario id + name.
        self.store.enqueue(self.session, 'root')
        run_id = self.store.claim(self.session)
        call_args = {'task': 'review changes', 'scenario': 'independent_review', 'summary': '审校变更'}
        call_id = self._dispatch_run_call(run_id, call_args)
        svc = DelegationService(
            self.store, [WorkerProfile('readonly', 'main')],
            parent_tools=lambda _: READ_TOOLS,
            budget_scope=lambda r: 'b:' + r,
            scenarios=saved['scenarios'],
        )
        svc.create(origin_run_id=run_id, origin_call_id=call_id, profile='readonly',
                   task=call_args['task'], scenario=call_args['scenario'])
        snap = await bridge.handle({'op': 'snapshot', 'session': self.session})
        self.assertEqual(snap['subagents']['mode'], 'auto')
        child = snap['subagents']['children'][0]
        self.assertEqual(child['role'], 'research')
        self.assertEqual(child['scenario'], 'independent_review')
        self.assertEqual(child['scenario_name'], '独立审校验收')

        # Reset RPC restores defaults
        reset = await bridge.handle({'op': 'reset_subagent_scenarios'})
        self.assertFalse(reset['customized'])
        self.assertTrue(reset['scenarios'][0]['enabled'])
