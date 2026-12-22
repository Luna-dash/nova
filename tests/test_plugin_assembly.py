"""Public declaration/assembly contracts, independent of built-in features."""
from dataclasses import FrozenInstanceError
import json
from types import SimpleNamespace
import unittest

from nova.core.hooks import HookSpec
from nova.core.plugins import HookBinding, Lifecycle, PluginAssembly, PluginSpec, PromptContribution
from nova.prompt import PromptPrefix
from nova.tools.registry import Registry, Tool


class AssemblyContractTests(unittest.TestCase):
    def host(self):
        return SimpleNamespace(store=None, context_manager=None)

    def test_conflicts_report_both_owners_before_any_bind(self):
        events = []
        contributor = SimpleNamespace(id='shared', snapshots=lambda: ())
        files = SimpleNamespace(start=lambda: None, before_tool=lambda: None, finish=lambda: None)
        variants = (
            {'tools': (Tool('shared', lambda: None),)},
            {'hooks': (HookBinding(HookSpec('shared', ('run.started',)), lambda: None),)},
            {'context': (contributor,)},
            {'prompts': (PromptContribution('shared', 'text'),)},
            {'request_files': files},
        )
        for capability in variants:
            with self.subTest(capability=next(iter(capability))):
                first = PluginSpec('first', bind=lambda host: events.append('first'), **capability)
                second = PluginSpec('second', **capability)
                with self.assertRaisesRegex(ValueError, 'first.*second'):
                    PluginAssembly(Registry(), (first, second))
                self.assertEqual(events, [])

    def test_invalid_grant_rejected_before_bind(self):
        events = []
        hook = HookBinding(HookSpec('policy', ('tool.before_execute',),
                                    capabilities=frozenset({'DenyTool'})), lambda: None)
        with self.assertRaisesRegex(ValueError, 'not granted'):
            PluginAssembly(Registry(), (PluginSpec('policy', hooks=(hook,),
                                                   bind=lambda host: events.append(host)),))
        self.assertEqual(events, [])

    def test_declaration_snapshots_sequences_and_registry(self):
        tools = [Tool('initial', lambda: None)]
        spec = PluginSpec('feature', tools=tools)
        tools.clear()
        with self.assertRaises(FrozenInstanceError):
            spec.id = 'changed'
        base = Registry()
        assembly = PluginAssembly(base, (spec,))
        self.assertEqual(base.schemas(), ())
        self.assertEqual([s['name'] for s in assembly.tools.schemas()], ['initial'])
        with self.assertRaises(TypeError):
            assembly.items['other'] = spec

    def test_bind_failure_does_not_retry_or_bind_later_features(self):
        events = []

        def broken(host):
            events.append('broken')
            raise RuntimeError('bind failed')

        assembly = PluginAssembly(Registry(), (
            PluginSpec('broken', bind=broken),
            PluginSpec('later', bind=lambda host: events.append('later')),
        ))
        with self.assertRaisesRegex(RuntimeError, 'bind failed'):
            assembly.install(self.host())
        with self.assertRaisesRegex(ValueError, 'already installed'):
            assembly.install(self.host())
        self.assertEqual(events, ['broken'])

    def test_install_is_single_use(self):
        assembly = PluginAssembly(Registry(), ())
        assembly.install(self.host())
        with self.assertRaisesRegex(ValueError, 'already installed'):
            assembly.install(self.host())

    def test_prompt_contributions_follow_current_tools_and_preserve_host(self):
        prefix = PromptPrefix(json.dumps([{'role': 'system', 'content': {'text': 'HOST'}},
                                          {'role': 'user', 'content': {'environment': 'FACT'}}]),
                              '{"name":"PERSONA"}', '[{"suffix":"KEEP"}]')
        seen = []

        def dynamic(view):
            seen.append(view.tool_names)
            return 'READER'

        plugins = PluginAssembly(Registry(), (
            PluginSpec('one', prompts=(PromptContribution('always', 'ALWAYS'),)),
            PluginSpec('two', prompts=(PromptContribution('reader', dynamic, required_tools={'read'}),)),
        )).install(self.host())
        hidden = plugins.prompt(prefix, [])
        visible = plugins.prompt(prefix, [{'name': 'read'}])
        self.assertIn('ALWAYS', hidden.messages_json)
        self.assertNotIn('READER', hidden.messages_json)
        self.assertEqual(seen, [frozenset({'read'})])
        messages = json.loads(visible.messages_json)
        self.assertEqual(messages[1], json.loads(prefix.messages_json)[1])
        self.assertTrue(messages[0]['content']['text'].startswith('HOST'))
        self.assertLess(messages[0]['content']['text'].index('ALWAYS'),
                        messages[0]['content']['text'].index('READER'))
        self.assertEqual(visible.persona_json, prefix.persona_json)
        self.assertEqual(visible.suffix_json, prefix.suffix_json)
        self.assertNotIn('ALWAYS', prefix.messages_json)

    def test_invalid_prompt_slot_and_result_rejected(self):
        with self.assertRaisesRegex(ValueError, 'invalid'):
            PluginAssembly(Registry(), (PluginSpec('bad', prompts=(
                PromptContribution('replace-host', 'no', slot='system'),)),))
        plugins = PluginAssembly(Registry(), (PluginSpec('bad', prompts=(
            PromptContribution('not-text', lambda view: {}),)),)).install(self.host())
        with self.assertRaisesRegex(ValueError, 'must return text'):
            plugins.prompt(PromptPrefix(), [])


class AssemblyCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_cleanup_continues_after_cancellation_and_preserves_order(self):
        import asyncio
        events = []

        async def healthy():
            events.append('healthy')

        async def cancelled():
            events.append('cancelled')
            raise asyncio.CancelledError()

        plugins = PluginAssembly(Registry(), (
            PluginSpec('first', lifecycle=Lifecycle(finish_run=healthy)),
            PluginSpec('last', lifecycle=Lifecycle(finish_run=cancelled)),
        )).install(SimpleNamespace(store=None, context_manager=None))
        with self.assertRaises(asyncio.CancelledError):
            await plugins.finish_run()
        self.assertEqual(events, ['cancelled', 'healthy'])
