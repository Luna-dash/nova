"""Configuration-only tests: no SDK requests or credential reads."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from model_fixture import data, write_config
from nova.context.contracts import WINDOW_TRIGGER_RATIO
from nova.runtime import make_model
from dataclasses import replace
from nova.runtime import make_controller
from nova.store.sqlite import Store


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.store = Store(Path(self.directory.name) / 'state.db')
        self.session = self.store.create_session(self.directory.name)
        self.config_dir = Path(self.directory.name) / 'config'
        self.model = self.model_for(model_id='session-model')

    def model_for(self, **changes):
        cfg = data()
        cfg['models']['main'].update(changes)
        path = write_config(self.config_dir, cfg)
        return make_model(SimpleNamespace(config_dir=path, cli_options=frozenset()))

    def tearDown(self):
        self.store.close()
        self.directory.cleanup()

    def controller(self, *, plugins=(), **overrides):
        args = dict(workspace=Path(self.directory.name), home=Path(self.directory.name) / 'home',
                    deny_path=[], max_steps=8, run_timeout=10, question_timeout=10,
                    max_tokens=1024, no_usage=True)
        args.update(overrides)
        return make_controller(self.store, self.session, self.model, SimpleNamespace(**args), plugins=plugins)

    def test_codegraph_tool_requires_explicit_opt_in(self):
        self.assertIsNone(self.controller().tools.get('code_navigate'))
        enabled = self.controller(enable_codegraph=True)
        self.assertFalse(enabled.tools.get('code_navigate').may_have_effect)
        self.assertIn('code_navigate', {schema['name'] for schema in enabled.tools.schemas(include_deferred=True)})
        self.assertIn('code_navigate', enabled.request_frame().prefix.prepend([])[0]['content']['text'])

    def test_request_frame_uses_guidance_from_installed_plugin_tools(self):
        from nova.core.plugins import PluginSpec
        from nova.tools.registry import Tool

        async def report(args, ctx):
            return {}

        rule = 'Only report the test status.'
        plugin = PluginSpec('test.reporting', tools=(Tool('report_status', report, guidance=(rule,)),))
        for plugins in ((), (plugin,)):
            with self.subTest(enabled=bool(plugins)):
                frame = self.controller(plugins=plugins).request_frame()
                text = frame.prefix.prepend([])[0]['content']['text']
                self.assertEqual('report_status' in {schema['name'] for schema in frame.tools}, bool(plugins))
                self.assertEqual(text.count(rule), int(bool(plugins)))

    def test_task_memory_can_be_disabled_without_prompt_or_snapshot_residue(self):
        from nova.core.task_memory import ID, REVISION
        self.store.enqueue(self.session, 'work')
        run = self.store.claim_next(self.session).run_id
        self.store.set_hook_state(run, ID, REVISION, {
            'checkpoint': {'goal': 'old checkpoint', 'stage': 'active'}})
        enabled = self.controller(enable_task_memory=True)
        self.assertIsNotNone(enabled.tools.get('task_checkpoint'))
        self.assertTrue(enabled.context_contributions.messages(run))
        enabled_prompt = enabled.request_frame().prefix.prepend([])[0]['content']['text']
        self.assertIn('task_checkpoint', enabled_prompt)
        disabled = self.controller()
        self.assertIsNone(disabled.tools.get('task_checkpoint'))
        self.assertEqual(disabled.context_contributions.messages(run), [])
        prompt = disabled.request_frame().prefix.prepend([])[0]['content']['text']
        self.assertNotIn('task_checkpoint', prompt)
        self.assertNotIn('task.checkpoint', [spec.id for spec, _ in disabled.hooks.snapshot()])
        self.assertEqual(self.store.hook_state(run, ID, REVISION)['checkpoint']['goal'], 'old checkpoint')

    def test_legacy_selection_approval_in_models_toml_is_tolerated_and_default_mode_is_trusted(self):
        cfg = data()
        cfg['selection']['approval'] = 'note'
        self.model = make_model(SimpleNamespace(config_dir=write_config(self.config_dir, cfg)))
        controller = self.controller()
        self.assertEqual(self.model.spec.model_id, 'main-model')
        self.assertEqual(controller.approval_mode, 'trusted')
        self.assertFalse(hasattr(controller, 'approval_reviewer'))

    def test_read_access_request_is_registered_and_human_only(self):
        tool = self.controller().tools.get('request_read_access')
        self.assertIsNotNone(tool)
        self.assertTrue(tool.requires_approval)
        self.assertTrue(tool.requires_user_approval)
        self.assertIsNotNone(tool.preview)

    def test_web_tools_are_explicit_and_lazy(self):
        from unittest.mock import patch
        self.assertIsNone(self.controller().tools.get('web_scan'))
        with patch('nova.tools.web.BrowserBridge.connect') as connect:
            tools = self.controller(enable_web=True).tools
            self.assertIsNotNone(tools.get('web_scan'))
            self.assertTrue(tools.get('web_execute_js').requires_approval)
            connect.assert_not_called()

    def test_model_budget_uses_actual_output_cap_and_target_window(self):
        self.model = self.model_for(context_window=16000)
        small = self.controller(max_tokens=4096).context_manager
        self.assertEqual(small.budget.output, self.model.spec.max_tokens)
        self.assertEqual(small.budget.trigger, int((16000 - 1024 - 2048) * WINDOW_TRIGGER_RATIO))
        self.assertLess(small.budget.target, small.budget.prepare)
        self.model = self.model_for(context_window=128000)
        large = self.controller().context_manager
        self.assertEqual(large.budget.target, 16000)
        self.assertEqual(self.store.context_checkpoint(self.session)['version'], 0)

    def test_note_generation_cap_is_optional_and_validated(self):
        self.assertEqual(self.controller().context_manager.builder.profile['resolved']['max_tokens'], 1024)
        self.assertEqual(self.controller(note_max_tokens=None).context_manager.builder.profile['resolved']['max_tokens'], 1024)
        for cap in (0, -1, True, 2.5, 1025):
            with self.subTest(cap=cap), self.assertRaisesRegex(ValueError, 'note generation'):
                self.controller(note_max_tokens=cap)

    def test_note_generation_budget_is_separate_from_note_size(self):
        self.model.compaction = replace(self.model.compaction, context_window=64000, max_output_tokens=16384, generation_limit=16384)
        manager = self.controller(note_max_tokens=8192).context_manager
        self.assertEqual(manager.budget.note, 2000)
        self.assertEqual(manager.budget.prepare, 60000)
        self.assertEqual(manager.budget.target, 16000)
        self.assertEqual(manager.builder.profile['resolved']['max_tokens'], 8192)
        self.assertEqual(manager.builder.profile['resolved']['context_window'], 64000)

    def test_explicit_auxiliary_profile_wins(self):
        cfg = data()
        cfg['selection']['compaction'] = 'note'
        self.model = make_model(SimpleNamespace(config_dir=write_config(self.config_dir, cfg)))
        manager = self.controller(note_timeout=7).context_manager
        profile = manager.builder.profile['resolved']
        self.assertEqual(profile['model_id'], 'note-model')
        self.assertEqual(profile['channel_id'], 'gateway')
        self.assertEqual(profile['read_timeout'], 7)
        self.assertEqual(manager.builder.timeout, 7)
        self.assertNotIn('api_key', profile)

    def test_compaction_selection_inherits_channel_connection(self):
        cfg = data()
        cfg['selection']['compaction'] = 'note'
        self.model = make_model(SimpleNamespace(config_dir=write_config(self.config_dir, cfg)))
        profile = self.controller().context_manager.builder.profile['resolved']
        self.assertEqual(profile['model_id'], 'note-model')
        self.assertEqual(profile['base_url'], self.model.spec.base_url)

    def test_disable_retains_manager_without_builder(self):
        manager = self.controller(no_context_notes=True, note_model='unused').context_manager
        self.assertIsNotNone(manager)
        self.assertIsNone(manager.builder)

    def test_deferred_session_model_exposes_config_without_sdk_initialization(self):
        from nova.runtime import make_model
        from unittest.mock import patch
        cfg = data()
        cfg['models']['main'].update(model_id='deferred-main', parameters={'stream_usage': True}, read_timeout=8)
        args = SimpleNamespace(config_dir=write_config(self.config_dir, cfg))
        with patch('nova.model.oai_chat.OAIChatModel') as provider:
            self.model = make_model(args)
            profile = self.controller().context_manager.builder.profile
            self.assertEqual(profile['resolved']['model_id'], 'deferred-main')
            self.assertTrue(profile['resolved']['parameters'].get('stream_usage', True))
            self.assertIsNone(self.model.client)
            provider.assert_not_called()
            # Positive control: the patch must observe actual lazy construction.
            import asyncio
            asyncio.run(self.model._get_client())
            provider.assert_called_once()

    def test_actual_session_config_overrides_stale_cli_model_fields(self):
        profile = self.controller(model='stale', base_url='http://stale.invalid/v1',
            api_key_env='STALE_KEY', no_usage=False).context_manager.builder.profile
        self.assertEqual(profile['resolved']['model_id'], 'session-model')
        self.assertEqual(profile['resolved']['base_url'], self.model.spec.base_url)
        self.assertFalse(profile['resolved']['parameters'].get('stream_usage', True))

    def test_named_chat_profiles_drive_transport_worker_and_budgets(self):
        import sys
        from unittest.mock import patch
        from nova.model.adapters import make_adapter, transport_config
        from nova.runtime import make_model
        cfg = data()
        cfg['channels']['gateway']['connect_timeout'] = 3
        cfg['selection'] = {'main': 'fast', 'compaction': 'note'}
        cfg['compaction'] = {'max_tokens': 2048, 'output_reserve': 2048}
        cfg['models']['fast'] = dict(cfg['models'].pop('main'), model_id='chat-main',
            context_window=16000, max_tokens=512,
            parameters={'output_field': 'max_completion_tokens', 'reasoning_effort': 'minimal', 'stream_usage': False})
        cfg['models']['note'].update(model_id='chat-note', context_window=8192, vision=False)
        path = write_config(Path(self.directory.name) / 'config', cfg)
        args = SimpleNamespace(config_dir=path, cli_options=frozenset(),
            max_tokens=4096, read_timeout=90,
            workspace=Path(self.directory.name), home=Path(self.directory.name) / 'home',
            deny_path=[], max_steps=8, run_timeout=10, question_timeout=10,
            no_usage=False, note_max_tokens=321)
        model = make_model(args)
        self.assertEqual(model.spec.profile_id, 'fast')
        self.assertEqual(model.spec.parameters['output_field'], 'max_completion_tokens')
        config = transport_config(model.spec)
        self.assertEqual(config.parameters['reasoning_effort'], 'minimal')
        self.assertEqual(config.timeout, 3)
        self.assertFalse(config.include_usage)
        with patch.dict(sys.modules, {'nova.model.oai_responses': None,
                                      'nova.model.tool_result_view': None}):
            adapter = make_adapter(model.spec, client=SimpleNamespace())
        self.assertEqual(adapter.config.model, 'chat-main')
        controller = make_controller(self.store, self.session, model, args)
        self.assertEqual(controller.context_manager.budget.output, 512)
        profile = controller.context_manager.builder.profile
        self.assertEqual(profile['resolved']['model_id'], 'chat-note')
        self.assertEqual(profile['resolved']['profile_id'], 'note')
        self.assertEqual(profile['resolved']['max_tokens'], 321)
        from nova.model.adapters import worker_spec
        self.assertEqual(profile['resolved']['output_reserve'], 2048)
        self.assertEqual(profile['resolved']['context_window'], 8192)
        self.assertEqual(profile['safety'], 2048)
        self.assertEqual(worker_spec(profile).max_tokens, 321)
        self.assertEqual(worker_spec(profile).output_reserve, 2048)
        self.assertEqual(config.max_tokens, 512)
        self.assertEqual(profile['resolved']['credential_file'], str((path / 'channels.toml').resolve()))
        self.assertNotIn('api_key', profile['resolved'])

    def test_saved_effort_beats_changed_profile_default_and_auto_resume_accepts_cli(self):
        from dataclasses import asdict
        from nova.model.resolve import resolve_model
        from nova.model.profiles import parse_model_config
        cfg = data()
        cfg['models']['main']['model_id'] = 'glm-5.3'
        cfg['models']['main']['reasoning'] = {'options': ['low', 'high', 'max'], 'default': 'high'}
        path = write_config(self.config_dir, cfg)
        selected = resolve_model(parse_model_config(cfg), overrides={'reasoning_effort': 'low'})
        self.store.bind_main_model(self.session, {'profile_id': 'main', 'source': 'explicit',
                                                'spec': asdict(selected)})
        before = self.store.session_info(self.session)['main_model_json']
        for overrides, expected in (({}, 'low'), ({'reasoning_effort': 'low'}, 'low'),
                                    ({'reasoning_effort': 'max'}, 'max')):
            with self.subTest(overrides=overrides):
                args = SimpleNamespace(config_dir=path, home=Path(self.directory.name),
                                       cli_options=frozenset(overrides), **overrides)
                model = make_model(args, store=self.store, session=self.session)
                self.assertEqual(model.spec.reasoning_effort, expected)
                self.assertEqual(model.spec.parameters['reasoning_effort'], expected)
        self.assertEqual(self.store.session_info(self.session)['main_model_json'], before)

    def test_saved_model_envelope_and_reasoning_bound_request_overrides(self):
        cfg = data()
        cfg['models']['main']['max_tokens'] = 32768
        cfg['models']['main']['reasoning'] = {
            'options': ['medium', 'high', 'max'], 'default': 'high',
            'values': {'max': 'xhigh'}}

        path = write_config(self.config_dir, cfg)
        def load(**overrides):
            args = SimpleNamespace(config_dir=path, home=Path(self.directory.name),
                                   cli_options=frozenset(overrides), **overrides)
            return make_model(args, store=self.store, session=self.session)
        first = load(max_tokens=8192)
        self.assertEqual((first.spec.max_output_tokens, first.spec.max_tokens), (32768, 8192))
        cfg['models']['main']['max_tokens'] = 1024
        write_config(path, cfg)
        resumed = load(max_tokens=16384, reasoning_effort='max')
        self.assertEqual(resumed.spec.max_output_tokens, 32768)
        self.assertEqual(resumed.spec.output_reserve, 16384)
        self.assertEqual(resumed.spec.parameters['reasoning_effort'], 'xhigh')
        self.assertEqual(load().spec.max_tokens, 8192)
        with self.assertRaisesRegex(ValueError, 'session model max_tokens'):
            load(max_tokens=32769)
        with self.assertRaisesRegex(ValueError, 'Unknown effort'):
            load(reasoning_effort='low')

    def test_model_overrides_require_explicit_cli_on_new_and_resumed_sessions(self):
        import json
        cfg = data()
        cfg['models']['main'].update(max_tokens=8192, timeout=7, read_timeout=45,
            reasoning={'options': ['low', 'high'], 'default': 'low'})
        path = write_config(self.config_dir, cfg)
        defaults = dict(max_tokens=1024, timeout=20, read_timeout=90,
                        context_safety=100, reasoning_effort='high', no_usage=False)

        def load(explicit=()):
            args = SimpleNamespace(config_dir=path, home=Path(self.directory.name),
                                   cli_options=frozenset(explicit), **defaults)
            return make_model(args, store=self.store, session=self.session).spec

        def values(spec):
            return (spec.max_tokens, spec.timeout, spec.read_timeout, spec.context_safety,
                    spec.reasoning_effort, spec.parameters['stream_usage'])

        first = load()
        saved = self.store.session_info(self.session)['main_model_json']
        expected = (8192, 7, 45, 2048, 'low', False)
        self.assertEqual(values(first), expected)
        cfg['models']['main'].update(max_tokens=4096, timeout=9, read_timeout=60)
        write_config(path, cfg)
        self.assertEqual(values(load()), expected)
        explicit = load(defaults)
        self.assertEqual(values(explicit), (1024, 20, 90, 100, 'high', True))
        self.assertEqual(explicit.output_reserve, 1024)
        self.assertEqual(json.loads(self.store.session_info(self.session)['main_model_json']),
                         json.loads(saved))
        self.assertEqual(values(load()), expected)

    def test_resumed_thinking_overrides_are_isolated_from_saved_profile(self):
        import json
        cfg = data()
        cfg['models']['main']['reasoning'] = {'options': ['none', 'high'], 'default': 'high'}
        cfg['models']['main']['parameters'].update(thinking={'type': 'enabled'},
                                                 thinking_budget=1024, reasoning_summary='auto')
        path = write_config(self.config_dir, cfg)

        def load(**overrides):
            args = SimpleNamespace(config_dir=path, home=Path(self.directory.name),
                                   cli_options=frozenset(overrides), **overrides)
            return make_model(args, store=self.store, session=self.session)

        first = load()
        saved = self.store.session_info(self.session)['main_model_json']
        off = load(reasoning_effort='none')
        self.assertEqual(off.spec.parameters['reasoning_effort'], 'none')
        self.assertNotIn('thinking', off.spec.parameters)
        self.assertNotIn('thinking_budget', off.spec.parameters)
        self.assertNotIn('reasoning_summary', off.spec.parameters)
        high = load(reasoning_effort='high')
        self.assertEqual(high.spec.parameters['reasoning_effort'], 'high')
        self.assertNotIn('thinking', high.spec.parameters)
        self.assertNotIn('thinking_budget', high.spec.parameters)
        self.assertEqual(load().spec.parameters, first.spec.parameters)
        self.assertEqual(self.store.session_info(self.session)['main_model_json'], saved)
        self.assertIn('thinking_budget', json.loads(saved)['spec']['parameters'])

    def test_fake_model_does_not_enable_network_builder(self):
        from nova.model.fake import FakeModel
        self.model = FakeModel([])
        self.assertIsNone(self.controller().context_manager.builder)

    def test_execution_defaults_on_writes_remain_opt_in(self):
        registry = self.controller().tools
        self.assertIsNone(registry.get('file_write'))
        self.assertIsNone(registry.get('file_patch'))
        self.assertIsNotNone(registry.get('code_run'))
        registry = self.controller(enable_file_writes=True).tools
        self.assertIsNotNone(registry.get('file_write'))
        self.assertIsNotNone(registry.get('file_patch'))
        self.assertIsNotNone(registry.get('code_run'))
        self.assertIsNotNone(registry.get('list_files'))
        self.assertIsNotNone(registry.get('search_text'))
        registry = self.controller(enable_code_run=False).tools
        self.assertIsNone(registry.get('code_run'))
        self.assertIsNotNone(registry.get('list_files'))
        self.assertIsNotNone(registry.get('search_text'))
        self.assertIsNotNone(registry.get('file_read'))
        self.assertIsNone(registry.get('file_write'))

    def test_memory_tools_always_mounted_independent_of_file_writes(self):
        for writes in (False, True):
            for execution in (False, True):
                with self.subTest(writes=writes, execution=execution):
                    registry = self.controller(enable_file_writes=writes,
                                               enable_code_run=execution).tools
                    for name in ('memory_search', 'memory_get', 'memory_write'):
                        self.assertIsNotNone(registry.get(name), name)
                    self.assertTrue(registry.get('memory_write').requires_approval)
                    for name in ('file_write', 'file_patch'):
                        self.assertEqual(registry.get(name) is not None, writes, name)
                    self.assertEqual(registry.get('code_run') is not None, execution)

    def test_note_deadline_is_independent_of_model_timeout(self):
        for read_timeout in (30, 240):
            with self.subTest(read_timeout=read_timeout):
                self.model = self.model_for(read_timeout=read_timeout)
                builder = self.controller().context_manager.builder
                self.assertEqual(builder.timeout, 90)
                self.assertEqual(builder.profile['resolved']['read_timeout'], min(90, read_timeout))
                self.assertEqual(self.controller(note_timeout=12).context_manager.builder.timeout, 12)

    def test_note_deadline_must_be_finite_and_positive(self):
        for timeout in (0, -1, float('nan'), float('inf')):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                self.controller(note_timeout=timeout)
