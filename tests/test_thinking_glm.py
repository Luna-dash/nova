"""GLM effort contracts shared by foreground and independent requests."""
from copy import deepcopy
from dataclasses import asdict
import json
import unittest

import httpx
from openai import AsyncOpenAI

from model_fixture import data
from nova.core.types import ModelRequest
from nova.model.adapters import make_adapter, worker_spec
from nova.model.independent import Thinking, request_spec
from nova.model.profiles import ModelConfigError, parse_model_config
from nova.model.resolve import resolve_model


def config_for(model, **parameters):
    raw = data()
    raw['models']['main']['model_id'] = model
    raw['models']['main'].pop('reasoning', None)
    raw['models']['main']['parameters'] = parameters
    return raw


class GLMEffortTests(unittest.TestCase):
    def test_main_and_independent_effort_matrix(self):
        for model, mapping in [
            ('glm-5.2', {'minimal': None, 'low': 'high', 'medium': 'high',
                         'high': 'high', 'xhigh': 'max', 'max': 'max'}),
            *[(model, {'minimal': 'low', 'low': 'low', 'medium': 'high',
                       'high': 'high', 'xhigh': 'max', 'max': 'max'})
              for model in ('glm-5.3', 'GLM-5.3-FLASH', 'z-ai/glm-5.3-flashx')],
        ]:
            raw = config_for(model)
            original = deepcopy(raw)
            config = parse_model_config(raw)
            base = resolve_model(config)
            for level, wire in mapping.items():
                with self.subTest(model=model, level=level):
                    main = resolve_model(config, overrides={'reasoning_effort': level})
                    independent = request_spec(base, thinking=Thinking('effort', effort=level))
                    expected = {'thinking': {'type': 'disabled' if wire is None else 'enabled'}}
                    if wire is not None:
                        expected['reasoning_effort'] = wire
                    controls = {'thinking', 'reasoning_effort'}
                    self.assertEqual({k: v for k, v in main.parameters.items() if k in controls}, expected)
                    self.assertEqual(independent.parameters, main.parameters)
                    self.assertEqual(request_spec(main).parameters, main.parameters)
                    self.assertEqual(main.reasoning_effort, level)
            self.assertEqual(raw, original)

    def test_native_parameters_validate_by_generation(self):
        for model, level in [('glm-4.7', 'high'), ('glm-5', 'max'),
                             ('glm-5.3', 'medium'), ('glm-5.3-flash', 'minimal'),
                             ('glm-5.3-flashx', 'none'), ('glm-5.2', 'turbo')]:
            with self.subTest(model=model, level=level), self.assertRaises(ModelConfigError):
                resolve_model(parse_model_config(config_for(model, reasoning_effort=level)))
        for model, level in [('glm-5.2', 'medium'), ('glm-5.2', 'minimal'),
                             ('glm-5.3', 'low'), ('glm-5.3-flash', 'max')]:
            with self.subTest(model=model, level=level):
                spec = resolve_model(parse_model_config(config_for(model, reasoning_effort=level)))
                self.assertEqual(spec.parameters['reasoning_effort'], level)

    def test_explicit_glm_and_presets_compile_effort(self):
        raw = config_for('glm-5.3', thinking_format='glm')
        raw['models']['main']['reasoning'] = {
            'options': ['quick', 'deep'], 'default': 'deep',
            'values': {'quick': 'low', 'deep': 'max'}}
        config = parse_model_config(raw)
        for level, wire in [('quick', 'low'), ('deep', 'max')]:
            result = resolve_model(config, overrides={'reasoning_effort': level})
            self.assertEqual(result.parameters['reasoning_effort'], wire)
            self.assertEqual(result.parameters['thinking'], {'type': 'enabled'})

    def test_explicit_override_and_worker_snapshot_keep_effort(self):
        raw = config_for('glm-5.3')
        config = parse_model_config(raw)
        spec = resolve_model(config, overrides={'reasoning_effort': 'xhigh'})
        restored = worker_spec({'resolved': asdict(spec)})
        self.assertEqual(restored.parameters['reasoning_effort'], 'max')
        self.assertEqual(restored.reasoning_effort, 'xhigh')
        self.assertNotIn('reasoning_effort', resolve_model(config, 'main', purpose='independent').parameters)
        changed = request_spec(restored, thinking=Thinking('effort', effort='low'))
        self.assertEqual(changed.parameters['reasoning_effort'], 'low')
        self.assertEqual(request_spec(changed).parameters['reasoning_effort'], 'low')

    def test_explicit_defaults_by_generation(self):
        for model, wire in [('glm-4.7', None), ('glm-5.2', 'max'), ('glm-5.3', 'max')]:
            raw = config_for(model, thinking_format='glm')
            raw['models']['main']['reasoning'] = {'options': ['max'], 'default': 'max'}
            with self.subTest(model=model):
                result = resolve_model(parse_model_config(raw))
                self.assertEqual(result.parameters.get('reasoning_effort'), wire)
                self.assertEqual(result.parameters['thinking'], {'type': 'enabled'})

    def test_explicit_off_removes_inherited_effort(self):
        spec = resolve_model(parse_model_config(config_for('glm-5.2', reasoning_effort='max')))
        result = request_spec(spec, thinking=Thinking('off'))
        self.assertEqual(result.parameters['thinking'], {'type': 'disabled'})
        self.assertNotIn('reasoning_effort', result.parameters)
        self.assertEqual(spec.parameters['reasoning_effort'], 'max')

    def test_off_and_budget_fail_instead_of_silently_downgrading(self):
        for model in ('glm-5.3', 'glm-5.3-flash', 'glm-5.3-flashx'):
            config = parse_model_config(config_for(model))
            spec = resolve_model(config)
            for thinking in (Thinking('off'), Thinking('effort', effort='none'), Thinking('budget', budget=4096)):
                with self.subTest(model=model, thinking=thinking), self.assertRaises(ModelConfigError):
                    request_spec(spec, thinking=thinking)
            with self.assertRaises(ModelConfigError):
                resolve_model(config, overrides={'reasoning_effort': 'none'})


class GLMTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_both_callers_emit_native_effort_in_sdk_request(self):
        for model, level, wire in [('glm-5.2', 'low', 'high'), ('glm-5.2', 'max', 'max'),
                                   ('glm-5.3', 'minimal', 'low'), ('glm-5.3-flash', 'medium', 'high'),
                                   ('glm-5.3-flashx', 'xhigh', 'max')]:
            raw = config_for(model, stream=False, thinking_format='glm', clear_thinking=False)
            raw['models']['main']['reasoning'] = {
                'options': ['minimal', 'low', 'medium', 'high', 'xhigh', 'max'], 'default': 'high'}
            config = parse_model_config(raw)
            for caller in ('main', 'independent'):
                with self.subTest(model=model, caller=caller):
                    seen = []

                    async def handler(request):
                        seen.append(json.loads(request.content))
                        return httpx.Response(200, json={'id': 'r', 'choices': [
                            {'index': 0, 'message': {'role': 'assistant', 'content': 'ok'},
                             'finish_reason': 'stop'}]})

                    if caller == 'main':
                        spec = resolve_model(config, overrides={'reasoning_effort': level})
                        spec = worker_spec({'resolved': asdict(spec)})
                    else:
                        spec = request_spec(resolve_model(config, 'main', purpose='independent'),
                                            thinking=Thinking('effort', effort=level))
                    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                        async with AsyncOpenAI(api_key='synthetic-test-key',
                                               base_url='http://fixture.invalid/v1', http_client=client) as sdk:
                            adapter = make_adapter(spec, client=sdk)
                            try:
                                await adapter.generate(ModelRequest('probe', ({'role': 'user', 'content': 'probe'},), ()))
                            finally:
                                await adapter.aclose()
                    self.assertEqual(len(seen), 1)
                    self.assertEqual(seen[0]['reasoning_effort'], wire)
                    self.assertEqual(seen[0]['thinking'], {'type': 'enabled'})
                    self.assertIs(seen[0]['clear_thinking'], False)
                    self.assertNotIn('thinking_format', seen[0])
