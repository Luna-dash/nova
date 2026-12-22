"""Behavioral checks for the architecture review corrections."""
from types import SimpleNamespace
import unittest

from nova.model.context_optimizer import ContextOptimizer, TransformResult, resolve_context_optimizer
from nova.model.adapters import context_meter
from nova.model.profiles import ModelConfigError


class ArchitectureRevisionTests(unittest.TestCase):
    def test_failed_dependency_skips_transitive_dependents(self):
        calls = []
        def broken(messages):
            raise RuntimeError('unavailable')
        base = SimpleNamespace(name='base', phase='history', transform_history=broken)
        middle = SimpleNamespace(name='middle', phase='message', requires=('base',),
                                 transform_message=lambda message, **kw: calls.append('middle') or message)
        last = SimpleNamespace(name='last', phase='conversation', requires=('middle',),
                               transform_conversation=lambda messages: calls.append('last') or messages)
        prepared = ContextOptimizer('off', plugins=[base, middle, last]).prepare(
            [{'role': 'user', 'content': 'hello'}])
        self.assertEqual(calls, [])
        events = {event.plugin: event for event in prepared.report.events}
        self.assertEqual(events['middle'].reason, 'dependency_unavailable:base')
        self.assertEqual(events['last'].reason, 'dependency_unavailable:middle')

    def test_message_dependency_failure_is_local_and_noop_is_success(self):
        seen = []
        def base(message, **kw):
            if message['content'] == 'bad':
                raise RuntimeError('unavailable')
            return TransformResult(message, applied=False, reason='not_applicable')
        dependency = SimpleNamespace(name='base', phase='message', transform_message=base)
        dependent = SimpleNamespace(name='dependent', phase='message', requires=('base',),
                                    transform_message=lambda message, **kw: seen.append(message['content']) or message)
        ContextOptimizer('off', plugins=[dependency, dependent]).prepare(
            [{'role': 'user', 'content': 'bad'}, {'role': 'user', 'content': 'good'}])
        self.assertEqual(seen, ['good'])

    def test_declarations_reject_strings_instead_of_treating_them_as_names(self):
        for field in ('requires', 'conflicts'):
            plugin = SimpleNamespace(name='dependent', phase='history',
                                     transform_history=lambda messages: messages,
                                     **{field: 'json'})
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field):
                ContextOptimizer(plugins=[plugin])

    def test_services_follow_enabled_optimizer_not_plugin_spelling(self):
        plugin = SimpleNamespace(name='custom-output', phase='history',
                                 service_requirements=frozenset({'output_capture'}),
                                 transform_history=lambda messages: messages)
        optimizer = ContextOptimizer(plugins=[plugin])
        self.assertEqual(optimizer.service_requirements, frozenset({'output_capture'}))
        self.assertFalse(ContextOptimizer(enabled=False, plugins=[plugin]).service_requirements)
        self.assertEqual(resolve_context_optimizer(plugins=['output']).service_requirements,
                         frozenset({'output_capture'}))

    def test_unknown_meter_protocol_rejected_instead_of_using_chat(self):
        with self.assertRaisesRegex(ModelConfigError, 'unsupported|Unsupported'):
            context_meter(SimpleNamespace(protocol='unknown'))


    def test_history_and_conversation_noop_audits_preserve_applied_false(self):
        for phase in ('history', 'conversation'):
            with self.subTest(phase=phase):
                def noop(messages):
                    messages[0]['content'] = 'discard this mutation'
                    return TransformResult(messages, applied=False, reason='not_applicable')
                plugin = SimpleNamespace(name='noop', phase=phase,
                                         **{'transform_' + phase: noop})
                prepared = ContextOptimizer(plugins=[plugin]).prepare(
                    [{'role': 'user', 'content': 'original'}])
                event = next(e for e in prepared.report.events if e.plugin == 'noop')
                self.assertFalse(event.applied)
                self.assertFalse(event.fallback)
                self.assertEqual(event.reason, 'not_applicable')
                self.assertEqual(prepared.messages[0]['content'], 'original')

    def test_both_protocol_factories_preserve_client_view_and_meter(self):
        from nova.model.adapters import make_adapter, transport_config, snapshot_for_spec
        from nova.model.resolve import ResolvedModel
        from nova.model.protocols import PROTOCOL_IDS
        from nova.model.oai_chat import OAIChatConfig, OAIChatModel
        from nova.model.oai_responses import OAIResponsesConfig, OAIResponsesModel, OAIResponsesMeter
        from nova.context.contracts import CharacterMeter
        for protocol, config_type, adapter_type, meter_type in (
                ('oai_chat', OAIChatConfig, OAIChatModel, CharacterMeter),
                ('oai_responses', OAIResponsesConfig, OAIResponsesModel, OAIResponsesMeter)):
            with self.subTest(protocol=protocol):
                spec = ResolvedModel(
                    purpose='main', profile_id='main', channel_id='local', model_id='test-model',
                    base_url='http://localhost:12345/v1',
                    driver='oai_models', protocol=protocol, vision=False, timeout=7,
                    read_timeout=19, context_window=64000, output_reserve=2048,
                    context_safety=1024, generation_limit=512, max_tokens=512,
                    parameters={'stream_usage': False}, source={})
                view = ContextOptimizer('compact')
                client = SimpleNamespace(base_url=spec.base_url)
                config = transport_config(spec, tool_result_view=view)
                adapter = make_adapter(spec, client=client, tool_result_view=view)
                meter = context_meter(spec, tool_result_view=view)
                self.assertIn(protocol, PROTOCOL_IDS)
                self.assertIsInstance(config, config_type)
                self.assertIsInstance(adapter, adapter_type)
                self.assertIsInstance(meter, meter_type)
                self.assertIs(adapter.client, client)
                self.assertIs(adapter.tool_result_view, view)
                self.assertIs(meter.tool_result_view, view)
                self.assertEqual(config.read_timeout, 19)
                self.assertEqual(config.timeout, 7)
                self.assertEqual(config.max_tokens, 512)
                snapshot = snapshot_for_spec(spec)
                self.assertEqual(snapshot['adapter'], protocol)
                self.assertEqual('include_usage' in snapshot, protocol == 'oai_chat')
                self.assertGreater(meter.count([{'role': 'user', 'content': 'hello'}]), 0)


