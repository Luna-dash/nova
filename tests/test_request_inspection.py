import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from nova.chat import Conversation
from nova.core.types import ModelReply
from nova.model.fake import FakeModel
from nova.prompt import assemble
from nova.request_inspection import preview, recorded, sanitize
from nova.runtime import make_controller
from nova.store.sqlite import Store
from nova.workspaces import open_session


class RequestInspectionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.home = self.root / 'state'
        self.store = Store(self.home / 'state.db')
        self.addCleanup(self.store.close)
        self.args = SimpleNamespace(home=self.home, workspace=self.root, session=None,
            scratch=False, project_rules=None, deny_path=[], max_tokens=500,
            max_steps=8, run_timeout=30, question_timeout=30, no_context_notes=True,
            enable_code_run=False, memory_review_enabled=False)
        self.session = open_session(self.store, self.args)
        self.model = FakeModel([ModelReply(text='done')])
        self.controller = make_controller(self.store, self.session, self.model, self.args)

    async def execute(self, text):
        self.controller.send(text)
        await self.controller.drain()

    async def test_preview_and_chat_do_not_write_or_call_model(self):
        before = self.store.db.total_changes
        result = preview(self.controller)
        self.assertEqual(result['kind'], 'preview')
        env = result['request']['messages'][1]['content']['runtime_environment']
        self.assertEqual(set(env), {'workspace', 'os'})
        self.assertEqual(env['workspace'], str(self.root.resolve()))
        output = []
        Conversation(self.store, self.controller, output.append).submit('/request')
        self.assertEqual(json.loads(output[-1])['kind'], 'preview')
        self.assertEqual(self.store.db.total_changes, before)
        self.assertEqual(self.model.requests, [])

    async def test_recorded_is_original_snapshot_and_session_scoped(self):
        await self.execute('original task')
        record = recorded(self.store, self.session)
        self.assertEqual(record['request']['messages'], list(self.model.requests[0].messages))
        self.assertEqual(record['request']['tools'], list(self.model.requests[0].tools))
        before = self.store.db.total_changes
        self.controller.prompt_environment = lambda _schemas, _guidance: assemble(str(self.root), 'NEW-OS')
        self.assertIn('NEW-OS', json.dumps(preview(self.controller)))
        self.assertNotIn('NEW-OS', json.dumps(recorded(self.store, self.session)))
        self.assertEqual(self.store.db.total_changes, before)
        other = self.store.create_session(str(self.root))
        before = self.store.db.total_changes
        with self.assertRaises(ValueError):
            recorded(self.store, other, record['step'])
        self.assertEqual(self.store.db.total_changes, before)
        output = []
        Conversation(self.store, self.controller, output.append).submit('/request latest')
        self.assertEqual(json.loads(output[-1])['step'], record['step'])

    async def test_cli_export_does_not_recover_or_send(self):
        await self.execute('export task')
        before = self.store.db.total_changes
        result = subprocess.run([sys.executable, '-X', 'utf8', '-m', 'nova',
            '--home', str(self.home), 'request', '--session', self.session],
            capture_output=True, text=True, encoding='utf8',
            env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'src')))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['kind'], 'recorded')
        self.assertEqual(self.store.db.total_changes, before)
        self.assertEqual(len(self.model.requests), 1)

    async def test_preview_uses_context_selection_without_publishing(self):
        from nova.context.manager import ContextManager
        await self.execute('latest task')
        manager = ContextManager(self.store, self.session)
        self.controller.context_manager = manager
        before = self.store.db.total_changes
        with patch.object(manager, '_build_candidate_sync', side_effect=AssertionError('must not publish')):
            result = preview(self.controller)
        self.assertIn('latest task', json.dumps(result))
        self.assertEqual(self.store.db.total_changes, before)

    def test_display_filter_preserves_normal_data_and_hides_images(self):
        value = {'data': {'x': 1}, 'api_key': 'EXAMPLE_CREDENTIAL',
                 'images': [{'media_type': 'image/png', 'data': 'RAW_IMAGE_BYTES'}],
                 'text': 'Authorization: Bearer SECRET_TOKEN data:image/png;base64,YWJj'}
        clean = sanitize(value)
        self.assertEqual(clean['data'], {'x': 1})
        for secret in ('EXAMPLE_CREDENTIAL', 'RAW_IMAGE_BYTES', 'SECRET_TOKEN', 'YWJj'):
            self.assertNotIn(secret, json.dumps(clean))
        self.assertEqual(value['api_key'], 'EXAMPLE_CREDENTIAL')

    def test_protocols_preserve_order_and_keep_data_out_of_system(self):
        from nova.model.oai_chat import messages_for_chat, tools_for_chat
        from nova.model.oai_responses import responses_projection
        from nova.model.anthropic import anthropic_projection
        persona = SimpleNamespace(prompt='ROLE_MARKER', info=lambda: {'id': 'reviewer'})
        tools = [{'name': 'lookup', 'version': '1', 'description': 'LOOKUP_SCHEMA',
                  'parameters': {'type': 'object', 'properties': {}}}]
        prefix = assemble(str(self.root), 'test', [('lookup', ('GUIDE_MARKER',))],
                          persona=persona, project_rules={'text': 'PROJECT_MARKER'})
        messages = prefix.prepend([
            {'role': 'user', 'content': {'note': 'NOTE_MARKER'}},
            {'role': 'assistant', 'content': {'calls': [
                {'id': 'call_1', 'name': 'lookup', 'args': {}}]}},
            {'role': 'tool', 'content': {'call_id': 'call_1', 'name': 'lookup',
                                       'result': {'text': 'RESULT_MARKER'}}},
            {'role': 'user', 'content': {'text': 'LATEST_MARKER'}}])
        chat = {'messages': messages_for_chat(messages), 'tools': tools_for_chat(tools)}
        responses = responses_projection(messages, tools)
        anthropic = anthropic_projection(messages, tools)
        for payload in (chat, responses, anthropic):
            text = json.dumps(payload, ensure_ascii=False)
            for marker in ('ROLE_MARKER', 'GUIDE_MARKER', 'PROJECT_MARKER',
                           'NOTE_MARKER', 'LATEST_MARKER', 'RESULT_MARKER'):
                self.assertEqual(text.count(marker), 1, (marker, payload))
            self.assertLess(text.index('RESULT_MARKER'), text.index('LATEST_MARKER'))
            self.assertEqual(text.count('LOOKUP_SCHEMA'), 1, payload)
        calls = [m for m in chat['messages'] if m.get('tool_calls')]
        results = [m for m in chat['messages'] if m['role'] == 'tool']
        self.assertEqual([c['id'] for m in calls for c in m['tool_calls']], ['call_1'])
        self.assertEqual([m['tool_call_id'] for m in results], ['call_1'])
        for kind in ('function_call', 'function_call_output'):
            self.assertEqual([m['call_id'] for m in responses['input']
                              if m.get('type') == kind], ['call_1'])
        blocks = [b for m in anthropic['messages'] for b in m['content']]
        self.assertEqual([b['id'] for b in blocks if b['type'] == 'tool_use'], ['call_1'])
        self.assertEqual([b['tool_use_id'] for b in blocks
                          if b['type'] == 'tool_result'], ['call_1'])
        systems = [chat['messages'][0], responses['input'][0], anthropic['system']]
        for system in systems:
            text = json.dumps(system)
            self.assertIn('ROLE_MARKER', text)
            self.assertIn('GUIDE_MARKER', text)
            self.assertNotIn('PROJECT_MARKER', text)
            self.assertNotIn('NOTE_MARKER', text)
        without = assemble(str(self.root), 'test', persona=persona).prepend([])
        for payload in (messages_for_chat(without), responses_projection(without),
                        anthropic_projection(without)):
            self.assertNotIn('GUIDE_MARKER', json.dumps(payload))
            self.assertNotIn('LOOKUP_SCHEMA', json.dumps(payload))

    async def test_environment_stays_minimal_across_runs(self):
        self.model.replies.clear()
        self.model.replies.extend([ModelReply('done'), ModelReply('next')])
        with patch('datetime.datetime') as clock:
            clock.now.side_effect = AssertionError('Prompt must not query the clock')
            await self.execute('first')
            await self.execute('second')
        environments = [r.messages[1]['content']['runtime_environment']
                        for r in self.model.requests]
        self.assertEqual(len(environments), 2)
        self.assertEqual(environments[0], environments[1])
        self.assertEqual(set(environments[0]), {'workspace', 'os'})

    def test_executor_availability_without_environment_or_path_disclosure(self):
        disabled = preview(self.controller)['request']
        self.assertNotIn('code_run', [t['name'] for t in disabled['tools']])
        self.args.enable_code_run = True
        for selected, expected in (('/private/runtime/pwsh', 'available'), (None, 'unavailable')):
            with self.subTest(expected=expected), patch(
                    'nova.tools.execution.shutil.which', return_value=selected) as which:
                controller = make_controller(self.store, self.session, self.model, self.args)
                calls = which.call_count
                enabled = preview(controller)['request']
                preview(controller)
                self.assertEqual(which.call_count, calls)
            self.assertEqual(enabled['messages'][1]['content']['runtime_environment'],
                             disabled['messages'][1]['content']['runtime_environment'])
            tool = next(t for t in enabled['tools'] if t['name'] == 'code_run')
            self.assertIn(f'PowerShell {expected} at tool initialization', tool['description'])
            text = json.dumps(enabled)
            self.assertNotIn('/private/runtime/pwsh', text)
            self.assertNotIn(json.dumps(sys.executable)[1:-1], text)

    def test_executor_selection_prefers_pwsh_then_powershell(self):
        from nova.tools.execution import _executable
        with patch('nova.tools.execution.shutil.which', side_effect=lambda n: '/bin/' + n):
            self.assertEqual(_executable('python'), sys.executable)
            self.assertEqual(_executable('powershell'), '/bin/pwsh')
        with patch('nova.tools.execution.shutil.which',
                   side_effect=lambda n: '/bin/powershell' if n == 'powershell' else None):
            self.assertEqual(_executable('powershell'), '/bin/powershell')
