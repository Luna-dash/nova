"""Persona library, session binding and run freeze regressions; no network."""
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nova.personas import PersonaLibrary
from nova.workspaces import open_session
from nova.runtime import make_model, make_controller
from nova.model.fake import FakeModel
from nova.core.types import ModelReply, ToolCall
from nova.tools.registry import Tool
from nova.store.sqlite import Store
from nova.model.profiles import parse_model_config
from test_model_profiles import config_data


class PersonaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / 'home'
        self.library = PersonaLibrary(self.home)
        self.store = Store(self.home / 'state.db')
        self.addCleanup(self.store.close)

    def args(self, **kw):
        data = dict(home=self.home, workspace=self.root, session=None, scratch=False,
                    persona=None, main_model=None, config_dir=self.home, model='original',
                    base_url='http://localhost:12345/v1', api_key_env='TEST_KEY',
                    max_tokens=1024, no_usage=True, deny_path=[], max_steps=8,
                    run_timeout=10, question_timeout=10, no_context=True, enable_code_run=False,
                    memory_review_enabled=False)
        data.update(kw)
        return SimpleNamespace(**data)

    def put(self, prompt='role-one', **kw):
        data = dict(id='writer', name='Writer', prompt=prompt)
        data.update(kw)
        source = self.root / 'import.toml'
        source.write_text('\n'.join(f'{k} = {json.dumps(v)}' for k, v in data.items()), encoding='utf-8')
        return self.library.put(source, replace=True)

    def test_builtin_general_is_concise_and_used_by_fallback(self):
        from nova.personas import DEFAULT_PROMPT
        from nova.prompt import assemble
        persona = self.library.get('general')
        self.assertEqual(self.library.default_id(), 'general')
        self.assertEqual(persona.name, '全能助手')
        self.assertEqual(persona.prompt, DEFAULT_PROMPT)
        self.assertLessEqual(len(DEFAULT_PROMPT), 350)
        fallback = assemble(str(self.root), 'test').prepend([])[0]['content']['text']
        explicit = assemble(str(self.root), 'test', persona=persona).prepend([])[0]['content']['text']
        self.assertEqual(fallback, explicit)
        self.assertEqual(explicit.count(DEFAULT_PROMPT), 1)
        custom = assemble(str(self.root), 'test', persona=self.put()).prepend([])[0]['content']['text']
        self.assertNotIn(DEFAULT_PROMPT, custom)
        self.assertIn('role-one', custom)

    def test_default_general_reaches_recorded_request_without_granting_tools(self):
        from nova.personas import DEFAULT_PROMPT
        args = self.args()
        session = open_session(self.store, args)
        controller = make_controller(self.store, session, FakeModel([ModelReply('done')]), args)
        async def execute():
            controller.send('hello')
            await controller.drain()
        with patch.object(self.store, 'start_step', wraps=self.store.start_step) as capture:
            asyncio.run(execute())
        self.assertEqual(capture.call_count, 1)
        request = capture.call_args.args[1]
        self.assertEqual(request['persona']['id'], 'general')
        self.assertEqual(request['persona']['name'], '全能助手')
        self.assertEqual(request['messages'][0]['content']['text'].count(DEFAULT_PROMPT), 1)
        self.assertIsNone(controller.tools.get('code_run'))

    def test_builtin_user_override_and_invalid_override_fail_closed(self):
        self.put('custom-full-role', id='xiaomajiang')
        self.assertEqual(self.library.get('xiaomajiang').prompt, 'custom-full-role')
        self.assertEqual([p['id'] for p in self.library.list()].count('xiaomajiang'), 1)
        with self.assertRaisesRegex(ValueError, 'already exists'):
            self.library.put(self.root / 'import.toml')
        self.library.set_default('xiaomajiang')
        self.assertEqual(self.library.default_id(), 'xiaomajiang')
        (self.library.root / 'xiaomajiang.toml').write_text('invalid = [', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.library.get('xiaomajiang')

    def test_xiaomajiang_full_prompt_in_each_tool_loop_request(self):
        persona = self.library.get('xiaomajiang')
        args = self.args(persona='xiaomajiang')
        session = open_session(self.store, args)
        model = FakeModel([ModelReply('checking', (ToolCall('noop-1', 'noop', {}),)), ModelReply('done')])
        controller = make_controller(self.store, session, model, args)
        async def noop(values, context):
            return {'ok': True}
        controller.tools._tools['noop'] = Tool('noop', noop, may_have_effect=False)
        async def execute():
            controller.send('hello')
            await controller.drain()
        with patch.object(self.store, 'start_step', wraps=self.store.start_step) as capture:
            asyncio.run(execute())
        self.assertEqual(capture.call_count, 2)
        for call in capture.call_args_list:
            request = call.args[1]
            self.assertEqual(request['persona']['id'], 'xiaomajiang')
            self.assertEqual(request['messages'][0]['content']['text'].count(persona.prompt), 1)
        self.assertIsNone(controller.tools.get('code_run'))

    def test_library_validation_and_explicit_replace(self):
        first = self.put(description='text')
        self.assertEqual(self.library.get('writer'), first)
        with self.assertRaisesRegex(ValueError, 'already exists'):
            self.library.put(self.root / 'import.toml')
        with self.assertRaises(ValueError):
            self.library.get('../escape')
        for extra in ({'tools': ['code_run']}, {'id': 'default'}, {'id': 'general'}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.put(**extra)
        with self.assertRaises(ValueError):
            self.library.get('missing')

    def test_default_only_changes_new_sessions(self):
        self.put()
        self.library.set_default('writer')
        session = open_session(self.store, self.args())
        self.library.set_default('general')
        resumed = open_session(self.store, self.args(session=session, workspace=None))
        self.assertEqual(session, resumed)
        self.assertEqual(self.store.session_info(session)['persona_id'], 'writer')
        new = open_session(self.store, self.args())
        self.assertEqual(self.store.session_info(new)['persona_id'], 'general')
        with self.assertRaisesRegex(ValueError, 'conflicts'):
            open_session(self.store, self.args(session=session, workspace=None, persona='general'))
        (self.home / 'personas/writer.toml').unlink()
        with self.assertRaises(ValueError):
            open_session(self.store, self.args(session=session, workspace=None))

    def test_model_is_frozen_for_existing_session(self):
        from model_fixture import write_config
        write_config(self.home)
        session = open_session(self.store, self.args())
        model = make_model(self.args(), store=self.store, session=session)
        again = make_model(self.args(model='changed'), store=self.store, session=session)
        self.assertEqual(model.spec, again.spec)
        self.assertEqual(again.binding_source, 'global')

    def test_profile_priority_and_persona_edits_do_not_rebind_model(self):
        self.put(model='deep')
        config = parse_model_config(config_data())
        with patch('nova.model.profiles.load_model_config', return_value=config):
            args = self.args(persona='writer', config_dir=self.home)
            session = open_session(self.store, args)
            model = make_model(args, store=self.store, session=session)
            self.assertEqual(model.spec.profile_id, 'deep')
            self.assertEqual(model.binding_source, 'persona')
            self.put(model='fast')
            again = make_model(args, store=self.store, session=session)
            self.assertEqual(again.spec, model.spec)
            explicit = self.args(persona='writer', main_model='note', config_dir=self.home)
            other = open_session(self.store, explicit)
            self.assertEqual(make_model(explicit, store=self.store, session=other).spec.profile_id, 'note')
            with self.assertRaisesRegex(ValueError, 'conflicts'):
                make_model(self.args(main_model='fast', config_dir=self.home),
                           store=self.store, session=session)

    def test_run_freezes_persona_then_next_run_reloads(self):
        self.put()
        args = self.args(persona='writer')
        session = open_session(self.store, args)
        model = FakeModel([ModelReply('edit', (ToolCall('edit-1', 'edit', {}),)), ModelReply('done'), ModelReply('next')])
        controller = make_controller(self.store, session, model, args)
        async def edit(values, context):
            self.put('role-two')
            return {'ok': True}
        controller.tools._tools['edit'] = Tool('edit', edit, may_have_effect=False)
        snapshots = []
        real = self.store.start_step
        def capture(run, request, *, input_ids=()):
            snapshots.append(json.loads(json.dumps(request)))
            return real(run, request, input_ids=input_ids)
        self.store.start_step = capture
        async def execute(text):
            controller.send(text)
            await controller.drain()
        asyncio.run(execute('first'))
        self.assertEqual(len(snapshots), 2)
        self.assertEqual(snapshots[0]['persona'], snapshots[1]['persona'])
        self.assertIn('role-one', snapshots[1]['messages'][0]['content']['text'])
        asyncio.run(execute('second'))
        self.assertNotEqual(snapshots[0]['persona']['sha256'], snapshots[-1]['persona']['sha256'])
        self.assertIn('role-two', snapshots[-1]['messages'][0]['content']['text'])
        self.assertIsNone(controller.tools.get('code_run'))

    def test_cli_personas_uses_config_dir_not_home(self):
        import io
        from contextlib import redirect_stdout
        from nova.app import main
        separate_cfg = self.root / 'separate_config'
        separate_cfg.mkdir()
        source = self.root / 'cfg_role.toml'
        source.write_text('id = "cfg-role"\nname = "Config Role"\nprompt = "from-config-dir"\n', encoding='utf-8')
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(['--home', str(self.home), '--config-dir', str(separate_cfg), 'personas', 'import', str(source)])
        self.assertEqual(rc, 0)
        self.assertTrue((separate_cfg / 'personas' / 'cfg-role.toml').exists())
        self.assertFalse((self.home / 'personas' / 'cfg-role.toml').exists())
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            rc2 = main(['--home', str(self.home), '--config-dir', str(separate_cfg), 'personas', 'list'])
        self.assertEqual(rc2, 0)
        payload = json.loads(buf2.getvalue())
        self.assertIn('cfg-role', [p['id'] for p in payload['personas']])
