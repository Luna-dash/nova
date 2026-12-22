"""Context threshold adjustment regressions, without credentials or network."""
from model_fixture import cli_config, write_config, data
from dataclasses import asdict
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest

from nova.app import build_parser
from nova.config import parse_args, startup
from nova.context.contracts import ContextBudget, DEFAULT_CONTEXT_TRIGGER
from nova.context.offset import adjusted_budget, resolve_context_trigger, resolve_offset
from nova.model.fake import FakeModel
from nova.model.profiles import parse_model_config, ModelConfigError
from nova.model.resolve import resolve_model, ResolvedModel
from nova.personas import parse_persona, PersonaLibrary
from nova.runtime import make_controller
from nova.store.sqlite import Store
from nova.workspaces import open_session
from test_model_profiles import config_data


class OffsetBudgetTests(unittest.TestCase):
    def test_zero_keeps_original_budget(self):
        budget, diagnostic = adjusted_budget()
        self.assertEqual(budget, ContextBudget.for_model())
        self.assertEqual(budget.trigger, DEFAULT_CONTEXT_TRIGGER)
        self.assertEqual(budget.target, 16000)
        self.assertFalse(diagnostic['window_limited'])

    def test_legacy_signed_offset_shifts_trigger_only_and_keeps_bounded_target(self):
        for offset, expected_target in ((-8000, 14400), (0, 16000), (8000, 17600), (80000, 24000)):
            with self.subTest(offset=offset):
                budget, diagnostic = adjusted_budget(
                    offset=offset, source='persona', window=256000)
                self.assertEqual(budget.trigger, DEFAULT_CONTEXT_TRIGGER + offset)
                self.assertEqual(budget.target, expected_target)
                self.assertEqual((budget.note, budget.output, budget.safety), (2000, 4096, 2048))
                self.assertEqual(diagnostic['source'], 'persona')

    def test_window_contracts_to_safe_ratio_after_trigger_resolution(self):
        budget, diagnostic = adjusted_budget(trigger=88000, window=40000)
        capacity = 40000 - 4096 - 2048
        self.assertTrue(diagnostic['window_limited'])
        self.assertEqual(diagnostic['requested']['trigger'], 88000)
        self.assertEqual(budget.trigger, int(capacity * 0.85))
        self.assertLess(budget.target, budget.prepare)
        self.assertLess(budget.prepare, budget.trigger)

    def test_invalid_adjustment_fails(self):
        for offset in (True, 1.5, '8000', -75000, -80000):
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                adjusted_budget(offset=offset)

    def test_opt_in_trigger_precedence_cli_over_persona_over_model_over_config_over_default(self):
        persona = NS(context_trigger=100000, context_offset=None)
        model = NS(context_trigger=160000)
        args = NS(context_trigger=90000, config_sources={'context_trigger': 'config'}, cli_options=set())
        self.assertEqual(resolve_context_trigger(args, persona, model)[:2], (100000, 'persona'))
        self.assertEqual(resolve_context_trigger(args, NS(), model)[:2], (160000, 'model'))
        self.assertEqual(resolve_context_trigger(args, NS(), NS())[:2], (90000, 'config'))
        args.cli_options = {'context_trigger'}
        self.assertEqual(resolve_context_trigger(args, persona, model)[:2], (90000, 'cli'))
        self.assertEqual(resolve_context_trigger(NS(), NS(), NS())[:2], (DEFAULT_CONTEXT_TRIGGER, 'default'))

    def test_legacy_offset_precedence_and_zero(self):
        persona, model = NS(context_offset=3), NS(context_offset=4)
        args = NS(context_offset=5, config_sources={'context_offset': 'config'})
        self.assertEqual(resolve_offset(args, persona, model), (3, 'persona'))
        self.assertEqual(resolve_offset(args, persona, NS(context_offset=0)), (3, 'persona'))
        self.assertEqual(resolve_offset(args, persona, NS()), (3, 'persona'))
        self.assertEqual(resolve_offset(args, NS(context_offset=0), NS()), (0, 'persona'))
        self.assertEqual(resolve_offset(args, NS(), NS()), (5, 'config'))
        args.cli_options = {'context_offset'}
        self.assertEqual(resolve_offset(args, persona, model), (5, 'cli'))
        args.context_offset = 0
        self.assertEqual(resolve_offset(args, persona, model), (0, 'cli'))
        args.cli_options = set()
        self.assertEqual(resolve_offset(args, NS(), NS()), (0, 'config'))
        self.assertEqual(resolve_offset(NS(), NS(), NS()), (0, 'default'))

    def test_persona_type_and_export(self):
        data = dict(id='writer', name='Writer', prompt='Work.')
        for value in (-8000, 0, 8000):
            persona = parse_persona({**data, 'context_offset': value}, 'test')
            self.assertEqual(persona.info()['context_offset'], value)
        for value in (48000, 120000):
            persona = parse_persona({**data, 'context_trigger': value}, 'test')
            self.assertEqual(persona.info()['context_trigger'], value)
        for value in (True, '8000', 1.5):
            with self.assertRaises(ValueError):
                parse_persona({**data, 'context_offset': value}, 'test')
        for value in (True, '120000', 1.5, 1000, -1):
            with self.assertRaises(ValueError):
                parse_persona({**data, 'context_trigger': value}, 'test')

    def test_model_supports_opt_in_context_trigger_and_excludes_offset_and_safety(self):
        cfg = config_data()
        cfg['models']['fast']['context_window'] = 200000
        cfg['models']['fast']['context_trigger'] = 150000
        spec = resolve_model(parse_model_config(cfg))
        self.assertEqual(spec.context_trigger, 150000)
        self.assertEqual(ResolvedModel(**asdict(spec)), spec)
        # context_trigger exceeding context_window or below minimum fails validation.
        for bad in (0, 2000, 250000, True, '150000'):
            bad_cfg = config_data()
            bad_cfg['models']['fast']['context_window'] = 200000
            bad_cfg['models']['fast']['context_trigger'] = bad
            with self.subTest(bad=bad), self.assertRaises(ModelConfigError):
                parse_model_config(bad_cfg)
        for field in ('context_offset', 'context_safety', 'output_reserve'):
            bad_cfg = config_data()
            bad_cfg['models']['fast'][field] = 8000
            with self.subTest(field=field), self.assertRaises(ModelConfigError):
                parse_model_config(bad_cfg)


class OffsetIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / 'home'
        self.store = Store(self.home / 'state.db')
        self.addCleanup(self.store.close)

    def args(self, *extra):
        return parse_args(*build_parser(), argv=['--home', str(self.home), 'run',
            '--workspace', str(self.root), *cli_config(self.root), '--prompt', 'hello',
            '--no-context-notes', *extra])

    def test_runtime_and_diagnostic(self):
        args = self.args('--context-trigger', '96000')
        session = open_session(self.store, args)
        controller = make_controller(self.store, session, FakeModel([]), args)
        diagnostic = startup(self.store, session, args,
                             context_manager=controller.context_manager)['context_budget']
        self.assertEqual(diagnostic['source'], 'cli')
        self.assertEqual(diagnostic['effective']['trigger'], 96000)
        self.assertNotIn('context_offset', self.store.session_info(session))
        self.assertIsNotNone(controller)

    def test_runtime_persona_model_and_cli_trigger_precedence(self):
        source = self.root / 'writer.toml'
        source.write_text('id="writer"\nname="Writer"\nprompt="Work."\ncontext_trigger=100000\n', encoding='utf8')
        PersonaLibrary(self.root / 'fixture-config').put(source)
        session = open_session(self.store, self.args())
        self.store.bind_persona(session, 'writer')
        for model_trigger, cli, expected, origin in (
                (160000, (), 100000, 'persona'),
                (None, (), 100000, 'persona'),
                (160000, ('--context-trigger', '64000'), 64000, 'cli')):
            with self.subTest(model_trigger=model_trigger, cli=cli):
                args = self.args(*cli)
                model = FakeModel([])
                model.spec = NS(context_trigger=model_trigger, output_reserve=4096,
                                context_window=256000, context_safety=2048, vision=False)
                controller = make_controller(self.store, session, model, args)
                diagnostic = startup(self.store, session, args,
                                     context_manager=controller.context_manager)['context_budget']
                self.assertEqual(diagnostic['source'], origin)
                self.assertEqual(diagnostic['effective']['trigger'], expected)

        # Default general persona (no context_trigger) honors model opt-in context_trigger.
        session_default = open_session(self.store, self.args())
        model = FakeModel([])
        model.spec = NS(context_trigger=160000, output_reserve=4096,
                        context_window=256000, context_safety=2048, vision=False)
        controller = make_controller(self.store, session_default, model, self.args())
        diagnostic = startup(self.store, session_default, self.args(),
                             context_manager=controller.context_manager)['context_budget']
        self.assertEqual(diagnostic['source'], 'model')
        self.assertEqual(diagnostic['effective']['trigger'], 160000)
        self.assertEqual(diagnostic['effective']['target'], 24000)

    def test_session_override_removed(self):
        session = open_session(self.store, self.args())
        self.assertNotIn('context_offset', self.store.session_info(session))
        self.assertFalse(hasattr(self.store, 'set_context_offset'))
        tables = {row[0] for row in self.store.db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertNotIn('session_context_settings', tables)
        parser, _ = build_parser()
        self.assertNotIn('context-budget', parser.format_help())

    def test_legacy_session_override_ignored_on_reopen(self):
        session = open_session(self.store, self.args())
        self.store.db.execute('CREATE TABLE session_context_settings ('
                              'session_id TEXT PRIMARY KEY, context_offset INTEGER NOT NULL)')
        self.store.db.execute('INSERT INTO session_context_settings VALUES (?, ?)',
                              (session, 8000))
        other = Store(self.home / 'state.db')
        try:
            args = self.args()
            self.assertNotIn('context_offset', other.session_info(session))
            controller = make_controller(other, session, FakeModel([]), args)
            diagnostic = startup(other, session, args,
                                 context_manager=controller.context_manager)['context_budget']
            self.assertEqual(diagnostic['source'], 'default')
            self.assertEqual(diagnostic['offset'], 0)
            self.assertEqual(diagnostic['effective']['trigger'], DEFAULT_CONTEXT_TRIGGER)
            self.assertEqual(other.db.execute(
                'SELECT context_offset FROM session_context_settings').fetchone()[0], 8000)
        finally:
            other.close()

    def test_persona_file_roundtrip(self):
        library = PersonaLibrary(self.home)
        source = self.root / 'writer.toml'
        source.write_text('id="writer"\nname="Writer"\nprompt="Work."\ncontext_trigger=120000\n', encoding='utf8')
        library.put(source)
        self.assertEqual(library.get('writer').context_trigger, 120000)

    def test_config_default_and_cli_override(self):
        config = data()
        config['context_offset'] = -8000
        path = write_config(self.root / 'config', config)
        argv = ['--config-dir', str(path), 'run', '--workspace', str(self.root), '--prompt', 'hi']
        args = parse_args(*build_parser(), argv=argv)
        self.assertEqual(resolve_offset(args, NS()), (-8000, 'config'))
        args = parse_args(*build_parser(), argv=[*argv, '--context-offset', '0'])
        self.assertEqual(resolve_offset(args, NS()), (0, 'cli'))


if __name__ == '__main__':
    unittest.main()
