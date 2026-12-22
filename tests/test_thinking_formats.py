"""Provider dialects must reach actual HTTP bodies without leaking SDK-only keys."""
from copy import deepcopy
from dataclasses import replace
import json
import unittest

import httpx
from openai import AsyncOpenAI

from model_fixture import data, resolved
from nova.core.types import ModelRequest
from nova.model.independent import Thinking, request_spec
from nova.model.profiles import ModelConfigError
from nova.model.oai_chat import OAIChatModel
from nova.model.oai_responses import OAIResponsesModel
from nova.model.anthropic import AnthropicModel
from nova.model.thinking_formats import validate_dialect
from nova.model.adapters import transport_config as model_config


def spec_for(fmt, protocol='oai_chat'):
    raw = data()
    model = raw['models']['main']
    model.update(protocol=protocol, max_tokens=8192)
    model['parameters'] = {'thinking_format': fmt, 'stream': False}
    if protocol == 'oai_chat':
        model['parameters']['stream_usage'] = False
    model['reasoning'] = {'options': ['none', 'light', 'deep'], 'default': 'deep',
                          'values': {'none': 'none', 'light': 'low', 'deep': 'high'}}
    return resolved(raw)


class DialectTests(unittest.TestCase):
    def test_defaults_and_serialized_restore(self):
        from dataclasses import asdict
        from nova.model.resolve import ResolvedModel
        for fmt in ('openai', 'qwen', 'deepseek', 'glm', 'kimi', 'gemini',
                    'anthropic_adaptive'):
            protocol = 'anthropic_messages' if fmt == 'anthropic_adaptive' else 'oai_chat'
            with self.subTest(fmt=fmt):
                spec = spec_for(fmt, protocol)
                if fmt in ('qwen', 'kimi'):
                    self.assertNotIn('reasoning_effort', spec.parameters)
                elif fmt == 'glm':
                    self.assertEqual(spec.parameters['reasoning_effort'], 'high')
                restored = ResolvedModel(**json.loads(json.dumps(asdict(spec))))
                self.assertEqual(request_spec(restored), spec)
                off = request_spec(restored, thinking=Thinking('off'))
                restored_off = ResolvedModel(**json.loads(json.dumps(asdict(off))))
                self.assertEqual(request_spec(restored_off), off)

    def test_invalid_native_combinations(self):
        cases = [
            ('openai', {'enable_thinking': True}),
            ('qwen', {'enable_thinking': False, 'thinking_budget': 2048}),
            ('deepseek', {'thinking': {'type': 'disabled'}, 'reasoning_effort': 'high'}),
            ('kimi', {'thinking': {'type': 'auto'}}),
            ('gemini', {'thinking_config': {'thinking_budget': 0, 'thinking_level': 'low'}}),
            ('gemini', {'thinking_config': {'thinking_budget': True}}),
            ('gemini', {'thinking_config': {'thinking_budget': 100}, 'reasoning_effort': 'low'}),
            ('anthropic_adaptive', {'output_config': {'effort': 5}}),
            ('qwen', {'thinking_budget_min': 4096, 'thinking_budget': 2048}),
            ('openai', {'thinking_supports_off': False, 'reasoning_effort': 'none'}),
        ]
        for fmt, parameters in cases:
            protocol = 'anthropic_messages' if fmt.startswith('anthropic') else 'oai_chat'
            with self.subTest(fmt=fmt, parameters=parameters), self.assertRaises(ModelConfigError):
                spec = spec_for(fmt, protocol)
                request_spec(replace(spec, parameters={**spec.parameters, **parameters}))

    def test_schema_compilation_and_no_mutation(self):
        for fmt in ('openai', 'qwen', 'deepseek', 'glm', 'kimi', 'gemini'):
            with self.subTest(fmt=fmt):
                spec = spec_for(fmt)
                original = deepcopy(spec)
                off = request_spec(spec, thinking=Thinking('off'))
                self.assertEqual(spec, original)
                if fmt in ('deepseek', 'glm', 'kimi'):
                    self.assertEqual(off.parameters['thinking'], {'type': 'disabled'})
                    self.assertNotIn('reasoning_effort', off.parameters)
                elif fmt == 'qwen':
                    self.assertIs(off.parameters['enable_thinking'], False)
                elif fmt == 'gemini':
                    self.assertEqual(off.parameters['thinking_config'], {'thinking_budget': 0})
                else:
                    self.assertEqual(off.parameters['reasoning_effort'], 'none')

    def test_modes_and_protocol_mismatch_fail_early(self):
        glm = request_spec(spec_for('glm'), thinking=Thinking('effort', effort='light'))
        self.assertEqual(glm.parameters['reasoning_effort'], 'low')
        for fmt in ('qwen', 'kimi'):
            with self.subTest(fmt=fmt), self.assertRaises(ModelConfigError):
                request_spec(spec_for(fmt), thinking=Thinking('effort', effort='light'))
        for fmt, protocol in [('qwen', 'oai_responses'), ('openai', 'anthropic_messages'),
                              ('anthropic_adaptive', 'oai_chat')]:
            with self.subTest(fmt=fmt), self.assertRaises(ModelConfigError):
                spec_for(fmt, protocol)
        spec = replace(spec_for('gemini'), parameters={'thinking_format': 'gemini',
                                                      'thinking_supports_off': False})
        with self.assertRaisesRegex(ModelConfigError, 'off'):
            request_spec(spec, thinking=Thinking('off'))
        with self.assertRaises(ModelConfigError):
            request_spec(spec_for('none'), thinking=Thinking('on'))

    def test_budget_and_adaptive(self):
        qwen = request_spec(spec_for('qwen'), thinking=Thinking('budget', budget=2048))
        self.assertEqual(qwen.parameters['thinking_budget'], 2048)
        self.assertTrue(qwen.parameters['enable_thinking'])
        claude = request_spec(spec_for('anthropic_adaptive', 'anthropic_messages'),
                              thinking=Thinking('effort', effort='deep'))
        self.assertEqual(claude.parameters['thinking'], {'type': 'adaptive'})
        self.assertEqual(claude.parameters['output_config'], {'effort': 'high'})
        self.assertNotIn('reasoning_effort', claude.parameters)
        with self.assertRaises(ModelConfigError):
            request_spec(claude, thinking=Thinking('budget', budget=2048))


class WireTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_dialects_on_actual_sdk_wire(self):
        cases = [
            ('openai', Thinking('effort', effort='deep'), {'reasoning_effort': 'high'}),
            ('qwen', Thinking('budget', budget=2048), {'enable_thinking': True, 'thinking_budget': 2048}),
            ('deepseek', Thinking('effort', effort='deep'),
             {'thinking': {'type': 'enabled'}, 'reasoning_effort': 'high'}),
            ('glm', Thinking('on'), {'thinking': {'type': 'enabled'}}),
            ('kimi', Thinking('off'), {'thinking': {'type': 'disabled'}}),
            ('gemini', Thinking('budget', budget=2048),
             {'extra_body': {'google': {'thinking_config': {'thinking_budget': 2048}}}}),
        ]
        for fmt, intent, expected in cases:
            with self.subTest(fmt=fmt):
                seen = []
                async def handle(request):
                    seen.append(json.loads(request.content))
                    return httpx.Response(200, json={'id': 'x', 'object': 'chat.completion',
                        'model': 'fixture', 'choices': [{'index': 0, 'finish_reason': 'stop',
                                                       'message': {'role': 'assistant', 'content': 'ok'}}]})
                client = AsyncOpenAI(api_key='synthetic', base_url='https://fixture/v1',
                                     http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
                model = OAIChatModel(model_config(request_spec(spec_for(fmt), thinking=intent)), client=client)
                try:
                    await model.generate(ModelRequest('s', (), ()))
                finally:
                    await model.aclose()
                body = seen[0]
                for key, value in expected.items():
                    self.assertEqual(body[key], value)
                for key in ('thinking_format', 'thinking_supports_off'):
                    self.assertNotIn(key, body)
                if fmt not in ('openai', 'deepseek'):
                    self.assertNotIn('reasoning_effort', body)

    async def test_anthropic_native_wire(self):
        cases = [
            ('anthropic_budget', Thinking('budget', budget=2048),
             {'type': 'enabled', 'budget_tokens': 2048}, None),
            ('anthropic_budget', Thinking('off'), {'type': 'disabled'}, None),
            ('anthropic_adaptive', Thinking('effort', effort='deep'),
             {'type': 'adaptive'}, {'effort': 'high'}),
            ('anthropic_adaptive', Thinking('off'), {'type': 'disabled'}, None),
        ]
        for fmt, intent, thinking, output in cases:
            with self.subTest(fmt=fmt, intent=intent):
                seen = []

                async def handler(request):
                    seen.append(json.loads(request.content))
                    return httpx.Response(200, json={
                        'content': [{'type': 'text', 'text': 'ok'}],
                        'stop_reason': 'end_turn', 'usage': {}})

                client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
                spec = request_spec(spec_for(fmt, 'anthropic_messages'), thinking=intent)
                model = AnthropicModel(model_config(spec), client=client)
                try:
                    reply = await model.generate(ModelRequest('r', (), ()))
                    self.assertEqual(reply.text, 'ok')
                finally:
                    await model.aclose()
                    await client.aclose()
                self.assertEqual(seen[0]['thinking'], thinking)
                self.assertEqual(seen[0].get('output_config'), output)
                for key in ('thinking_format', 'thinking_budget', 'reasoning_effort'):
                    self.assertNotIn(key, seen[0])

    async def test_responses_keeps_nested_reasoning(self):
        seen = []
        async def handle(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={'id': 'r', 'status': 'completed',
                                           'output': [{'type': 'message', 'role': 'assistant',
                                                       'content': [{'type': 'output_text', 'text': 'ok'}]}],
                                           'usage': {}})
        client = AsyncOpenAI(api_key='synthetic', base_url='https://fixture/v1',
                             http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
        spec = request_spec(spec_for('openai', 'oai_responses'), thinking=Thinking('off'))
        model = OAIResponsesModel(model_config(spec), client=client)
        try:
            await model.generate(ModelRequest('s', (), ()))
        finally:
            await model.aclose()
        self.assertEqual(seen[0]['reasoning'], {'effort': 'none'})
        self.assertNotIn('thinking', seen[0])


class DeepSeekLatestTests(unittest.IsolatedAsyncioTestCase):
    async def test_three_protocol_http_bodies(self):
        for protocol in ('oai_chat', 'oai_responses', 'anthropic_messages'):
            for mode, expected in (('off', 'none'), ('on', None), ('effort', 'max')):
                with self.subTest(protocol=protocol, mode=mode):
                    spec = replace(spec_for('deepseek', protocol),
                        reasoning={'options': ['max'], 'default': 'max'})
                    intent = Thinking(mode, effort='max') if mode == 'effort' else Thinking(mode)
                    spec = request_spec(spec, thinking=intent)
                    seen = []
                    async def handle(request):
                        seen.append(json.loads(request.content))
                        if protocol == 'anthropic_messages':
                            body = {'content': [{'type': 'text', 'text': 'ok'}],
                                    'stop_reason': 'end_turn', 'usage': {}}
                        elif protocol == 'oai_responses':
                            body = {'id': 'r', 'object': 'response', 'status': 'completed',
                                    'output': [{'type': 'message', 'role': 'assistant',
                                                'content': [{'type': 'output_text', 'text': 'ok'}]}],
                                    'usage': {'input_tokens': 1, 'output_tokens': 1}}
                        else:
                            body = {'choices': [{'index': 0, 'message': {'content': 'ok'},
                                                 'finish_reason': 'stop'}], 'usage': {}}
                        return httpx.Response(200, json=body)
                    if protocol == 'anthropic_messages':
                        model = AnthropicModel(model_config(spec), client=httpx.AsyncClient(
                            transport=httpx.MockTransport(handle)))
                    else:
                        client = AsyncOpenAI(api_key='synthetic', base_url='http://fixture/v1',
                            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handle)))
                        cls = OAIChatModel if protocol == 'oai_chat' else OAIResponsesModel
                        model = cls(model_config(spec), client=client)
                    try:
                        await model.generate(ModelRequest('s', (), ()))
                    finally:
                        await model.aclose()
                    body = seen[0]
                    if protocol == 'oai_responses':
                        self.assertEqual(body['reasoning'], {'effort': expected or 'high'})
                        self.assertNotIn('thinking', body)
                    else:
                        self.assertEqual(body['thinking'], {'type': 'disabled' if mode == 'off' else 'enabled'})
                        key = 'reasoning_effort' if protocol == 'oai_chat' else 'output_config'
                        if mode == 'effort':
                            self.assertEqual(body[key], 'max' if protocol == 'oai_chat' else {'effort': 'max'})
                        else:
                            self.assertNotIn(key, body)
                    self.assertNotIn('thinking_format', body)

    def test_effort_aliases_and_rejection(self):
        aliases = {'minimal': 'low', 'low': 'low', 'medium': 'high', 'high': 'high',
                   'xhigh': 'high', 'max': 'max', 'ultra': 'max'}
        for protocol in ('oai_chat', 'oai_responses', 'anthropic_messages'):
            for alias, expected in aliases.items():
                with self.subTest(protocol=protocol, alias=alias):
                    spec = replace(spec_for('deepseek', protocol),
                        reasoning={'options': [alias], 'default': alias})
                    result = request_spec(spec, thinking=Thinking('effort', effort=alias))
                    actual = (result.parameters['output_config']['effort']
                              if protocol == 'anthropic_messages' else result.parameters['reasoning_effort'])
                    self.assertEqual(actual, expected)
            spec = spec_for('deepseek', protocol)
            with self.assertRaises(ModelConfigError):
                request_spec(spec, thinking=Thinking('budget', budget=2048))
            spec = replace(spec, reasoning={'options': ['bogus'], 'default': 'bogus'})
            with self.assertRaises(ModelConfigError):
                request_spec(spec, thinking=Thinking('effort', effort='bogus'))

    def test_protocol_specific_raw_controls(self):
        for protocol, values in (
                ('oai_chat', {'reasoning_effort': 'bogus'}),
                ('oai_chat', {'output_config': {'effort': 'high'}}),
                ('oai_chat', {'thinking': {'type': 'enabled'}, 'reasoning_effort': 'none'}),
                ('oai_responses', {'thinking': {'type': 'enabled'}}),
                ('anthropic_messages', {'reasoning_effort': 'high'}),
                ('anthropic_messages', {'output_config': {'effort': 'bogus'}})):
            with self.subTest(protocol=protocol, values=values), self.assertRaises(ModelConfigError):
                validate_dialect({'thinking_format': 'deepseek', **values}, protocol)

    def test_chat_tool_history_replays_all_reasoning(self):
        from nova.model.oai_chat import messages_for_chat
        messages = [
            {'role': 'assistant', 'content': {'text': 'prior',
                'metadata': {'reasoning_content': 'prior thought'}}},
            {'role': 'assistant', 'content': {'text': '',
                'metadata': {'reasoning_content': 'tool thought'},
                'calls': [{'id': 'c', 'name': 'lookup', 'args': {}}]}},
            {'role': 'tool', 'content': {'call_id': 'c', 'text': 'result'}},
        ]
        wire = messages_for_chat(messages, 'off')
        self.assertEqual(wire[0]['reasoning_content'], 'prior thought')
        self.assertEqual(wire[1]['reasoning_content'], 'tool thought')
