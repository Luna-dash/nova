"""Recoverable output: no network or credentials; exercises real native execution."""
import asyncio
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nova.core.types import ToolContext
from nova.model.context_optimizer import resolve_context_optimizer
from nova.model.oai_chat import messages_for_chat, OAIChatConfig
from nova.model.oai_responses import messages_for_responses
from nova.runtime import make_controller
from nova.store.sqlite import Store
from nova.tools.execution import execute_code
from nova.tools.output import OutputCapture, output_tools


def conversation(result):
    return [
        {'role': 'assistant', 'content': {'text': '', 'calls': [
            {'id': 'c1', 'name': 'code_run', 'args': {'script': 'pass'}}]}},
        {'role': 'tool', 'content': {'call_id': 'c1', 'state': 'failed',
                                   'effect': 'unknown', 'result': result}},
    ]


class OutputPluginTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / 'state.db'
        self.store = Store(self.db)
        self.addCleanup(lambda: self.store.close())
        self.session = self.store.create_session(str(self.root))
        self.ctx = ToolContext(self.root, asyncio.Event(), call_id='c1')

    def capture(self, text='甲' * 7000):
        cap = OutputCapture(self.store, self.session, 'c1')
        cap.feed('stdout', text)
        return cap.finish()

    async def test_archive_unicode_paging_search_and_session_isolation(self):
        text = '甲' * 7000 + 'NEEDLE' + '尾' * 100
        archive = self.capture(text)['output_archive']
        tool = output_tools(self.store, self.session)[0]
        self.assertFalse(tool.may_have_effect)
        page = (await tool.execute({'output_id': archive['output_id'], 'limit': 37}, self.ctx)).content
        self.assertEqual(page['text'], text[:37])
        self.assertEqual(page['next_offset'], 37)
        hit = (await tool.execute({'output_id': archive['output_id'], 'query': 'NEEDLE'}, self.ctx)).content
        self.assertIn('NEEDLE', hit['text'])
        self.assertTrue(hit['found'])
        miss = (await tool.execute({'output_id': archive['output_id'], 'query': 'missing'}, self.ctx)).content
        self.assertFalse(miss['found'])
        other = self.store.create_session(str(self.root))
        denied = await output_tools(self.store, other)[0].execute({'output_id': archive['output_id']}, self.ctx)
        self.assertFalse(denied.success)
        self.store.close()
        self.store = Store(self.db)
        self.assertEqual(self.store.code_output(self.session, archive['output_id'])['streams']['stdout'], text)

    async def test_tiny_search_page_exposes_match_offset(self):
        archive = self.capture('x' * 7000 + 'needle')['output_archive']
        hit = (await output_tools(self.store, self.session)[0].execute(
            {'output_id': archive['output_id'], 'query': 'needle', 'limit': 1}, self.ctx)).content
        self.assertTrue(hit['found'])
        self.assertEqual(hit['match_offset'], 7000)
        self.assertEqual(hit['text'], 'n')

    async def test_text_continuation_and_overlapping_search_use_distinct_offsets(self):
        text = '甲😀' * 3500 + 'ababa' + '尾' * 100
        archive = self.capture(text)['output_archive']
        tool = output_tools(self.store, self.session)[0]
        args = {'output_id': archive['output_id'], 'query': 'aba', 'limit': 12}
        hit = (await tool.execute(args, self.ctx)).content
        self.assertEqual(hit['match_offset'], 7000)
        next_hit = (await tool.execute({**args, 'offset': hit['match_offset'] + 1}, self.ctx)).content
        self.assertEqual(next_hit['match_offset'], 7002)
        page = (await tool.execute({'output_id': archive['output_id'],
            'offset': hit['next_offset'], 'limit': 12}, self.ctx)).content
        self.assertEqual(page['text'], text[hit['next_offset']:hit['next_offset'] + 12])
        end = (await tool.execute({'output_id': archive['output_id'],
            'offset': len(text) + 1}, self.ctx)).content
        self.assertEqual(end['text'], '')
        self.assertIsNone(end['next_offset'])

    def test_projection_requires_archive_at_capture_threshold(self):
        view = resolve_context_optimizer(plugins=['output'])
        for size in (2001, 6000, 6001):
            with self.subTest(size=size):
                result = {'stdout': 'x' * size, **self.capture('x' * size)}
                history = conversation(result)
                projected = view.prepare(history).messages[-1]['content']['result']
                if size <= 6000:
                    self.assertNotIn('output_archive', result)
                    self.assertEqual(projected, result)
                else:
                    self.assertIn('output_archive', result)
                    self.assertLess(len(projected['stdout']), size)

    def test_limits_incomplete_source_and_save_failure(self):
        with patch('nova.tools.output.CAPTURE_CHARS', 6500):
            archive = self.capture('x' * 8000)['output_archive']
        self.assertFalse(archive['complete'])
        self.assertEqual(archive['saved_chars']['stdout'], 6500)
        self.assertEqual(archive['observed_chars']['stdout'], 8000)
        cap = OutputCapture(self.store, self.session, 'c2')
        cap.feed('stderr', 'e' * 7000)
        self.assertFalse(cap.finish(source_complete=False)['output_archive']['complete'])
        with patch('nova.tools.output.SESSION_CHARS', 1):
            self.assertIn('output_archive_error', self.capture())
        self.assertEqual(self.capture('short'), {})

    def test_projection_pure_preserves_status_and_adapters_agree(self):
        result = {'stdout': 'x' * 8000, 'stderr': 'ERROR' * 1000,
                  'returncode': 7, 'reason': 'exited', 'truncated': False,
                  **self.capture('x' * 8000)}
        history = conversation(result)
        before = copy.deepcopy(history)
        view = resolve_context_optimizer(plugins=['json', 'output'])
        self.assertEqual(view.plugin_names, ('output', 'json'))
        prepared = view.prepare(history)
        content = json.loads(prepared.messages[-1]['content'])
        self.assertEqual(content['state'], 'failed')
        self.assertEqual(content['effect'], 'unknown')
        self.assertEqual(content['result']['returncode'], 7)
        self.assertEqual(content['result']['output_archive'], result['output_archive'])
        self.assertLess(len(content['result']['stdout']), 2000)
        self.assertEqual(history, before)
        self.assertEqual(view.prepare(history), prepared)
        self.assertTrue(view.capabilities.lossy)
        chat = messages_for_chat(history, view)
        responses = messages_for_responses(history, view)
        self.assertIn('output_read', str(chat))
        self.assertIn('output_read', str(responses))
        self.assertLess(len(json.dumps(chat)), len(json.dumps(messages_for_chat(history, 'off'))))

    def test_generic_archive_projection_is_bounded_and_does_not_mutate_history(self):
        archive = self.capture()['output_archive']
        history = conversation({'preview': 'x' * 12000, 'output_archive': archive,
                                'status': 'completed', 'effect': 'confirmed'})
        history[0]['content']['calls'][0]['name'] = 'report_read'
        original = copy.deepcopy(history)
        view = resolve_context_optimizer(plugins=['output'])
        prepared = view.prepare(history).messages
        result = prepared[-1]['content']['result']
        self.assertLess(len(result['preview']), 2100)
        self.assertEqual(result['output_archive'], archive)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['effect'], 'confirmed')
        self.assertEqual(history, original)
        self.assertEqual(view.prepare(prepared).messages, prepared)

    def test_default_off_and_missing_archive_fall_back(self):
        history = conversation({'stdout': 'x' * 8000})
        default = resolve_context_optimizer()
        self.assertNotIn('output', default.plugin_names)
        self.assertFalse(default.prepare(history).handled)
        view = resolve_context_optimizer(plugins=['output'])
        self.assertEqual(view.mode, 'off')
        self.assertEqual(view.prepare(history).messages[-1]['content'], history[-1]['content'])
        self.assertFalse(resolve_context_optimizer(plugins=[]).prepare(history).handled)

    def test_projection_preserves_archive_completeness_and_tail(self):
        view = resolve_context_optimizer(plugins=['output'])
        for complete in (True, False):
            with self.subTest(complete=complete):
                result = {'stdout': 'HEAD' + 'x' * 5000 + 'TAIL',
                          'stderr': 'error', 'exit_code': 3,
                          'output_archive': {'output_id': 'fixture', 'read_tool': 'output_read',
                                             'complete': complete}}
                history = conversation(result)
                projected = view.prepare(history).messages[-1]['content']['result']
                self.assertTrue(projected['stdout'].startswith('HEAD'))
                self.assertTrue(projected['stdout'].endswith('TAIL'))
                expected = 'archive complete' if complete else 'archive partial'
                self.assertIn(expected, projected['stdout'])
                self.assertIn(expected, projected['output_view']['notice'])
                if not complete:
                    self.assertIn('unsaved text unavailable', projected['stdout'])
                self.assertEqual(projected['stderr'], 'error')
                self.assertEqual(projected['exit_code'], 3)
                self.assertEqual(history, conversation(result))

    async def test_real_execution_archive_and_failure_status(self):
        result = await execute_code({'script': "import sys; print('x'*110000); print('ERR',file=sys.stderr); sys.exit(3)"},
                                    self.ctx, capture_factory=lambda cid: OutputCapture(self.store, self.session, cid))
        self.assertFalse(result.success)
        self.assertEqual(result.content['exit_code'], 3)
        archive = result.content['output_archive']
        saved = self.store.code_output(self.session, archive['output_id'])
        self.assertEqual(saved['streams']['stdout'], 'x' * 110000 + '\r\n' if __import__('os').name == 'nt' else 'x' * 110000 + '\n')
        self.assertEqual(saved['streams']['stderr'], 'ERR\r\n' if __import__('os').name == 'nt' else 'ERR\n')
        self.assertTrue(archive['complete'])
        self.assertLess(len(json.dumps(result.content)), 100000)

    async def test_runtime_capture_and_retrieval_survive_projection_disable(self):
        model = SimpleNamespace(config=OAIChatConfig(model='fixture', max_tokens=1024))
        def controller(plugins):
            args = SimpleNamespace(workspace=self.root, home=self.root/'home', deny_path=[],
                max_steps=8, run_timeout=10, question_timeout=10, max_tokens=1024,
                no_usage=True, no_context_notes=True, enable_code_run=True, context_plugins=plugins)
            return make_controller(self.store, self.session, model, args)
        enabled = controller(['output'])
        tool = enabled.tools.get('code_run')
        result = await tool.execute({'script': "print('a'*7000)"}, self.ctx)
        self.assertIn('output_archive', result.content)
        disabled = controller([])
        result_off = await disabled.tools.get('code_run').execute(
            {'script': "print('b'*45000 + 'MIDDLE_EVIDENCE' + 'c'*45000)"}, self.ctx)
        archive = result_off.content['output_archive']
        self.assertTrue(archive['complete'])
        saved = self.store.code_output(self.session, archive['output_id'])
        self.assertEqual(saved['streams']['stdout'].rstrip('\r\n'),
                         'b'*45000 + 'MIDDLE_EVIDENCE' + 'c'*45000)
        middle = await disabled.tools.get('output_read').execute(
            {'output_id': archive['output_id'], 'query': 'MIDDLE_EVIDENCE', 'limit': 100}, self.ctx)
        self.assertIn('MIDDLE_EVIDENCE', middle.content['text'])
        restored = await disabled.tools.get('output_read').execute(
            {'output_id': result.content['output_archive']['output_id'], 'limit': 10}, self.ctx)
        self.assertEqual(restored.content['text'], 'a' * 10)

    async def test_output_read_matches_mode_case_insensitive_and_regex_navigation(self):
        lines = [f'line {i:04d}: routine ok ' + ('x' * 40) for i in range(1, 401)]
        lines[9] = 'line 0010: Fatal Error in module alpha'
        lines[199] = 'line 0200: AssertionError: expected 1 == 2'
        lines[349] = 'line 0350: FATAL error in cleanup'
        raw = '\n'.join(lines) + '\n'
        archive = self.capture(raw)['output_archive']
        tool = output_tools(self.store, self.session)[0]

        hits = (await tool.execute({
            'output_id': archive['output_id'],
            'mode': 'matches',
            'query': r'fatal error|assertionerror',
            'regex': True,
            'case_sensitive': False,
            'max_matches': 2,
        }, self.ctx)).content
        self.assertTrue(hits['found'])
        self.assertEqual(hits['match_count'], 2)
        self.assertTrue(hits['truncated'])
        self.assertEqual([m['line'] for m in hits['matches']], [10, 200])
        self.assertIsNotNone(hits['next_offset'])

        hits2 = (await tool.execute({
            'output_id': archive['output_id'],
            'mode': 'matches',
            'query': r'fatal error|assertionerror',
            'regex': True,
            'case_sensitive': False,
            'offset': hits['next_offset'],
        }, self.ctx)).content
        self.assertEqual([m['line'] for m in hits2['matches']], [350])
        self.assertFalse(hits2['truncated'])
        self.assertIsNone(hits2['next_offset'])

        # Jump straight to the second hit's exact offset in page mode.
        target_offset = hits['matches'][1]['offset']
        page = (await tool.execute({
            'output_id': archive['output_id'],
            'offset': target_offset,
            'limit': 80,
        }, self.ctx)).content
        self.assertTrue(page['text'].startswith('AssertionError: expected 1 == 2'))

        bad_re = await tool.execute({
            'output_id': archive['output_id'],
            'mode': 'matches',
            'query': '[unclosed',
            'regex': True,
        }, self.ctx)
        self.assertFalse(bad_re.success)
        self.assertEqual(bad_re.content['code'], 'invalid_regex')

        no_query = await tool.execute({'output_id': archive['output_id'], 'mode': 'matches'}, self.ctx)
        self.assertFalse(no_query.success)
        self.assertEqual(no_query.content['code'], 'query_required')


if __name__ == '__main__':
    unittest.main()
