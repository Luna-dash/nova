"""Official Qwen, GLM and Kimi request contracts (no live API calls)."""
from copy import deepcopy
from dataclasses import replace
import unittest

from model_fixture import data
from nova.model.profiles import ModelConfigError, parse_model_config
from nova.model.independent import Thinking, request_spec
from nova.model.thinking_auto import automatic_format
from nova.model.thinking_formats import chat_thinking_kwargs, validate_dialect
from test_thinking_auto import automatic_spec


class OfficialThinkingTests(unittest.TestCase):
    def test_new_effort_models(self):
        for model, expected in [
            ('qwen3.8-omni-flash', ['none', 'low', 'low', 'medium', 'xhigh', 'xhigh', 'xhigh']),
            ('moonshotai/kimi-k3.1-pro', [None, 'low', 'low', 'high', 'high', 'max', 'max']),
            ('kimi-k3', [None, 'low', 'low', 'high', 'high', 'max', 'max']),
        ]:
            for level, wire in zip(('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'), expected):
                with self.subTest(model=model, level=level):
                    source = automatic_spec(model)
                    original = deepcopy(source)
                    if wire is None:
                        with self.assertRaises(ModelConfigError):
                            request_spec(source, thinking=Thinking('effort', effort=level))
                    else:
                        result = request_spec(source, thinking=Thinking('effort', effort=level))
                        self.assertEqual(chat_thinking_kwargs(result.parameters), {'reasoning_effort': wire})
                        self.assertEqual(request_spec(result).parameters, result.parameters)
                    self.assertEqual(source, original)

    def test_switch_only_models(self):
        for model, field in [('qwen3.6-plus', 'enable_thinking'), ('glm-5', 'thinking'),
                             ('kimi-k2.5', 'thinking'), ('kimi-k2.6', 'thinking')]:
            for level in ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'):
                with self.subTest(model=model, level=level):
                    spec = request_spec(automatic_spec(model), thinking=Thinking('effort', effort=level))
                    value = level != 'none' if field == 'enable_thinking' else {
                        'type': 'disabled' if level == 'none' else 'enabled'}
                    self.assertEqual(chat_thinking_kwargs(spec.parameters), {'extra_body': {field: value}})

    def test_forced_thinking_models(self):
        for model in ('qwen3.7-max-preview', 'qwen3.7-max-2026-05-17', 'qwen3.8-2.4t-a95b',
                      'qwen3-235b-a22b-thinking-2507', 'qwq-plus', 'glm-5.3',
                      'kimi-k2-thinking', 'kimi-k2.7-code', 'kimi-k3', 'kimi-k3.1-pro'):
            for intent in (Thinking('off'), Thinking('effort', effort='none')):
                with self.subTest(model=model, intent=intent):
                    with self.assertRaises(ModelConfigError):
                        request_spec(automatic_spec(model), thinking=intent)
        for model in ('qwen3.7-max', 'qwen3.6-plus', 'qwen3.5-35b-a3b', 'glm-5.2', 'kimi-k2.6'):
            request_spec(automatic_spec(model), thinking=Thinking('off'))

    def test_budget_limits_and_on_defaults(self):
        for model, effort in [('qwen3.8-omni-flash', 'xhigh'), ('kimi-k3', 'max')]:
            with self.subTest(model=model):
                spec = request_spec(automatic_spec(model), thinking=Thinking('on'))
                self.assertEqual(chat_thinking_kwargs(spec.parameters), {'reasoning_effort': effort})
                with self.assertRaises(ModelConfigError):
                    request_spec(automatic_spec(model), thinking=Thinking('budget', budget=2048))
        spec = request_spec(automatic_spec('qwen3.6-plus'), thinking=Thinking('budget', budget=2048))
        self.assertEqual(chat_thinking_kwargs(spec.parameters), {
            'extra_body': {'enable_thinking': True, 'thinking_budget': 2048}})

    def test_preserved_thinking_options_and_profile_parser(self):
        for fmt, model, controls in [
            ('glm', 'glm-5', {'clear_thinking': False}),
            ('kimi', 'kimi-k2.6', {'thinking': {'type': 'enabled', 'keep': 'all'}}),
        ]:
            with self.subTest(fmt=fmt):
                document = data()
                document['models']['main']['parameters'] = {'thinking_format': fmt, **controls}
                parse_model_config(document)
                source = replace(automatic_spec(model), parameters={'thinking_format': fmt, **controls})
                result = request_spec(source, thinking=Thinking('on'))
                wire = chat_thinking_kwargs(result.parameters)
                for key, value in controls.items():
                    self.assertEqual(wire['extra_body'][key], value)

    def test_invalid_provider_combinations(self):
        for values in [
            {'thinking_format': 'kimi_effort', 'reasoning_effort': 'none'},
            {'thinking_format': 'kimi_effort', 'reasoning_effort': 'medium'},
            {'thinking_format': 'kimi_effort', 'thinking': {'type': 'enabled'}},
            {'thinking_format': 'kimi_effort', 'thinking': {'keep': 'all'}},
            {'thinking_format': 'kimi', 'thinking': {'type': 'enabled', 'keep': 'none'}},
            {'thinking_format': 'qwen_omni', 'thinking_budget': 100},
            {'thinking_format': 'qwen_omni', 'enable_thinking': True},
            {'thinking_format': 'glm', 'clear_thinking': 'false'},
            {'thinking_format': 'qwen', 'clear_thinking': False},
        ]:
            with self.subTest(values=values), self.assertRaises(ModelConfigError):
                validate_dialect(values, 'oai_chat')

    def test_inherited_native_controls(self):
        for model, controls in [
            ('kimi-k3', {'thinking': {'keep': 'all'}}),
            ('kimi-k3', {'reasoning_effort': 'medium'}),
            ('kimi-k2.7-code', {'thinking': {'type': 'disabled'}}),
            ('glm-5.3', {'thinking': {'type': 'disabled'}}),
            ('qwen3.8-2.4t-a95b', {'enable_thinking': False}),
            ('qwen3.8-omni-flash', {'enable_thinking': True}),
        ]:
            with self.subTest(model=model, controls=controls), self.assertRaises(ModelConfigError):
                request_spec(replace(automatic_spec(model), parameters=controls))
        for model, controls in [
            ('kimi-k3', {'reasoning_effort': 'max'}),
            ('kimi-k2.6', {'thinking': {'type': 'enabled', 'keep': None}}),
            ('glm-5', {'thinking': {'type': 'enabled'}, 'clear_thinking': False}),
            ('qwen3.6-plus', {'enable_thinking': False}),
            ('renamed-route', {'reasoning_effort': 'custom'}),
        ]:
            with self.subTest(model=model, controls=controls):
                source = replace(automatic_spec(model), parameters=controls)
                self.assertEqual(request_spec(source).parameters, controls)

    def test_name_boundaries_and_protocol_fallback(self):
        self.assertEqual(automatic_format('qwen/qwen3.8-omni-flash', 'oai_chat'), 'qwen_omni')
        self.assertEqual(automatic_format('moonshotai/kimi-k3', 'oai_chat'), 'kimi_effort')
        for model in ('relay-kimi-k3', 'proxy/kimi-k3', 'moonshotai/gpt-5'):
            self.assertEqual(automatic_format(model, 'oai_chat'), 'openai')
        self.assertEqual(automatic_format('kimi-k3', 'oai_responses'), 'openai')
