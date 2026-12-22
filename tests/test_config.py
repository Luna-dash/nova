import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from model_fixture import data, write_config
from nova.app import build_parser, submit_task
from nova.config import parse_args, startup
from nova.model.profiles import load_model_config
from nova.runtime import make_controller, make_model
from nova.store.sqlite import Store


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = write_config(self.root / 'config')

    def parse(self, *extra):
        parser, subs = build_parser()
        return parse_args(parser, subs, ['--config-dir', str(self.config),
            '--home', str(self.root / 'state'), 'chat', *extra])

    def test_legacy_memory_settings_ignored_and_new_tools_mounted(self):
        (self.config / 'settings.toml').write_text(
            'memory_review_enabled=true\nmemory_review_interval=3\n'
            'memory_laya_url="https://example.test"\n'
            'memory_text_model="deleted-profile"\n'
            '[selection]\nmain="main"\ncompaction="note"\n',
            encoding='utf-8')
        args = self.parse('--main-model', 'main')
        with Store(self.root / 'db') as store:
            session = store.create_session(self.root)
            controller = make_controller(store, session, make_model(args), args)
            self.assertIsNotNone(controller.tools.get('memory_search'))
            self.assertIsNotNone(controller.tools.get('memory_get'))
            self.assertIsNotNone(controller.tools.get('memory_write'))
            self.assertIsNone(controller.tools.get('memory_review'))
            self.assertIsNone(controller.tools.get('memory_offer'))
            self.assertIsNone(controller.tools.get('memory_commit'))

    def test_defaults_and_cli_selection(self):
        args = self.parse('--main-model', 'main')
        model = make_model(args)
        self.assertEqual(model.spec.context_window, 128000)
        self.assertEqual(model.spec.model_id, 'main-model')
        self.assertFalse(args.no_context_notes)
        self.assertTrue(args.enable_code_run)
        self.assertEqual(args.run_timeout, 0)
        self.assertEqual(args.max_steps, 180)
        self.assertEqual(args.read_timeout, 600)
        self.assertFalse(self.parse('--disable-code-run').enable_code_run)

    def test_runtime_composition_does_not_mutate_input_options(self):
        args = self.parse('--max-tokens', '1000', '--no-context-notes')
        before = vars(args).copy()
        with Store(self.root / 'db') as store:
            session = store.create_session(self.root)
            model = make_model(args)
            controller = make_controller(store, session, model, args)
            self.assertEqual(vars(args), before)
            diagnostic = startup(store, session, args, model_spec=model.spec,
                                 context_manager=controller.context_manager)
            self.assertEqual(diagnostic['model'], model.spec.model_id)
            self.assertEqual(diagnostic['max_tokens'], 1000)
            self.assertEqual(diagnostic['context_budget'],
                             controller.context_manager.budget_diagnostic)
            # Unassembled options must not pick up another runtime's diagnostics.
            self.assertIsNone(startup(store, session, args)['context_budget'])
            self.assertIsNone(startup(store, session, args)['model'])

    def test_tool_character_budgets_cli_and_runtime(self):
        args = self.parse('--tool-batch-chars', '15000', '--file-read-chars', '13000',
                          '--code-run-chars', '2000')
        args.workspace = self.root
        with Store(self.root / 'db') as store:
            session = store.create_session(self.root)
            controller = make_controller(store, session, make_model(args), args)
            self.assertEqual(controller.tool_batch_chars, 15000)
            self.assertEqual(controller.tool_char_limits, {
                'file_read': 13000, 'code_run': 2000,
                'bg_start': 12000, 'bg_status': 12000, 'bg_stop': 4000,
                'output_read': 12000,
                'search_text': 8000, 'list_files': 8000,
                'read_attachment': 12000, 'web_fetch': 12000,
                'web_search': 8000, 'web_map': 8000})
            self.assertEqual(startup(store, session, args)['file_read_chars'], 13000)

    def test_web_permission_is_cli_only(self):
        self.assertFalse(self.parse().enable_web)
        self.assertTrue(self.parse('--enable-web').enable_web)
        (self.config / 'settings.toml').write_text('enable_web=true', encoding='utf-8')
        with self.assertRaises(ValueError):
            make_model(self.parse())

    def test_settings_reject_model_overrides_even_with_explicit_cli(self):
        for key, value in (('max_tokens', 8192), ('reasoning_effort', 'high'),
                           ('timeout', 10), ('read_timeout', 30),
                           ('context_safety', 1024), ('no_usage', True)):
            with self.subTest(key=key):
                cfg = data()
                cfg[key] = value
                write_config(self.config, cfg)
                with self.assertRaisesRegex(ValueError, f'unknown fields: {key}'):
                    self.parse('--max-tokens', '1000')
                with self.assertRaisesRegex(ValueError, f'unknown fields: {key}'):
                    load_model_config(self.config)
                cfg.pop(key)
                cfg['run'] = {key: value}
                from nova.model.profiles import parse_model_config
                with self.assertRaisesRegex(ValueError, f'run has unknown fields: {key}'):
                    parse_model_config(cfg)

    def test_cli_model_overrides(self):
        args = self.parse('--max-tokens', '1000', '--usage', '--no-context-notes')
        model = make_model(args)
        self.assertEqual(model.spec.max_tokens, 1000)
        self.assertTrue(model.spec.parameters['stream_usage'])
        self.assertTrue(args.no_context_notes)
        self.assertEqual(args.config_sources['max_tokens'], 'cli')
        self.assertFalse(args.enable_file_writes)
        self.assertEqual(args.approval_mode, 'trusted')

    def test_reject_old_settings_and_single_file(self):
        for text in ('schema_version=2', 'api_key_env="OLD_KEY"', 'model="old"',
                     'home="state"'):
            with self.subTest(text=text):
                (self.config / 'settings.toml').write_text(text, encoding='utf-8')
                with self.assertRaises(ValueError):
                    load_model_config(self.config)
        with self.assertRaises(ValueError):
            load_model_config(self.config / 'models.toml')

    def test_reject_old_cli(self):
        for flag in ('--config', '--model-config', '--model', '--base-url', '--api-key-env'):
            with self.subTest(flag=flag), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.parse(flag, 'old')

    def test_size_utf8_and_missing_file_fail_closed(self):
        target = self.config / 'models.toml'
        for contents in (b'#' * 262145, b'\xff'):
            target.write_bytes(contents)
            with self.assertRaises(ValueError):
                load_model_config(self.config)
        target.unlink()
        with self.assertRaises(ValueError):
            load_model_config(self.config)

    def test_config_can_follow_command(self):
        parser, subs = build_parser()
        args = parse_args(parser, subs, ['--home', str(self.root / 'other'), 'chat',
            '--config-dir', str(self.config)])
        self.assertEqual(args.config_dir, self.config.resolve())
        self.assertEqual(args.home, (self.root / 'other').resolve())

    def test_vision_protocol_builds_media_controller(self):
        config = data()
        config['models']['main']['vision'] = True
        write_config(self.config, config)
        args = self.parse()
        model = make_model(args)
        with Store(self.root / 'db') as store:
            session = store.create_session(self.root)
            controller = make_controller(store, session, model, args)
            self.assertIsNotNone(controller.media)
            self.assertIsNotNone(controller.tools.get('read_image'))
            self.assertIsNotNone(controller.tools.get('read_attachment'))
            self.assertIsNotNone(controller.tools.get('export_attachment'))
            from PIL import Image
            image_path = self.root / 'pixel.png'
            Image.new('RGB', (2, 3), 'purple').save(image_path)
            receipt = submit_task(controller, 'inspect', images=[str(image_path)])
            item = store.input(session, receipt.input_id)
            attachment_ids = json.loads(item['payload_json'])['attachments']
            self.assertEqual(len(attachment_ids), 1)
            attachment_id = attachment_ids[0]
            self.assertTrue(attachment_id.startswith('att_'))
            self.assertIsNotNone(store.attachment(session, attachment_id))

    def test_anthropic_vision_protocol_mounts_read_image_and_projects_base64(self):
        from nova.model.anthropic import anthropic_projection
        config = data()
        channel = config['models']['main']['channel']
        config['channels'][channel]['driver'] = 'native_http'
        config['models']['main']['protocol'] = 'anthropic_messages'
        config['models']['main']['vision'] = True
        write_config(self.config, config)
        args = self.parse()
        model = make_model(args)
        with Store(self.root / 'db') as store:
            session = store.create_session(self.root)
            controller = make_controller(store, session, model, args)
            self.assertIsNotNone(controller.media)
            self.assertIsNotNone(controller.tools.get('read_image'))
            self.assertIsNotNone(controller.tools.get('read_attachment'))
            self.assertIsNotNone(controller.tools.get('export_attachment'))
            from PIL import Image
            image_path = self.root / 'anthro.png'
            Image.new('RGB', (2, 2), 'teal').save(image_path)
            ref = controller.media.attachments.import_bytes(session, image_path.read_bytes(), name='anthro.png')
            plan = controller.media.plan(
                [{'role': 'user', 'content': {'text': 'inspect', 'attachments': [{'artifact_id': ref['id']}]}}],
                {'vision': True},
                session=session,
                budget=10000,
            )
            projected = controller.media.materialize(plan, session=session)
            payload = anthropic_projection(projected)
            parts = payload['messages'][0]['content']
            self.assertEqual(parts[0], {'type': 'text', 'text': 'inspect'})
            self.assertEqual(parts[1]['type'], 'image')
            self.assertEqual(parts[1]['source']['type'], 'base64')
            self.assertEqual(parts[1]['source']['media_type'], 'image/png')
            self.assertTrue(parts[1]['source']['data'])


    def test_diagnostics_are_safe(self):
        args = self.parse()
        with Store(self.root / 'db') as store:
            session = store.create_session(self.root)
            diagnostic = startup(store, session, args)
        self.assertNotIn('synthetic-test-key', str(diagnostic))
        self.assertNotIn('localhost', str(diagnostic))
        self.assertEqual(diagnostic['session'], session)


class ConfigBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_smaller_target_reuses_existing_admission(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = data()
            config['models']['main']['context_window'] = 16000
            folder = write_config(root / 'config', config)
            parser, subs = build_parser()
            args = parse_args(parser, subs, ['--home', str(root / 'state'), 'run',
                '--config-dir', str(folder), '--no-context-notes', '--prompt', 'x' * 80000])
            from nova.model.fake import FakeModel
            model = make_model(args)
            fake = FakeModel([])
            model.generate = fake.generate
            with Store(root / 'db') as store:
                session = store.create_session(root)
                controller = make_controller(store, session, model, args)
                controller.send(args.prompt)
                await controller.drain()
                self.assertEqual(fake.requests, [])
                self.assertEqual(store.runs(session)[0]['status'], 'interrupted')
                await controller.context_manager.aclose()
