import copy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from nova.app import build_parser
from nova.config import parse_args
from nova.core.types import ModelRequest
from nova.model.context_optimizer import (
    ContextOptimizer, TransformResult, prepare_model_request, resolve_context_optimizer,
)
from nova.model.oai_chat import messages_for_chat
from nova.model.oai_responses import (
    messages_for_responses,
)
from nova.runtime import make_controller, make_model
from nova.store.sqlite import Store


def conversation(content=None, tool_name='search_text'):
    if content is None:
        content = {'state': 'succeeded', 'result': {'text': '中文 x', 'n': 2}}
    return [
        {'role': 'assistant', 'content': {'text': '', 'calls': [
            {'id': 'call-1', 'name': tool_name, 'args': {}}]}},
        {'role': 'tool', 'content': dict(content, call_id='call-1')},
    ]


class RecordingPlugin:
    name = 'recording-test'
    phase = 'message'

    def __init__(self):
        self.seen = []

    def transform_message(self, message, *, tool_name=None):
        if message.get('role') == 'tool':
            self.seen.append((type(message.get('content')), tool_name))
        return TransformResult(message, applied=False, reason='observed')


class FailingPlugin:
    name = 'failing-test'
    phase = 'message'

    def transform_message(self, message, *, tool_name=None):
        if message.get('role') != 'tool':
            return None
        raise RuntimeError('injected plugin failure')


class ContextOptimizerTests(unittest.TestCase):
    def test_omitted_plugins_preserve_legacy_bytes(self):
        messages = conversation()
        view = resolve_context_optimizer()
        self.assertEqual(messages_for_chat(messages, view), messages_for_chat(messages, 'off'))
        self.assertEqual(messages_for_responses(messages, view),
                         messages_for_responses(messages, 'off'))
        self.assertFalse(view.prepare(messages).handled)

    def test_explicit_json_enables_compact_on_both_adapters_without_mutation(self):
        messages = conversation()
        before = copy.deepcopy(messages)
        view = resolve_context_optimizer(plugins=['json'])
        self.assertTrue(view.enabled)
        self.assertEqual(view.mode, 'compact')
        self.assertEqual(messages_for_chat(messages, view),
                         messages_for_chat(messages, 'compact'))
        self.assertEqual(messages_for_responses(messages, view),
                         messages_for_responses(messages, 'compact'))
        self.assertEqual(messages, before)
        self.assertEqual(view.plugin_names, ('json',))

    def test_empty_plugin_list_disables_even_a_legacy_table_mode(self):
        messages = conversation()
        view = resolve_context_optimizer('table', plugins=[])
        self.assertFalse(view.enabled)
        self.assertFalse(view.prepare(messages).handled)
        self.assertEqual(messages_for_chat(messages, view), messages_for_chat(messages, 'off'))
        self.assertEqual(messages_for_responses(messages, view),
                         messages_for_responses(messages, 'off'))

    def test_attachment_projection_matches_legacy_chat_and_responses(self):
        ref = {'projection': 'image', 'media_type': 'image/png',
               'data': 'AA==', 'detail': 'low'}
        messages = conversation({
            'state': 'succeeded',
            'result': {'text': '中文 x', 'attachments': [ref]},
            'attachments': [ref],
        })
        before = copy.deepcopy(messages)
        for mode in ('off', 'compact', 'table'):
            view = resolve_context_optimizer(mode)
            self.assertEqual(messages_for_chat(messages, view),
                             messages_for_chat(messages, mode))
            self.assertEqual(messages_for_responses(messages, view),
                             messages_for_responses(messages, mode))
        self.assertEqual(messages, before)

    def test_child_plugins_run_before_json_and_receive_call_names(self):
        messages = conversation()
        child = RecordingPlugin()
        view = ContextOptimizer(plugins=[child], tool_result_view='compact')
        prepared = view.prepare(messages)
        self.assertTrue(prepared.handled)
        self.assertEqual(child.seen, [(dict, 'search_text')])
        self.assertIsInstance(prepared.messages[-1]['content'], str)
        self.assertEqual(prepared.messages[-1]['content'],
                         messages_for_chat(messages, 'compact')[-1]['content'])

    def test_child_failure_falls_back_and_json_still_runs(self):
        messages = conversation()
        view = ContextOptimizer(plugins=[FailingPlugin()], tool_result_view='compact')
        prepared = view.prepare(messages)
        self.assertTrue(prepared.handled)
        self.assertEqual(prepared.report.fallback_count, 1)
        self.assertEqual(prepared.messages[-1]['content'],
                         messages_for_chat(messages, 'compact')[-1]['content'])
        self.assertEqual(messages_for_chat(messages, view),
                         messages_for_chat(messages, 'compact'))

    def test_transactional_history_stage_discards_poisoned_candidates(self):
        original = conversation()
        snapshot = copy.deepcopy(original)

        class Poison:
            name = 'poison'
            phase = 'history'

            def transform_history(self, messages):
                messages[0]['content']['text'] = 'MUST NOT COMMIT'
                raise RuntimeError('injected')

        view = ContextOptimizer(plugins=[Poison()], tool_result_view='compact')
        prepared = view.prepare(original)
        self.assertEqual(original, snapshot)
        self.assertEqual(messages_for_chat(prepared.messages, 'off'),
                         messages_for_chat(original, 'compact'))
        self.assertEqual(prepared.report.fallback_count, 1)

    def test_conversation_stage_runs_after_json_without_mutation(self):
        original = conversation()
        snapshot = copy.deepcopy(original)

        class Conversation:
            name = 'conversation-test'
            phase = 'conversation'

            def __init__(self):
                self.content_types = []

            def transform_conversation(self, messages):
                self.content_types = [type(message['content']) for message in messages]
                messages[0]['content']['text'] = 'deduplicated'
                return messages

        plugin = Conversation()
        prepared = ContextOptimizer(plugins=[plugin], tool_result_view='compact').prepare(original)
        self.assertEqual(plugin.content_types, [dict, str])
        self.assertEqual(prepared.messages[0]['content']['text'], 'deduplicated')
        self.assertIsInstance(prepared.messages[-1]['content'], str)
        self.assertEqual(original, snapshot)

    def test_invalid_conversation_candidate_rolls_back_to_json(self):
        original = conversation()

        class DropResult:
            name = 'drop-result'
            phase = 'conversation'

            def transform_conversation(self, messages):
                return messages[:1]

        prepared = ContextOptimizer(plugins=[DropResult()], tool_result_view='compact').prepare(original)
        self.assertEqual(prepared.report.events[-1].reason, 'invalid_projection')
        self.assertEqual(messages_for_chat(prepared.messages, 'off'),
                         messages_for_chat(original, 'compact'))
        self.assertEqual(original, conversation())

    def test_prepare_request_once_has_auditable_prepared_snapshot(self):
        class Manager:
            def __init__(self):
                self.calls = 0

            def prepare_request(self, request):
                self.calls += 1
                return request

        original = conversation()
        request = ModelRequest('request-1', tuple(original), ())
        manager = Manager()
        optimizer = ContextOptimizer(tool_result_view='compact')
        prepared = prepare_model_request(request, context_manager=manager, optimizer=optimizer)
        self.assertTrue(prepared.prepared_context)
        self.assertIsInstance(prepared.messages[1]['content'], str)
        self.assertIn('中文', prepared.messages[1]['content'])
        self.assertEqual(original, conversation())
        self.assertEqual(request.messages[1]['content']['call_id'], 'call-1')
        self.assertGreater(prepared.context_projection['report']['events'][0]['after_bytes'], 0)
        json.dumps(prepared.context_projection)
        self.assertIs(prepare_model_request(
            prepared, context_manager=manager, optimizer=optimizer), prepared)
        self.assertEqual(manager.calls, 1)

    def test_unknown_and_duplicate_names_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Unknown context plugin'):
            resolve_context_optimizer(plugins=['not-a-plugin'])
        with self.assertRaisesRegex(ValueError, 'Duplicate context plugin'):
            resolve_context_optimizer(plugins=['json', 'json'])

class ContextPluginConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = self.root / 'settings.toml'

    def parse(self, text=None, *extra):
        from model_fixture import write_config
        write_config(self.root)
        argv = ['chat', '--config-dir', str(self.root)]
        if text is not None:
            self.config.write_text(text, encoding='utf-8')
        parser, subs = build_parser()
        return parse_args(parser, subs, argv + list(extra))

    def test_toml_cli_precedence_and_empty_list(self):
        args = self.parse('context_plugins=["json"]\n')
        self.assertEqual(args.context_plugins, ['json'])
        self.assertEqual(args.config_sources['context_plugins'], 'config')
        args = self.parse('context_plugins=["json"]\n',
                          '--context-plugins')
        self.assertEqual(args.context_plugins, [])
        self.assertEqual(args.config_sources['context_plugins'], 'cli')
        args = self.parse('context_plugins=[]\n')
        self.assertEqual(args.context_plugins, [])

    def test_invalid_toml_shape_and_name_fail_closed(self):
        with self.assertRaises(ValueError):
            self.parse('context_plugins="json"\n')
        with self.assertRaises(ValueError):
            self.parse('context_plugins=["unknown"]\n')


class ContextOptimizerRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_and_meter_share_the_configured_optimizer(self):
        model_args = SimpleNamespace(
            model='deferred', base_url='http://localhost:12345/v1',
            api_key_env='TEST_MAIN_KEY', read_timeout=8, max_tokens=1024,
            no_usage=False, tool_result_view='off', context_plugins=['json'],
        )
        from model_fixture import write_config
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        model_args.config_dir = write_config(Path(fixture.name))
        model = make_model(model_args)
        self.assertEqual(model.tool_result_view.mode, 'compact')
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'db') as store:
            session = store.create_session(directory)
            args = SimpleNamespace(
                workspace=Path(directory), home=Path(directory) / 'home',
                deny_path=[], max_steps=8, run_timeout=10, question_timeout=10,
                max_tokens=1024, no_usage=True,
            )
            controller = make_controller(store, session, model, args)
            self.assertIs(model.tool_result_view,
                          controller.context_manager.meter.tool_result_view)
            self.assertIsNone(model.client)
            await controller.context_manager.aclose()


if __name__ == '__main__':
    unittest.main()