class RuntimeServiceRevisionTests(unittest.IsolatedAsyncioTestCase):
    async def test_capture_survives_plugin_name_requirements_and_disable(self):
        import asyncio
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from nova.core.types import ToolContext
        from nova.model.oai_chat import OAIChatConfig
        from nova.runtime import make_controller
        from nova.store.sqlite import Store

        for name, requirements, enabled in (
                ('custom-name', ('output_capture',), True),
                ('output', (), True),
                ('custom-name', ('output_capture',), False)):
            with self.subTest(name=name, enabled=enabled), TemporaryDirectory() as directory:
                root = Path(directory)
                store = Store(root / 'state.db')
                try:
                    session = store.create_session(directory)
                    plugin = SimpleNamespace(name=name, phase='history',
                                             service_requirements=requirements,
                                             transform_history=lambda messages: messages)
                    model = SimpleNamespace(
                        config=OAIChatConfig(model='test-model', base_url='http://localhost:12345/v1'),
                        context_optimizer=ContextOptimizer(plugins=[plugin], enabled=enabled))
                    args = SimpleNamespace(workspace=root, home=root / 'home', deny_path=[],
                                           max_steps=8, run_timeout=10, question_timeout=10,
                                           max_tokens=1024, enable_code_run=True, no_compact=True)
                    from model_fixture import resolved
                    model.compaction = resolved()
                    controller = make_controller(store, session, model, args)
                    result = await controller.tools.get('code_run').execute(
                        {'type': 'python', 'script': "print('a' * 14000)"},
                        ToolContext(root, asyncio.Event(), call_id='capture-test'))
                    self.assertTrue(result.success, result.content)
                    self.assertEqual(result.content['exit_code'], 0)
                    archive = result.content['output_archive']
                    self.assertTrue(archive['complete'])
                    saved = store.code_output(session, archive['output_id'])
                    self.assertEqual(saved['streams']['stdout'].rstrip('\r\n'), 'a' * 14000)
                    self.assertIsNotNone(controller.tools.get('output_read'))
                finally:
                    store.close()


if __name__ == '__main__':
    unittest.main()
