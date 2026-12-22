"""Follow-up polish tests: subagent summary/prompt/profile, web/GUI/list microcompact, oai_chat cache key, recovery watermark."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from model_fixture import data, write_config
from nova.app import build_parser
from nova.config import parse_args
from nova.context.microcompact import microcompact_prior_runs
from nova.core.errors import ModelError
from nova.core.types import ModelReply, ModelRequest, ToolCall
from nova.desktop_recovery import recovery_status
from nova.model.fake import FakeModel
from nova.model.oai_chat import OAIChatConfig, OAIChatModel
from nova.model.oai_responses import OAIResponsesConfig, OAIResponsesModel
from nova.runtime import make_controller, worker_context_factory
from nova.store.sqlite import Store


class _CaptureChatClient:
    def __init__(self, base_url='https://api.openai.com/v1'):
        self.base_url = base_url
        self.captured = []
        self.chat = SimpleNamespace(completions=self)

    async def create(self, **options):
        self.captured.append(options)
        raise RuntimeError('stop after capture')


class _CaptureResponsesClient:
    def __init__(self, base_url='https://api.openai.com/v1'):
        self.base_url = base_url
        self.captured = []
        self.responses = self

    async def create(self, **options):
        self.captured.append(options)
        raise RuntimeError('stop after capture')


class ContextPolishTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = self.root / 'workspace'
        self.ws.mkdir()
        (self.ws / 'README.md').write_text('# demo\n', encoding='utf-8')
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(str(self.ws))

    def _dummy_model(self, replies=()):
        model = FakeModel(list(replies))
        model.spec = SimpleNamespace(
            context_window=128000, context_safety=2048, output_reserve=4096,
            vision=True, protocol='oai_chat', max_tokens=4096,
        )
        return model

    async def test_subagent_run_accepts_summary_and_child_prompt_omits_update_steps(self):
        from nova.delegation.service import WorkerProfile
        from nova.delegation.tools import DelegationTools

        cfg_dir = write_config(self.root / 'config', data())
        child_prompts = []

        def child_model_factory():
            async def _reply(req):
                child_prompts.append(req.messages[0]['content']['text'])
                return ModelReply(text='child done', calls=())

            m = FakeModel([])
            m.generate = _reply
            m.spec = self._dummy_model().spec
            return m

        profile = WorkerProfile(id='readonly', model_profile='main')
        args = SimpleNamespace(
            home=self.root / 'home',
            config_dir=cfg_dir,
            workspace=self.ws,
            deny_path=[],
            max_steps=8,
            run_timeout=15,
            question_timeout=10,
            max_tokens=1024,
            enable_code_run=True,
            enable_file_writes=True,
            enable_web=False,
            approval_mode='auto',
        )
        parent_model = self._dummy_model([
            ModelReply(text='', calls=(
                ToolCall('c_sub', 'subagent_run', {
                    'task': 'Read README.md and confirm',
                    'summary': '核查 README 内容',
                }),
            )),
            ModelReply(text='parent done', calls=()),
        ])
        delegation = DelegationTools(
            self.store, profile, child_model_factory,
            context_factory=worker_context_factory(self.store, parent_model, args),
            model_spec=parent_model.spec,
            mode='auto',
            config_dir=cfg_dir,
        )
        ctrl = make_controller(self.store, self.session, parent_model, args, delegation=delegation)
        try:
            self.store.enqueue(self.session, '派一个子代理看下 README')
            await ctrl.drain()
            call = self.store.db.execute(
                "SELECT state, result_json FROM calls WHERE provider_call_id='c_sub'"
            ).fetchone()
            self.assertEqual(call['state'], 'succeeded', call['result_json'])
            self.assertTrue(child_prompts, 'expected child subagent to run at least one request')
            self.assertNotIn('update_steps', child_prompts[0])
        finally:
            await ctrl.context_manager.aclose()

        # Subagents must NOT be artificially shrunk; they follow global baseline (80k)
        # or their own worker model's opt-in context_trigger.
        child_session = self.store.create_session(str(self.ws))
        factory = worker_context_factory(self.store, parent_model, args)
        child_cm = factory(child_session, self._dummy_model(), parent_model.spec)
        try:
            self.assertEqual(child_cm.budget.trigger, 80000)
            self.assertEqual(child_cm.budget.target, 16000)
            self.assertEqual(child_cm.budget.prepare, 60000)
        finally:
            await child_cm.aclose()

        # Worker with a cheap/extended model opt-in context_trigger uses its own extended trigger.
        extended_spec = SimpleNamespace(
            context_window=256000, context_safety=2048, output_reserve=4096,
            vision=False, protocol='oai_chat', max_tokens=4096, context_trigger=160000,
        )
        child_cm_ext = factory(child_session, self._dummy_model(), extended_spec)
        try:
            self.assertEqual(child_cm_ext.budget.trigger, 160000)
            self.assertEqual(child_cm_ext.budget.target, 24000)
            self.assertEqual(child_cm_ext.budget_diagnostic['trigger_source'], 'model')
        finally:
            await child_cm_ext.aclose()

    def test_microcompact_covers_web_gui_and_list_files_prior_runs(self):
        rows = [
            {'id': 'a1', 'run_id': 'r1', 'seq': 1, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'c_fetch', 'name': 'web_fetch', 'args': {'url': 'https://example.com/doc'}},
                {'id': 'c_search', 'name': 'web_search', 'args': {'query': 'nova context'}},
                {'id': 'c_map', 'name': 'web_map', 'args': {'url': 'https://example.com'}},
                {'id': 'c_uia', 'name': 'gui_uia_snapshot', 'args': {'hwnd': 1234}},
                {'id': 'c_ocr', 'name': 'gui_ocr', 'args': {'hwnd': 1234}},
                {'id': 'c_list', 'name': 'list_files', 'args': {'path': '.'}},
            ]}}},
            {'id': 't1', 'run_id': 'r1', 'seq': 2, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_fetch', 'state': 'succeeded',
                'result': {'status': 'success', 'url': 'https://example.com/doc', 'title': 'Doc',
                           'content': 'A' * 5000, 'attempts': [{'provider': 'direct_http', 'ok': True}]},
            }}},
            {'id': 't2', 'run_id': 'r1', 'seq': 3, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_search', 'state': 'succeeded',
                'result': {'status': 'success', 'query': 'nova context',
                           'results': [{'title': f'Hit {i}', 'url': f'https://e.org/{i}', 'content': 'B' * 500} for i in range(10)],
                           'attempts': [{'provider': 'tavily', 'ok': True}]},
            }}},
            {'id': 't3', 'run_id': 'r1', 'seq': 4, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_map', 'state': 'succeeded',
                'result': {'status': 'success', 'url': 'https://example.com',
                           'links': [f'https://example.com/page/{i:03d}/long-slug-segment' for i in range(100)],
                           'attempts': [{'provider': 'firecrawl', 'ok': True}]},
            }}},
            {'id': 't4', 'run_id': 'r1', 'seq': 5, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_uia', 'state': 'succeeded',
                'result': {'snapshot_id': 's1', 'hwnd': 1234, 'title': 'App',
                           'tree': '\n'.join(f'[{i}] Button "Item {i}"' for i in range(200))},
            }}},
            {'id': 't5', 'run_id': 'r1', 'seq': 6, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_ocr', 'state': 'succeeded',
                'result': {'hwnd': 1234, 'text': '中文识别结果 ' * 600,
                           'details': [{'text': f'line {i}', 'score': 0.99} for i in range(80)]},
            }}},
            {'id': 't6', 'run_id': 'r1', 'seq': 7, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_list', 'state': 'succeeded',
                'result': {'entries': [{'path': f'src/pkg/module_{i:03d}.py', 'type': 'file'} for i in range(150)],
                           'truncated': False, 'scanned': 150},
            }}},
            {'id': 'u2', 'run_id': 'r2', 'seq': 8, 'message': {'role': 'user', 'content': 'next'}},
        ]

        compacted, pruned = microcompact_prior_runs(rows, active_run='r2')
        self.assertEqual(pruned, 6)
        by_call = {
            r['message']['content']['call_id']: r['message']['content']['result']
            for r in compacted if r['message']['role'] == 'tool'
        }
        self.assertTrue(by_call['c_fetch']['microcompacted'])
        self.assertNotIn('content', by_call['c_fetch'])
        self.assertNotIn('attempts', by_call['c_fetch'])
        self.assertIn('web_fetch', by_call['c_fetch']['re_read_hint'])

        self.assertTrue(by_call['c_search']['microcompacted'])
        self.assertNotIn('results', by_call['c_search'])
        self.assertEqual(by_call['c_search']['result_count'], 10)
        self.assertEqual(len(by_call['c_search']['results_preview']), 6)

        self.assertTrue(by_call['c_map']['microcompacted'])
        self.assertNotIn('links', by_call['c_map'])
        self.assertEqual(by_call['c_map']['count'], 100)

        self.assertTrue(by_call['c_uia']['microcompacted'])
        self.assertNotIn('tree', by_call['c_uia'])
        self.assertIn('1234', by_call['c_uia']['re_read_hint'])

        self.assertTrue(by_call['c_ocr']['microcompacted'])
        self.assertNotIn('text', by_call['c_ocr'])
        self.assertNotIn('details', by_call['c_ocr'])

        self.assertTrue(by_call['c_list']['microcompacted'])
        self.assertNotIn('entries', by_call['c_list'])
        self.assertEqual(by_call['c_list']['entry_count'], 150)

        # Active run results remain completely untouched
        unchanged, pruned_active = microcompact_prior_runs(rows, active_run='r1')
        self.assertEqual(pruned_active, 0)
        self.assertEqual(unchanged, rows)

    async def test_oai_chat_and_responses_prompt_cache_key_gating(self):
        # 1. Official api.openai.com Chat Completions sends prompt_cache_key automatically
        official = _CaptureChatClient('https://api.openai.com/v1')
        model_official = OAIChatModel(OAIChatConfig(model='gpt-4o', base_url='https://api.openai.com/v1'), client=official)
        with self.assertRaises(ModelError):
            await model_official.generate(ModelRequest('req-1', ({'role': 'user', 'content': 'hi'},), (), session_id='sess-1'))
        self.assertIn('prompt_cache_key', official.captured[0])
        self.assertTrue(official.captured[0]['prompt_cache_key'].startswith('nova-'))

        # 2. Third-party compatible gateway does NOT receive prompt_cache_key unless explicitly opted in
        third_party = _CaptureChatClient('https://api.deepseek.com/v1')
        model_3p = OAIChatModel(OAIChatConfig(model='deepseek-chat', base_url='https://api.deepseek.com/v1'), client=third_party)
        with self.assertRaises(ModelError):
            await model_3p.generate(ModelRequest('req-2', ({'role': 'user', 'content': 'hi'},), (), session_id='sess-1'))
        self.assertNotIn('prompt_cache_key', third_party.captured[0])

        # 3. Third-party gateway WITH prompt_cache=True sends prompt_cache_key
        third_party_opt = _CaptureChatClient('https://proxy.example/v1')
        model_3p_opt = OAIChatModel(
            OAIChatConfig(model='gpt-4o', base_url='https://proxy.example/v1', parameters={'prompt_cache': True}),
            client=third_party_opt,
        )
        with self.assertRaises(ModelError):
            await model_3p_opt.generate(ModelRequest('req-3', ({'role': 'user', 'content': 'hi'},), (), session_id='sess-1'))
        self.assertEqual(third_party_opt.captured[0]['prompt_cache_key'], official.captured[0]['prompt_cache_key'])

        # 4. OAI Responses respects prompt_cache=False opt-out
        resp_client = _CaptureResponsesClient('https://api.openai.com/v1')
        model_resp = OAIResponsesModel(
            OAIResponsesConfig(model='gpt-5', base_url='https://api.openai.com/v1', parameters={'prompt_cache': False}),
            client=resp_client,
        )
        with self.assertRaises(ModelError):
            await model_resp.generate(ModelRequest('req-4', ({'role': 'user', 'content': 'hi'},), (), session_id='sess-1'))
        self.assertNotIn('prompt_cache_key', resp_client.captured[0])

    async def test_recovery_status_exposes_live_watermark_and_cli_defaults_compact_view(self):
        ctrl = make_controller(
            self.store, self.session, self._dummy_model(),
            SimpleNamespace(
                home=self.root / 'home', config_dir=self.root / 'config', workspace=self.ws,
                deny_path=[], max_steps=8, run_timeout=15, question_timeout=10, max_tokens=1024,
            ),
        )
        try:
            ctrl.context_manager.last = {'input_estimate': 18500, 'publication': 'unchanged'}
            status = recovery_status(self.store, self.session, None, manager=ctrl.context_manager)
            diag = status['note']['live_diagnostic']
            self.assertEqual(diag['input_estimate'], 18500)
            self.assertEqual(diag['trigger'], 80000)
            self.assertEqual(diag['target'], 16000)
            self.assertEqual(diag['trigger_source'], 'default')
        finally:
            await ctrl.context_manager.aclose()

        parser, subs = build_parser()
        parsed = parse_args(parser, subs, ['chat', '--config-dir', str(write_config(self.root / 'cfg2', data()))])
        self.assertEqual(parsed.tool_result_view, 'compact')

    def test_microcompact_covers_search_modes_output_matches_and_code_navigate(self):
        rows = [
            {'id': 'a1', 'run_id': 'r1', 'seq': 1, 'message': {'role': 'assistant', 'content': {'text': '', 'calls': [
                {'id': 'c_sfiles', 'name': 'search_text', 'args': {'query': 'x', 'output_mode': 'files'}},
                {'id': 'c_scounts', 'name': 'search_text', 'args': {'query': 'x', 'output_mode': 'counts'}},
                {'id': 'c_omatches', 'name': 'output_read', 'args': {'output_id': 'o1', 'mode': 'matches', 'query': 'err'}},
                {'id': 'c_nav', 'name': 'code_navigate', 'args': {'operation': 'outline', 'path': 'big.py'}},
            ]}}},
            {'id': 't1', 'run_id': 'r1', 'seq': 2, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_sfiles', 'state': 'succeeded',
                'result': {'output_mode': 'files', 'files': [f'src/deep/module_{i:03d}_handler.py' for i in range(120)], 'file_count': 120},
            }}},
            {'id': 't2', 'run_id': 'r1', 'seq': 3, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_scounts', 'state': 'succeeded',
                'result': {'output_mode': 'counts', 'counts': [{'path': f'src/pkg/mod_{i:03d}.py', 'count': i + 1} for i in range(100)], 'file_count': 100, 'match_count': 5050},
            }}},
            {'id': 't3', 'run_id': 'r1', 'seq': 4, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_omatches', 'state': 'succeeded',
                'result': {'output_id': 'o1', 'stream': 'stdout', 'mode': 'matches', 'found': True,
                           'matches': [{'offset': i * 100, 'line': i + 1, 'text': 'ERROR ' + 'z' * 90} for i in range(35)]},
            }}},
            {'id': 't4', 'run_id': 'r1', 'seq': 5, 'message': {'role': 'tool', 'content': {
                'call_id': 'c_nav', 'state': 'succeeded',
                'result': {'status': 'ok', 'path': 'big.py',
                           'matches': [{'name': f'fn_{i}', 'qualified_name': f'Cls.fn_{i}', 'kind': 'function', 'path': 'big.py', 'line': i * 10 + 1} for i in range(60)]},
            }}},
            {'id': 'u2', 'run_id': 'r2', 'seq': 6, 'message': {'role': 'user', 'content': 'continue'}},
        ]
        compacted, pruned = microcompact_prior_runs(rows, active_run='r2')
        self.assertEqual(pruned, 4)
        by_call = {
            r['message']['content']['call_id']: r['message']['content']['result']
            for r in compacted if r['message']['role'] == 'tool'
        }
        self.assertTrue(by_call['c_sfiles']['microcompacted'])
        self.assertNotIn('files', by_call['c_sfiles'])
        self.assertEqual(len(by_call['c_sfiles']['files_preview']), 12)
        self.assertTrue(by_call['c_scounts']['microcompacted'])
        self.assertNotIn('counts', by_call['c_scounts'])
        self.assertTrue(by_call['c_omatches']['microcompacted'])
        self.assertNotIn('matches', by_call['c_omatches'])
        self.assertEqual(len(by_call['c_omatches']['matches_preview']), 6)
        self.assertTrue(by_call['c_nav']['microcompacted'])
        self.assertNotIn('matches', by_call['c_nav'])
        self.assertIn('big.py', by_call['c_nav']['re_read_hint'])


if __name__ == '__main__':
    unittest.main()
