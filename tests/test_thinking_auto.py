"""Automatic policies require no per-model dialect or reasoning declarations."""
from copy import deepcopy
from dataclasses import replace
import json
import unittest

import httpx
from openai import AsyncOpenAI

from model_fixture import data, resolved
from nova.core.types import ModelRequest
from nova.model.anthropic import AnthropicModel
from nova.model.independent import Thinking, request_spec
from nova.model.oai_chat import OAIChatModel
from nova.model.oai_responses import OAIResponsesModel
from nova.model.profiles import ModelConfigError, parse_model_config
from nova.model.resolve import resolve_model
from nova.model.adapters import transport_config as model_config
from nova.model.thinking_auto import automatic_format


def automatic_spec(name='renamed-route', protocol='oai_chat', **parameters):
    return replace(resolved(), model_id=name, protocol=protocol, max_tokens=16384,
                   max_output_tokens=16384, output_reserve=16384,
                   parameters=parameters, reasoning=None, reasoning_effort=None)


class AutomaticPolicyTests(unittest.TestCase):
    def test_public_names_are_anchored_and_protocol_compatible(self):
        cases = [
            ('gpt-5.2', 'oai_chat', 'openai'),
            ('deepseek-v4-pro', 'oai_chat', 'deepseek'),
            ('deepseek/deepseek-v4-flash', 'oai_responses', 'deepseek'),
            ('deepseek-v4-pro', 'anthropic_messages', 'deepseek'),
            ('Qwen/Qwen3-235B-A22B', 'oai_chat', 'qwen'),
            ('qwen-plus-latest', 'oai_chat', 'qwen'),
            ('z-ai/glm-4.7', 'oai_chat', 'glm'),
            ('moonshotai/kimi-k2.5', 'oai_chat', 'kimi'),
            ('google/gemini-3-pro-preview', 'oai_chat', 'gemini'),
            ('anthropic/claude-sonnet-4-6', 'anthropic_messages', 'anthropic_adaptive'),
            ('claude-opus-4-5', 'anthropic_messages', 'anthropic_budget'),
            ('claude-3-7-sonnet-latest', 'anthropic_messages', 'anthropic_budget'),
            ('my-deepseek-route', 'oai_chat', 'openai'),
            ('private/deepseek-v4-pro', 'oai_chat', 'openai'),
            ('private/gemini-3-pro', 'oai_chat', 'openai'),
            ('qwen-custom', 'oai_chat', 'openai'),
            ('glm-4.7', 'oai_responses', 'openai'),
            ('renamed-route', 'anthropic_messages', 'anthropic_adaptive'),
        ]
        for name, protocol, expected in cases:
            with self.subTest(name=name, protocol=protocol):
                self.assertEqual(automatic_format(name, protocol), expected)

    def test_no_selection_preserves_upstream_defaults(self):
        for name in ('deepseek-v4-pro', 'qwen3-max', 'glm-5', 'kimi-k2.5', 'gemini-3-pro'):
            with self.subTest(name=name):
                spec = automatic_spec(name, temperature=0.7)
                self.assertEqual(request_spec(spec), spec)
                self.assertIsNot(request_spec(spec).parameters, spec.parameters)

    def test_native_efforts_without_profile_configuration(self):
        cases = [
            ('renamed-route', 'oai_chat', 'high', {'reasoning_effort': 'high'}),
            ('renamed-route', 'oai_responses', 'max', {'reasoning_effort': 'xhigh'}),
            ('deepseek-v4-pro', 'oai_chat', 'low',
             {'thinking': {'type': 'enabled'}, 'reasoning_effort': 'low'}),
            ('deepseek-v4-pro', 'anthropic_messages', 'max',
             {'thinking': {'type': 'enabled'}, 'output_config': {'effort': 'max'}}),
            ('qwen3-max', 'oai_chat', 'high', {'enable_thinking': True}),
            ('glm-4.7', 'oai_chat', 'medium', {'thinking': {'type': 'enabled'}}),
            ('kimi-k2.5', 'oai_chat', 'minimal', {'thinking': {'type': 'enabled'}}),
            ('gemini-2.5-pro', 'oai_chat', 'max', {'reasoning_effort': 'high'}),
            ('gemini-3-pro-preview', 'oai_chat', 'minimal', {'reasoning_effort': 'low'}),
            ('claude-sonnet-4-6', 'anthropic_messages', 'minimal',
             {'thinking': {'type': 'adaptive'}, 'output_config': {'effort': 'low'}}),
            ('claude-opus-4-5', 'anthropic_messages', 'high',
             {'thinking': {'type': 'enabled'}, 'thinking_budget': 4096}),
            ('renamed-route', 'anthropic_messages', 'high',
             {'thinking': {'type': 'adaptive'}, 'output_config': {'effort': 'high'}}),
        ]
        for name, protocol, level, expected in cases:
            with self.subTest(name=name, protocol=protocol, level=level):
                original = automatic_spec(name, protocol, temperature=0.5)
                before = deepcopy(original)
                result = request_spec(original, thinking=Thinking('effort', effort=level))
                self.assertEqual(result.parameters, {'temperature': 0.5, **expected})
                self.assertEqual(result.reasoning_effort, level)
                self.assertIsNone(result.reasoning)
                self.assertEqual(original, before)
                self.assertEqual(request_spec(result), result)
                off_allowed = name not in ('gemini-2.5-pro', 'gemini-3-pro-preview')
                if off_allowed:
                    off = request_spec(result, thinking=Thinking('off'))
                    self.assertNotIn('thinking_format', off.parameters)
                    self.assertNotIn('output_config', off.parameters)
                    self.assertNotIn('thinking_budget', off.parameters)

    def test_off_and_on_without_effort_declarations(self):
        for protocol in ('oai_chat', 'oai_responses', 'anthropic_messages'):
            with self.subTest(protocol=protocol):
                spec = automatic_spec(protocol=protocol)
                off = request_spec(spec, thinking=Thinking('off'))
                expected = ({'thinking': {'type': 'disabled'}} if protocol == 'anthropic_messages'
                            else {'reasoning_effort': 'none'})
                self.assertEqual(off.parameters, expected)
                on = request_spec(spec, thinking=Thinking('on'))
                self.assertTrue(on.parameters)
        for name in ('qwen3-max', 'deepseek-v4-pro', 'glm-4.7', 'kimi-k2.5'):
            with self.subTest(name=name):
                off = request_spec(automatic_spec(name), thinking=Thinking('effort', effort='none'))
                expected = ({'enable_thinking': False} if name.startswith('qwen') else
                            {'thinking': {'type': 'disabled'}})
                self.assertEqual(off.parameters, expected)

    def test_forced_thinking_and_invalid_levels_are_not_silently_accepted(self):
        for name in ('glm-5.3', 'glm-5.3-flash', 'qwen3-235b-thinking',
                     'gemini-2.5-pro', 'gemini-3-pro-preview'):
            with self.subTest(name=name), self.assertRaises(ModelConfigError):
                request_spec(automatic_spec(name), thinking=Thinking('off'))
        custom = request_spec(automatic_spec(), thinking=Thinking('effort', effort='vendor-future'))
        self.assertEqual(custom.parameters, {'reasoning_effort': 'vendor-future'})
        with self.assertRaises(ModelConfigError):
            request_spec(automatic_spec('qwen3-max'),
                         thinking=Thinking('effort', effort='unsupported'))
        explicit = automatic_spec('deepseek-v4-pro', thinking_format='none')
        with self.assertRaises(ModelConfigError):
            request_spec(explicit, thinking=Thinking('effort', effort='high'))

    def test_explicit_aliases_and_overrides_remain_authoritative(self):
        spec = replace(automatic_spec('qwen3-max'), reasoning={
            'options': ['none', 'deep'], 'default': 'deep', 'values': {'deep': 'high'}})
        result = request_spec(spec)
        self.assertEqual(result.parameters, {'enable_thinking': True})
        self.assertEqual(result.reasoning_effort, 'deep')
        self.assertEqual(result.reasoning, spec.reasoning)
        self.assertEqual(request_spec(result), result)
        spec = automatic_spec('qwen3-max', thinking_format='openai')
        spec = replace(spec, reasoning={'options': ['deep'], 'default': 'deep',
                                        'values': {'deep': 'high'}})
        self.assertEqual(request_spec(spec).parameters['reasoning_effort'], 'high')
        self.assertNotIn('enable_thinking', request_spec(spec).parameters)

    def test_off_is_internal_capability_not_a_visible_preset(self):
        from nova.model.thinking import apply_thinking, supported_efforts
        for protocol in ('oai_chat', 'oai_responses', 'anthropic_messages'):
            for dialect in ({}, {'thinking_format': 'openai'} if protocol != 'anthropic_messages'
                            else {'thinking_format': 'anthropic_adaptive'}):
                with self.subTest(protocol=protocol, dialect=dialect):
                    spec = replace(automatic_spec('gpt-6-luna', protocol, **dialect),
                                   reasoning={'options': ['max'], 'default': 'max', 'values': {}},
                                   reasoning_effort='max')
                    before = deepcopy(spec)
                    off = apply_thinking(spec, Thinking('off'))
                    self.assertEqual(off.parameters.get('reasoning_effort') if protocol != 'anthropic_messages'
                                     else off.parameters.get('thinking'),
                                     'none' if protocol != 'anthropic_messages' else {'type': 'disabled'})
                    self.assertEqual(off.reasoning, spec.reasoning)
                    self.assertEqual(supported_efforts(spec), ['max'])
                    self.assertEqual(apply_thinking(off), off)
                    self.assertEqual(spec, before)
                    with self.assertRaises(ModelConfigError):
                        apply_thinking(spec, Thinking('effort', effort='none'))
                    with self.assertRaises(ModelConfigError):
                        apply_thinking(replace(spec, parameters={**dialect, 'thinking_supports_off': False}),
                                       Thinking('off'))

    def test_main_and_independent_share_automatic_policy(self):
        for protocol in ('oai_chat', 'oai_responses', 'anthropic_messages'):
            config = data()
            config['models']['main'].update(model_id='deepseek-v4-pro', protocol=protocol, parameters={})
            config = parse_model_config(config)
            # Off plus each distinct DeepSeek wire-effort class; aliases are
            # tested by the dialect suite rather than crossed with every API.
            for level in ('none', 'low', 'high', 'max'):
                with self.subTest(protocol=protocol, level=level):
                    main = resolve_model(config, overrides={'reasoning_effort': level})
                    independent = request_spec(resolve_model(config),
                                               thinking=Thinking('effort', effort=level))
                    self.assertEqual(replace(main, source={}), replace(independent, source={}))


class AutomaticWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_automatic_policy_reaches_all_three_protocol_bodies(self):
        cases = [
            ('oai_chat', 'qwen3-max', 'high', {'enable_thinking': True}),
            ('oai_chat', 'gemini-2.5-flash', 'none',
             {'extra_body': {'google': {'thinking_config': {'thinking_budget': 0}}}}),
            ('oai_responses', 'deepseek-v4-pro', 'max', {'reasoning': {'effort': 'max'}}),
            ('oai_responses', 'renamed-route', 'max', {'reasoning': {'effort': 'xhigh'}}),
            ('anthropic_messages', 'deepseek-v4-pro', 'high',
             {'thinking': {'type': 'enabled'}, 'output_config': {'effort': 'high'}}),
            ('anthropic_messages', 'claude-sonnet-4-6', 'high',
             {'thinking': {'type': 'adaptive'}, 'output_config': {'effort': 'high'}}),
        ]
        for protocol, name, level, expected in cases:
            with self.subTest(protocol=protocol, name=name):
                seen = []

                async def handler(request):
                    seen.append(json.loads(request.content))
                    if protocol == 'oai_chat':
                        body = {'id': 'r', 'choices': [{'message': {'role': 'assistant', 'content': 'ok'},
                                                      'finish_reason': 'stop', 'index': 0}]}
                    elif protocol == 'oai_responses':
                        body = {'id': 'r', 'status': 'completed', 'output': [{'type': 'message', 'role': 'assistant',
                                'content': [{'type': 'output_text', 'text': 'ok', 'annotations': []}]}]}
                    else:
                        body = {'content': [{'type': 'text', 'text': 'ok'}],
                                'stop_reason': 'end_turn', 'usage': {}}
                    return httpx.Response(200, json=body)

                client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
                sdk = None
                spec = request_spec(automatic_spec(name, protocol, stream=False),
                                    thinking=Thinking('effort', effort=level))
                if protocol == 'anthropic_messages':
                    model = AnthropicModel(model_config(spec), client=client)
                else:
                    sdk = AsyncOpenAI(api_key='synthetic-test-key', base_url='http://fixture.invalid/v1',
                                      http_client=client)
                    cls = OAIChatModel if protocol == 'oai_chat' else OAIResponsesModel
                    model = cls(model_config(spec), client=sdk)
                try:
                    await model.generate(ModelRequest('probe', ({'role': 'user', 'content': 'probe'},), ()))
                finally:
                    await model.aclose()
                    if sdk is not None:
                        await sdk.close()
                    await client.aclose()
                self.assertEqual(len(seen), 1)
                for key, value in expected.items():
                    self.assertEqual(seen[0][key], value)
                for key in ('thinking_format', 'thinking_supports_off', 'thinking_budget_min',
                            'thinking_budget_max'):
                    self.assertNotIn(key, seen[0])
