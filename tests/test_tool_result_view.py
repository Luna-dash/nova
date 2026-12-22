import asyncio
import json
import math
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from nova.app import build_parser
from nova.config import parse_args, startup
from nova.context.contracts import CharacterMeter
from nova.core.types import ModelRequest, ToolContext
from nova.model.oai_chat import (ModelError, OAIChatConfig, OAIChatModel,
                                 messages_for_chat)
from nova.model.table_view import MARKER, _decode, project_result
from nova.model.tool_result_view import resolve_tool_result_view
from nova.runtime import make_controller, make_model
from nova.store.sqlite import Store
from nova.tools.registry import Registry
from nova.tools.workspace import workspace_tools


def rows(count=40):
    return [{'path': f'src/pkg/file_{i}.py', 'line': i + 1,
             'text': '重复中文内容/value-' + str(i) + '/'}
            for i in range(count)]


def conversation(content, tool_name='search_text'):
    return [
        {'role': 'assistant', 'content': {'text': '', 'calls': [
            {'id': 'call-1', 'name': tool_name, 'args': {}}]}},
        {'role': 'tool', 'content': dict(content, call_id='call-1')},
    ]


class TinyPolicy:
    mode = 'tiny-test'

    def __init__(self):
        self.calls = []

    def encode_tool_result(self, content, *, tool_name=None):
        self.calls.append((content, tool_name))
        return json.dumps(content, ensure_ascii=False, separators=(',', ':'))


