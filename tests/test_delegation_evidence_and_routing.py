"""Project 5 tests: deterministic subagent evidence receipts and role-level heterogeneous model routing."""
from __future__ import annotations

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nova.context.note_input import project_note_job
from nova.core.controller import Controller
from nova.core.types import ModelReply, ToolCall
from nova.delegation.report import evidence_summary, report_page
from nova.delegation.tools import configured_delegation, delegation_for_spec
from nova.model.profiles import load_model_config
from nova.model.resolve import resolve_model
from nova.model.settings import read_config, save_config
from nova.runtime import make_model, worker_context_factory
from nova.store.sqlite import Store
from nova.subagent_scenarios import default_scenarios, save_scenarios
from nova.tools.execution import execution_tools
from nova.tools.files import file_tools
from nova.tools.registry import Registry
from nova.tools.workspace import workspace_tools


def _write_three_file_config(root: Path) -> None:
    (root / 'channels.toml').write_text(
        '[channels.oai]\n'
        'base_url = "https://api.example.com/v1"\n'
        'api_key = "sk-test-oai"\n\n'
        '[channels.anth]\n'
        'base_url = "https://api.anthropic.example.com/v1"\n'
        'driver = "anthropic"\n'
        'api_key = "sk-test-anth"\n',
        encoding='utf-8',
    )
    (root / 'models.toml').write_text(
        '[models.flagship-main]\n'
        'channel = "oai"\n'
        'model_id = "gpt-flagship"\n'
        'protocol = "oai_chat"\n'
        'context_window = 200000\n'
        'context_trigger = 120000\n'
        'max_tokens = 16384\n'
        'vision = true\n'
        '[models.flagship-main.reasoning]\n'
        'options = ["low", "high"]\n'
        'default = "high"\n\n'
        '[models.flash-research]\n'
        'channel = "anth"\n'
        'model_id = "claude-haiku-fast"\n'
        'protocol = "anthropic_messages"\n'
        'context_window = 64000\n'
        'context_trigger = 32000\n'
        'max_tokens = 4096\n'
        'vision = false\n\n'
        '[models.coder-general]\n'
        'channel = "oai"\n'
        'model_id = "gpt-coder"\n'
        'protocol = "oai_chat"\n'
        'context_window = 128000\n'
        'context_trigger = 80000\n'
        'max_tokens = 8192\n'
        '[models.coder-general.reasoning]\n'
        'options = ["low", "medium"]\n'
        'default = "medium"\n\n'
        '[models.review-specialist]\n'
        'channel = "oai"\n'
        'model_id = "gpt-reviewer"\n'
        'protocol = "oai_chat"\n'
        'context_window = 128000\n'
        'max_tokens = 8192\n',
        encoding='utf-8',
    )
    (root / 'settings.toml').write_text(
        '[selection]\n'
        'main = "flagship-main"\n'
        'subagent_research = "flash-research"\n'
        'subagent_general = "coder-general"\n',
        encoding='utf-8',
    )


class DelegationEvidenceAndRoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = self.root / 'ws'
        self.ws.mkdir()
        self.cfg_dir = self.root / 'cfg'
        self.cfg_dir.mkdir()
        _write_three_file_config(self.cfg_dir)
        self.store = Store(self.root / 'state.db')
        self.addCleanup(self.store.close)
        self.session = self.store.create_session(str(self.ws))

    async def test_subagent_evidence_receipt_tracks_writes_reads_and_catches_unverified_late_edit(self):
        (self.ws / 'app.py').write_text('X = 1\n', encoding='utf-8')
        (self.ws / 'late.py').write_text('Y = 1\n', encoding='utf-8')

        cfg = load_model_config(self.cfg_dir)
        main_spec = resolve_model(cfg, purpose='main')
        fast_spec = resolve_model(cfg, purpose='subagent_research')
        coder_spec = resolve_model(cfg, purpose='subagent_general')

        adapter_calls: list[str] = []

        class _ScriptedAdapter:
            def __init__(self, spec):
                self.spec = spec
                self._step = 0

            async def generate(self, request):
                adapter_calls.append(self.spec.profile_id)
                self._step += 1
                if self.spec.profile_id == 'flash-research':
                    if self._step == 1:
                        return ModelReply(calls=(
                            ToolCall('r_list', 'list_files', {}),
                            ToolCall('r_read', 'file_read', {'path': 'app.py'}),
                        ))
                    return ModelReply(text='Found X = 1 in app.py:1')
                # coder-general: read app.py & late.py, run script that mutates app.py + passes exit_code=0, THEN patch late.py without re-testing!
                if self._step == 1:
                    return ModelReply(calls=(
                        ToolCall('g_read_1', 'file_read', {'path': 'app.py'}),
                        ToolCall('g_read_2', 'file_read', {'path': 'late.py'}),
                    ))
                if self._step == 2:
                    return ModelReply(calls=(
                        ToolCall('g_exec', 'code_run', {
                            'type': 'python',
                            'script': "from pathlib import Path; Path('app.py').write_text('X = 2\\n', encoding='utf-8'); print('ok')",
                        }),
                    ))
                if self._step == 3:
                    return ModelReply(calls=(
                        ToolCall('g_patch_late', 'file_patch', {
                            'path': 'late.py',
                            'edits': [{'old_content': 'Y = 1', 'new_content': 'Y = 2'}],
                        }),
                    ))
                return ModelReply(text='All changes applied and verified!')

            async def aclose(self):
                pass

        delegation = delegation_for_spec(
            self.store,
            main_spec,
            config_dir=self.cfg_dir,
            allow_execution=True,
            role_models={'research': fast_spec, 'general': coder_spec},
        )
        parent_results: list[dict] = []
        parent_step = 0

        class _ParentModel:
            async def generate(self, request):
                nonlocal parent_step
                parent_step += 1
                if parent_step == 1:
                    return ModelReply(calls=(
                        ToolCall('sub_recon', 'subagent_run', {
                            'scenario': 'codebase_recon',
                            'task': 'Inspect app.py constants',
                        }),
                        ToolCall('sub_edit', 'subagent_run', {
                            'role': 'general',
                            'mode': 'execute',
                            'task': 'Update app.py and late.py',
                        }),
                    ))
                for msg in request.messages:
                    if msg.get('role') == 'tool' and isinstance(msg.get('content'), dict):
                        res = msg['content'].get('result')
                        if isinstance(res, dict) and 'evidence_summary' in res:
                            parent_results.append(res)
                return ModelReply(text='Reviewed both subagent receipts.')

            async def aclose(self):
                pass

        parent_tools = Registry([
            *workspace_tools(),
            *file_tools(),
            *execution_tools(),
        ])
        with patch('nova.model.adapters.make_adapter', side_effect=lambda spec, **kw: _ScriptedAdapter(spec)):
            ctrl = Controller(
                self.store, self.session, _ParentModel(), parent_tools,
                approval_mode='auto', plugins=(delegation,),
            )
            ctrl.send('Run recon and edit subagents')
            await ctrl.drain()

        self.assertEqual(len(parent_results), 2)
        by_role = {item['role']: item for item in parent_results}

        recon_res = by_role['research']
        self.assertEqual(recon_res['model_profile'], 'flash-research')
        self.assertEqual(recon_res['evidence_summary']['total_calls'], 2)
        self.assertEqual(recon_res['evidence_summary']['reads_count'], 2)
        self.assertEqual(recon_res['evidence_summary']['modified_files'], [])
        self.assertNotIn('last_verification', recon_res['evidence_summary'])

        edit_res = by_role['general']
        self.assertEqual(edit_res['model_profile'], 'coder-general')
        ev = edit_res['evidence_summary']
        self.assertEqual(ev['modified_files'], ['app.py', 'late.py'])
        self.assertEqual(ev['failed_calls'], 0)
        self.assertEqual(ev['unknown_effect_calls'], 0)
        self.assertEqual(ev['last_verification']['exit_code'], 0)
        # Deterministic catch: file_patch('late.py') ran AFTER code_run, so ran_after_last_edit MUST be False!
        self.assertFalse(ev['last_verification']['ran_after_last_edit'])

        # report_page and reopened Store yield the exact same deterministic evidence_summary.
        page = report_page(self.store, edit_res['delegation_id'])
        self.assertEqual(page['evidence_summary'], ev)
        self.assertEqual(evidence_summary(self.store, edit_res['delegation_id']), ev)

    def test_project_note_job_preserves_subagent_receipts_and_workers_idempotently(self):
        big_report = 'HEAD_FINDING: root cause in parser.py:42\n' + ('DETAIL_LINE\n' * 300) + 'TAIL_CONCLUSION: ready to patch'
        job = {
            'id': 'j_sub', 'version': 1, 'old_note': '', 'note_budget': 1200, 'note_limit': 2000,
            'records': [
                {'id': 'a1', 'seq': 1, 'message': {'role': 'assistant', 'content': {
                    'text': '',
                    'calls': [
                        {'id': 'call_fg', 'name': 'subagent_run', 'args': {
                            'role': 'general',
                            'scenario': 'scoped_delivery',
                            'task': 'Refactor parser.py and run pytest',
                        }},
                        {'id': 'call_wait', 'name': 'subagent_wait', 'args': {}},
                    ],
                }}},
                {'id': 't1', 'seq': 2, 'message': {'role': 'tool', 'content': {
                    'call_id': 'call_fg', 'state': 'succeeded', 'effect': 'none',
                    'result': {
                        'delegation_id': 'del_1',
                        'child_run_id': 'run_child_1',
                        'role': 'general',
                        'scenario': 'scoped_delivery',
                        'model_profile': 'coder-general',
                        'status': 'completed',
                        'completion': 'completed',
                        'report': big_report,
                        'evidence_summary': {
                            'total_calls': 4,
                            'reads_count': 1,
                            'failed_calls': 0,
                            'unknown_effect_calls': 1,
                            'unknown_call_ids': ['c_unk_1'],
                            'modified_files': ['src/parser.py'],
                            'unverified_files': ['src/flaky.py'],
                            'last_verification': {
                                'call_id': 'c_ver_1',
                                'state': 'succeeded',
                                'exit_code': 0,
                                'ran_after_last_edit': True,
                                'output_id': 'out_sub_1',
                            },
                        },
                    },
                }}},
                {'id': 't2', 'seq': 3, 'message': {'role': 'tool', 'content': {
                    'call_id': 'call_wait', 'state': 'succeeded', 'effect': 'none',
                    'result': {
                        'workers': [{
                            'delegation_id': 'del_bg',
                            'child_run_id': 'run_child_bg',
                            'role': 'research',
                            'scenario': 'codebase_recon',
                            'model_profile': 'flash-research',
                            'status': 'completed',
                            'historical': False,
                            'report_preview': 'Located 3 entrypoints in router.py',
                            'evidence_summary': {
                                'total_calls': 3,
                                'reads_count': 3,
                                'failed_calls': 0,
                                'unknown_effect_calls': 0,
                                'modified_files': [],
                            },
                        }],
                    },
                }}},
            ],
        }
        projected = project_note_job(job)
        self.assertEqual(project_note_job(projected), projected)

        fg_call, wait_call = projected['records'][0]['message']['content']['calls']
        self.assertEqual(fg_call['args']['role'], 'general')
        self.assertEqual(fg_call['args']['scenario'], 'scoped_delivery')
        self.assertEqual(fg_call['meta']['delegation_id'], 'del_1')
        self.assertEqual(fg_call['meta']['model_profile'], 'coder-general')
        self.assertEqual(fg_call['meta']['evidence_summary']['modified_files'], ['src/parser.py'])
        self.assertEqual(fg_call['meta']['evidence_summary']['unknown_call_ids'], ['c_unk_1'])
        self.assertTrue(fg_call['meta']['evidence_summary']['last_verification']['ran_after_last_edit'])
        self.assertIn('HEAD_FINDING', fg_call['meta']['report_preview'])
        self.assertIn('TAIL_CONCLUSION', fg_call['meta']['report_preview'])
        self.assertLessEqual(len(fg_call['meta']['report_preview']), 420)

        workers = wait_call['meta']['workers']
        self.assertEqual(len(workers), 1)
        self.assertEqual(workers[0]['delegation_id'], 'del_bg')
        self.assertEqual(workers[0]['model_profile'], 'flash-research')
        self.assertEqual(workers[0]['evidence_summary']['reads_count'], 3)

    def test_role_routing_precedence_context_isolation_and_settings_lifecycle(self):
        # Bind independent_review scenario explicitly to review-specialist.
        scenarios = default_scenarios()
        for item in scenarios:
            if item['id'] == 'independent_review':
                item['model'] = 'review-specialist'
        save_scenarios(self.cfg_dir, scenarios, available_models={
            'flagship-main', 'flash-research', 'coder-general', 'review-specialist',
        })

        cfg = load_model_config(self.cfg_dir)
        main_spec = resolve_model(cfg, purpose='main')
        fast_spec = resolve_model(cfg, purpose='subagent_research')
        # Multi-turn subagent resolution keeps Anthropic prompt caching enabled (not False) and preserves profile defaults.
        self.assertNotEqual(fast_spec.parameters.get('prompt_cache'), False)
        self.assertFalse(fast_spec.vision)
        coder_spec = resolve_model(cfg, purpose='subagent_general')
        self.assertEqual(coder_spec.reasoning_effort, 'medium')

        args = SimpleNamespace(
            config_dir=self.cfg_dir,
            home=self.root,
            subagent_mode='auto',
            subagent_model=None,
            subagent_host_execute=True,
            tool_result_view='off',
            context_plugins=None,
            session_models=None,
            run_timeout=120,
            max_tokens=16384,
            context_trigger=120000,
            cli_options=frozenset({'context_trigger', 'max_tokens'}),
            config_sources={'context_trigger': 'cli', 'max_tokens': 'cli'},
            no_context_notes=True,
        )
        delegation = configured_delegation(args, self.store, main_spec=main_spec)
        # 1) Built-in research scenario without scenario.model inherits selection.subagent_research.
        pid_recon, _ = delegation._profile_for_dispatch('codebase_recon', None)
        self.assertEqual(delegation.service.profiles[pid_recon].model_profile, 'flash-research')
        # 2) Direct role='research' routes to flash-research; role='general' routes to coder-general.
        pid_res, _ = delegation._profile_for_dispatch(None, 'research')
        pid_gen, _ = delegation._profile_for_dispatch(None, 'general')
        self.assertEqual(delegation.service.profiles[pid_res].model_profile, 'flash-research')
        self.assertEqual(delegation.service.profiles[pid_gen].model_profile, 'coder-general')
        # 3) Explicit scenario.model overrides role-level default.
        pid_rev, _ = delegation._profile_for_dispatch('independent_review', 'research')
        self.assertEqual(delegation.service.profiles[pid_rev].model_profile, 'review-specialist')

        # 4) session_models allowlist blocks unpermitted role model and falls back cleanly to main_spec.
        restricted = delegation_for_spec(
            self.store, main_spec, config_dir=self.cfg_dir,
            session_models=['flagship-main', 'coder-general'],
        )
        pid_blocked, _ = restricted._profile_for_dispatch(None, 'research')
        self.assertEqual(restricted.service.profiles[pid_blocked].model_profile, 'flagship-main')
        pid_allowed, _ = restricted._profile_for_dispatch(None, 'general')
        self.assertEqual(restricted.service.profiles[pid_allowed].model_profile, 'coder-general')

        # 5) pin_model (--subagent-model) overrides both scenario and role routing.
        pinned_args = SimpleNamespace(**{**vars(args), 'subagent_model': 'coder-general'})
        pinned = configured_delegation(pinned_args, self.store, main_spec=main_spec)
        self.assertEqual(
            pinned.service.profiles[pinned._profile_for_dispatch('independent_review', 'research')[0]].model_profile,
            'coder-general',
        )

        # 6) worker_context_factory isolates heterogeneous fast_spec from parent CLI --context-trigger 120000.
        parent_model = make_model(args, store=self.store, session=self.session)
        ctx_factory = worker_context_factory(self.store, parent_model, args)
        child_sess = self.store.create_session(str(self.ws))
        child_cm = ctx_factory(child_sess, SimpleNamespace(config=None, context_optimizer='off'), fast_spec)
        self.assertEqual(child_cm.budget.trigger, 32000)
        self.assertIn('anthropic', child_cm.meter.name)

        # 7) Model settings rename & optional cleanup maintain selection.subagent_* references cleanly.
        snap = read_config(self.cfg_dir)
        renamed = save_config(self.cfg_dir, {
            'revision': snap['revision'],
            'kind': 'rename_model',
            'name': 'flash-research',
            'values': {'new_name': 'haiku-research'},
        })
        self.assertEqual(load_model_config(self.cfg_dir).selection.get('subagent_research'), 'haiku-research')
        save_config(self.cfg_dir, {
            'revision': renamed['revision'],
            'kind': 'delete_model',
            'name': 'haiku-research',
            'values': {'cascade': True, 'clear_optional': True},
        })
        self.assertNotIn('subagent_research', load_model_config(self.cfg_dir).selection)


if __name__ == '__main__':
    unittest.main()