class ToolResultViewTests(unittest.TestCase):
    def test_default_off_is_byte_compatible_and_compact_only_removes_whitespace(self):
        content = {'state': 'succeeded', 'result': {'text': '中文 x', 'n': 2}}
        messages = conversation(content)
        legacy = json.dumps(messages[1]['content'], ensure_ascii=False, allow_nan=False)
        compact = json.dumps(messages[1]['content'], ensure_ascii=False, allow_nan=False,
                             separators=(',', ':'))
        self.assertEqual(messages_for_chat(messages)[1]['content'], legacy)
        self.assertEqual(messages_for_chat(messages, 'off')[1]['content'], legacy)
        self.assertEqual(messages_for_chat(messages, 'compact')[1]['content'], compact)
        self.assertNotEqual(legacy, compact)
        legacy_value = ['x', 2]
        self.assertEqual(
            resolve_tool_result_view('off').encode_tool_result(legacy_value, tool_name='file_read'),
            json.dumps(legacy_value, ensure_ascii=False, allow_nan=False))
        self.assertEqual(
            resolve_tool_result_view('table').encode_tool_result(legacy_value, tool_name='file_read'),
            json.dumps(legacy_value, ensure_ascii=False, allow_nan=False, separators=(',', ':')))

    def test_table_is_reversible_and_never_mutates_source_or_stored_content(self):
        result = rows()
        original = json.loads(json.dumps(result))
        content = {'state': 'succeeded', 'result': result}
        messages = conversation(content)
        baseline = messages_for_chat(messages, 'compact')[1]['content']
        wire = messages_for_chat(messages, 'table')[1]['content']
        self.assertLessEqual(len(wire), len(baseline) * 0.9)
        self.assertEqual(_decode(json.loads(wire)), json.loads(baseline))
        self.assertEqual(_decode(json.loads(wire)['result']), original)
        self.assertEqual(result, original)

        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'db') as store:
            session = store.create_session(directory)
            store.enqueue(session, 'work')
            claimed = store.claim_next(session)
            with store.transaction():
                store._message(session, claimed.run_id, 'tool', messages[1]['content'])
            stored = [m for m in store.messages(claimed.run_id) if m['role'] == 'tool'][0]
            self.assertEqual(stored['content'], messages[1]['content'])
            self.assertNotIn(MARKER, json.dumps(stored['content']))
            # A later read/projection still cannot rewrite the durable row.
            messages_for_chat(store.messages(claimed.run_id), 'table')
            stored_after = [m for m in store.messages(claimed.run_id) if m['role'] == 'tool'][0]
            self.assertEqual(stored_after['content'], messages[1]['content'])

    def test_file_read_and_legacy_history_share_projection_without_rewrite(self):
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'state.db') as store:
            session = store.create_session(directory)
            store.enqueue(session, 'read history')
            claimed = store.claim_next(session)
            for name in ('file_read', 'read_file'):
                messages = conversation({'state': 'succeeded', 'result': {
                    'lines': [{'number': i + 1, 'text': 'same'} for i in range(100)]}}, name)
                with store.transaction():
                    for message in messages:
                        store._message(session, claimed.run_id,
                                       message['role'], message['content'])
            before = store.messages(claimed.run_id)
            snapshot = json.dumps(before, ensure_ascii=False)
            wire = messages_for_chat(before, 'table')
            results = [message['content'] for message in wire if message['role'] == 'tool']
            self.assertEqual(len(results), 2)
            self.assertEqual(results[0], results[1])
            self.assertIn(MARKER, results[0])
            self.assertEqual(json.dumps(store.messages(claimed.run_id), ensure_ascii=False), snapshot)
            self.assertEqual([message['content']['calls'][0]['name'] for message in before
                              if message['role'] == 'assistant'], ['file_read', 'read_file'])

    def test_whitelist_success_shape_threshold_and_marker_gates(self):
        for content, tool_name in [
            ({'state': 'failed', 'result': rows()}, 'search_text'),
            ({'state': 'succeeded', 'result': rows()}, 'code_run'),
            ({'state': 'succeeded'}, 'search_text'),
        ]:
            messages = conversation(content, tool_name)
            self.assertEqual(messages_for_chat(messages, 'table')[1]['content'],
                             messages_for_chat(messages, 'compact')[1]['content'])

        heterogeneous = rows()
        heterogeneous[0].pop('line')
        self.assertIs(project_result(heterogeneous), heterogeneous)
        short = rows(7)
        self.assertIs(project_result(short), short)
        marked = {'items': rows(), 'nested': {MARKER: {'columns': ['x'], 'rows': []}}}
        self.assertIs(project_result(marked), marked)

        # Eight long values have insufficient repeated-key savings: keep compact.
        low_gain = [{'x': 'v' * 400} for _ in range(8)]
        messages = conversation({'state': 'succeeded', 'result': low_gain}, 'file_read')
        self.assertEqual(messages_for_chat(messages, 'table')[1]['content'],
                         messages_for_chat(messages, 'compact')[1]['content'])

    def test_nested_arrays_round_trip_and_deep_data_stays_on_baseline(self):
        nested = {'groups': [{'items': rows()} for _ in range(3)]}
        projected = project_result(nested)
        self.assertIsNot(projected, nested)
        self.assertEqual(_decode(projected), nested)

        deep = rows()
        for _ in range(70):
            deep = {'next': deep}
        self.assertIs(project_result(deep), deep)

    def test_invalid_or_nonfinite_content_is_not_silently_accepted(self):
        for mode in ('off', 'compact', 'table'):
            with self.subTest(mode=mode), self.assertRaises((TypeError, ValueError)):
                # Invalid native content still fails under the original JSON contract.
                messages_for_chat([{'role': 'tool', 'content': {
                    'call_id': 'x', 'state': 'succeeded', 'result': float('nan')}}], mode)

    def test_custom_policy_is_injected_and_meter_uses_identical_projection(self):
        policy = TinyPolicy()
        self.assertIs(resolve_tool_result_view(policy), policy)
        messages = conversation({'state': 'succeeded', 'result': {'x': '中文'}})
        messages_for_chat(messages, policy)  # counts as one projection call
        payload = {'messages': messages_for_chat(messages, policy)}
        expected = math.ceil(len(json.dumps(payload, ensure_ascii=False, allow_nan=False)) / 3.2)
        self.assertEqual(CharacterMeter(tool_result_view=policy).count(messages, []), expected)
        self.assertEqual(len(policy.calls), 3)
        self.assertTrue(all(call[1] == 'search_text' for call in policy.calls))
        with self.assertRaises(ValueError):
            resolve_tool_result_view('unknown')
        with self.assertRaises(TypeError):
            resolve_tool_result_view(object())


class _CaptureCompletions:
    def __init__(self):
        self.options = None

    async def create(self, **options):
        self.options = options
        raise RuntimeError('stop after capturing request')


class WorkspaceProjectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_workspace_results_are_source_compact_and_lossless_under_table_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'sample.txt').write_text('\n'.join(
                f'{i:03d} needle alpha beta gamma ' + 'x' * 40
                for i in range(80)), encoding='utf-8')
            tools = Registry(workspace_tools())
            cases = [('file_read', {'path': 'sample.txt', 'count': 200}),
                     ('search_text', {'query': 'needle', 'limit': 100})]
            for name, args in cases:
                with self.subTest(tool=name):
                    result = await tools.get(name).execute(
                        args, ToolContext(root, asyncio.Event()))
                    self.assertTrue(result.success)
                    content = {'state': 'succeeded', 'result': result.content,
                               'effect': result.effect}
                    messages = conversation(content, name)
                    before = json.dumps(messages, ensure_ascii=False)
                    compact = messages_for_chat(messages, 'compact')[1]['content']
                    table = messages_for_chat(messages, 'table')[1]['content']
                    # Phase 3 emits compact strings at source; table mode preserves them losslessly without extra wrapping.
                    self.assertNotIn(MARKER, table)
                    self.assertEqual(table, compact)
                    self.assertEqual(json.dumps(messages, ensure_ascii=False), before)


class WiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_generate_uses_policy_and_snapshot_exposes_mode(self):
        completions = _CaptureCompletions()
        client = SimpleNamespace(base_url='https://example.com/v1',
            chat=SimpleNamespace(completions=completions))
        model = OAIChatModel(OAIChatConfig(model='fixture'), client=client,
                             tool_result_view='table')
        self.assertEqual(model.snapshot()['tool_result_view'], 'table')
        messages = conversation({'state': 'succeeded', 'result': rows()})
        with self.assertRaises(ModelError):
            await model.generate(ModelRequest('request', tuple(messages), ()))
        sent = completions.options['messages'][1]['content']
        self.assertEqual(_decode(json.loads(sent))['result'], rows())
        self.assertNotEqual(sent, messages_for_chat(messages, 'off')[1]['content'])

    async def test_deferred_model_and_context_meter_share_one_instance(self):
        model_args = SimpleNamespace(model='deferred', base_url='http://localhost:12345/v1',
            api_key_env='TEST_MAIN_KEY', read_timeout=8, max_tokens=1024,
            no_usage=False, tool_result_view='table')
        from model_fixture import write_config
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        model_args.config_dir = write_config(Path(fixture.name))
        model = make_model(model_args)
        with tempfile.TemporaryDirectory() as directory, Store(Path(directory) / 'db') as store:
            session = store.create_session(directory)
            args = SimpleNamespace(workspace=Path(directory), home=Path(directory) / 'home',
                deny_path=[], max_steps=8, run_timeout=10, question_timeout=10,
                max_tokens=1024, no_usage=True)
            controller = make_controller(store, session, model, args)
            self.assertIs(model.tool_result_view,
                          controller.context_manager.meter.tool_result_view)
            self.assertEqual(model.tool_result_view.mode, 'table')
            self.assertIsNone(model.client)
            await controller.context_manager.aclose()
    async def test_deferred_model_prepares_once_and_preserves_prepared_request(self):
        from nova.model.context_optimizer import ContextOptimizer

        class CountingOptimizer(ContextOptimizer):
            def __init__(self):
                super().__init__(tool_result_view='compact')
                self.calls = 0

            def prepare(self, messages):
                self.calls += 1
                return super().prepare(messages)

        class Client:
            request = None

            async def generate(self, request):
                self.request = request
                return SimpleNamespace(text='ok')

        optimizer = CountingOptimizer()
        model_args = SimpleNamespace(model='deferred', base_url='http://localhost:12345/v1',
            api_key_env='TEST_MAIN_KEY', read_timeout=8, max_tokens=1024,
            no_usage=False, tool_result_view='table')
        from model_fixture import write_config
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        model_args.config_dir = write_config(Path(fixture.name))
        model = make_model(model_args)
        model.context_optimizer = optimizer
        model.tool_result_view = optimizer
        client = Client()
        model.client = client
        request = ModelRequest('request', tuple(conversation(
            {'state': 'succeeded', 'result': {'text': 'hello', 'n': 2}})), ())
        await model.generate(request)
        self.assertEqual(optimizer.calls, 1)
        self.assertTrue(client.request.prepared_context)
        first = client.request
        await model.generate(first)
        self.assertEqual(optimizer.calls, 1)
        self.assertIs(client.request, first)
        self.assertEqual(first.context_projection['phase'], 'final_request')


class ConfigurationTests(unittest.TestCase):
    def test_toml_cli_override_diagnostics_and_invalid_mode(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            from model_fixture import write_config
            write_config(root)
            config = root / 'settings.toml'
            config.write_text('tool_result_view="table"\n', encoding='utf-8')
            parser, subs = build_parser()
            args = parse_args(parser, subs, ['chat', '--config-dir', str(root)])
            self.assertEqual(args.tool_result_view, 'table')
            self.assertEqual(args.config_sources['tool_result_view'], 'config')
            with Store(root / 'db') as store:
                session = store.create_session(root)
                self.assertEqual(startup(store, session, args)['tool_result_view'], 'table')

            args = parse_args(parser, subs, ['chat', '--config-dir', str(root),
                                             '--tool-result-view', 'off'])
            self.assertEqual(args.tool_result_view, 'off')
            self.assertEqual(args.config_sources['tool_result_view'], 'cli')
            config.write_text('tool_result_view="bad"\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                parse_args(parser, subs, ['chat', '--config-dir', str(root)])


if __name__ == '__main__':
    unittest.main()
