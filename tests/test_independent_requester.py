"""Independent requests use synthetic profiles and adapters, never real credentials."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from model_fixture import data, resolved
from nova.core.types import ModelReply, ModelRequest
from nova.model.independent import IndependentRequester, Thinking, request_spec, resolve_independent
class LowThinkingPolicyTests(unittest.TestCase):
    def test_off_or_lowest_native_effort_is_isolated(self):
        from nova.model.independent import low_thinking_spec
        from nova.model.thinking import supported_efforts
        cases = [
            ('glm-5.3', 'oai_chat', {'thinking': {'type': 'enabled'}, 'reasoning_effort': 'low'}),
            ('qwen3-32b', 'oai_chat', {'enable_thinking': False}),
            ('kimi-k3', 'oai_chat', {'reasoning_effort': 'low'}),
            ('qwen3.8-omni-flash', 'oai_chat', {'reasoning_effort': 'none'}),
            ('gemini-3-pro-preview', 'oai_chat', {'reasoning_effort': 'low'}),
            ('renamed-route', 'oai_chat', {'reasoning_effort': 'none'}),
            ('claude-sonnet-4-6', 'anthropic_messages', {'thinking': {'type': 'disabled'}}),
        ]
        for name, protocol, expected in cases:
            with self.subTest(name=name):
                spec = replace(resolved(), model_id=name, protocol=protocol,
                               reasoning=None, reasoning_effort='high',
                               parameters={'reasoning_effort': 'high', 'store': False})
                before = deepcopy(spec)
                result = low_thinking_spec(spec)
                self.assertEqual(result.parameters, {'store': False, **expected})
                self.assertEqual(result.max_tokens, 1024)
                self.assertEqual(result.output_reserve, 1024)
                self.assertEqual(spec, before)
                levels = supported_efforts(replace(spec, parameters={}))
                if name in ('glm-5.3', 'kimi-k3', 'gemini-3-pro-preview'):
                    self.assertNotIn('none', levels)
                else:
                    self.assertIn('none', levels)

    def test_low_thinking_uses_internal_off_without_adding_a_preset(self):
        from nova.model.independent import low_thinking_spec
        spec = replace(resolved(), model_id='gpt-6-luna',
                       reasoning={'options': ['max'], 'default': 'max', 'values': {}},
                       reasoning_effort='max', parameters={'reasoning_effort': 'xhigh'})
        before = deepcopy(spec)
        result = low_thinking_spec(spec)
        self.assertEqual(result.parameters, {'reasoning_effort': 'none'})
        self.assertEqual(result.reasoning, spec.reasoning)
        self.assertEqual(spec, before)

    def test_declared_efforts_are_ranked_and_budget_keeps_text_room(self):
        from nova.model.independent import low_thinking_spec
        spec = replace(resolved(), reasoning={
            'options': ['high', 'low'], 'default': 'high', 'values': {}},
            parameters={'thinking_format': 'openai', 'thinking_supports_off': False})
        self.assertEqual(low_thinking_spec(spec).parameters['reasoning_effort'], 'low')
        budget = replace(spec, protocol='anthropic_messages', reasoning=None,
                         max_output_tokens=4096, parameters={
                             'thinking_format': 'anthropic_budget',
                             'thinking_supports_off': False, 'thinking_budget_min': 1024,
                             'thinking_budget_max': 2048, 'thinking_budget': 2048,
                             'thinking': {'type': 'enabled'}})
        before = deepcopy(budget)
        result = low_thinking_spec(budget)
        self.assertEqual(result.max_tokens, 2048)
        self.assertEqual(result.output_reserve, 2048)
        self.assertEqual(result.parameters['thinking_budget'], 1024)
        self.assertEqual(budget, before)
        with self.assertRaises(ModelConfigError):
            low_thinking_spec(replace(budget, max_output_tokens=1500))


from nova.model.profiles import ModelConfigError, parse_model_config


class ConfigurationTests(unittest.TestCase):
    def test_explicit_main_effort_removes_opposite_profile_controls(self):
        from nova.model.resolve import resolve_model
        raw = data()
        raw['models']['main']['reasoning'] = {'options': ['none', 'high'], 'default': 'high'}
        raw['models']['main']['parameters'].update(thinking={'type': 'enabled'},
                                                 thinking_budget=2048, reasoning_summary='auto')
        config = parse_model_config(raw)
        inherited = resolve_model(config)
        self.assertIn('thinking_budget', inherited.parameters)
        spec = resolve_model(config, overrides={'reasoning_effort': 'none'})
        self.assertNotIn('thinking_budget', spec.parameters)
        self.assertNotIn('reasoning_summary', spec.parameters)
        self.assertNotIn('thinking', spec.parameters)
        self.assertEqual(spec.parameters['reasoning_effort'], 'none')

    def test_raw_parameters_cannot_bypass_intent_or_schema(self):
        for values in ({'thinking_budget': 2048}, {'reasoning_effort': 'none'},
                       {'thinking': {'type': 'enabled'}}, {'stream': 'no'}, {'unknown': True}):
            with self.subTest(values=values), self.assertRaises(ModelConfigError):
                request_spec(resolved(), parameters=values)

    def test_inherited_anthropic_budget_still_checked_after_output_override(self):
        spec = replace(resolved(), protocol='anthropic_messages', max_output_tokens=8192,
                       max_tokens=4096, parameters={'thinking_budget': 2048})
        with self.assertRaises(ModelConfigError):
            request_spec(spec, max_tokens=1024)

    def test_main_run_does_not_leak_and_overrides_win(self):
        raw = data()
        raw['models']['note']['reasoning'] = {'options': ['none'], 'default': 'none'}
        config = parse_model_config(raw)
        spec = resolve_independent(config, 'note', preset={'read_timeout': 45, 'max_tokens': 100},
                                   overrides={'read_timeout': 67})
        self.assertEqual((spec.purpose, spec.read_timeout, spec.reasoning_effort, spec.max_tokens),
                         ('independent', 67, 'none', 100))
        self.assertEqual(spec.context_safety, 2048)
        self.assertNotIn('stream', spec.parameters)
        self.assertEqual(resolve_independent(config, 'note').read_timeout, 600)
        self.assertNotIn('max_tokens', config.run)
        self.assertNotIn('reasoning_effort', config.run)
        self.assertNotIn('read_timeout', config.run)

    def test_thinking_modes_and_private_parameters(self):
        spec = replace(resolved(), max_output_tokens=8192,
                       reasoning={'options': ['none', 'deep'], 'default': 'deep',
                       'values': {'none': 'none', 'deep': 'high'}}, reasoning_effort='deep',
                       parameters={'reasoning_effort': 'high', 'reasoning_summary': 'auto',
                                   'thinking': {'type': 'enabled'}, 'thinking_budget': 2048})
        original = deepcopy(spec)
        for protocol in ('oai_chat', 'oai_responses', 'anthropic_messages'):
            with self.subTest(protocol=protocol):
                source = replace(spec, protocol=protocol)
                off = request_spec(source, thinking=Thinking('off'))
                self.assertNotIn('thinking_budget', off.parameters)
                self.assertNotIn('reasoning_summary', off.parameters)
                if protocol.startswith('oai_'):
                    self.assertEqual(off.parameters['reasoning_effort'], 'none')
                else:
                    self.assertNotIn('reasoning_effort', off.parameters)
                effort = Thinking('budget', budget=2048) if protocol == 'anthropic_messages' else Thinking(
                    'effort', effort='deep')
                on = request_spec(source, thinking=effort, max_tokens=4096)
                self.assertEqual(on.parameters.get('thinking_budget') if protocol == 'anthropic_messages'
                                 else on.parameters['reasoning_effort'],
                                 2048 if protocol == 'anthropic_messages' else 'high')
        self.assertEqual(spec, original)
        copied = request_spec(spec)
        copied.parameters['thinking']['type'] = 'changed'
        self.assertEqual(spec, original)

    def test_reject_unsupported_or_conflicting_intent(self):
        spec = replace(resolved(), reasoning={'options': ['high'], 'default': 'high'})
        for intent in (Thinking('effort', effort='unknown'), Thinking('budget', budget=1024)):
            with self.subTest(intent=intent), self.assertRaises(ModelConfigError):
                request_spec(spec, thinking=intent)
        for kwargs in ({'mode': 'off', 'effort': 'high'}, {'mode': 'effort'},
                       {'mode': 'budget', 'budget': True}, {'mode': 'unknown'}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ModelConfigError):
                Thinking(**kwargs)
        with self.assertRaises(ModelConfigError):
            request_spec(spec, max_tokens=0)
        with self.assertRaises(ModelConfigError):
            request_spec(replace(spec, max_output_tokens=10), max_tokens=11)


class ExecutionTests(unittest.IsolatedAsyncioTestCase):
    def request(self):
        return ModelRequest('independent-test', ({'role': 'user', 'content': 'probe'},), ())

    async def test_success_closes_and_snapshots_inputs(self):
        spec = resolved()
        requester = IndependentRequester(spec)
        request = self.request()
        reply = ModelReply('OK', usage={'reasoning_tokens': 35})
        async def generate(value):
            value.messages[0]['content'] = 'adapter mutation'
            return reply
        adapter = SimpleNamespace(generate=AsyncMock(side_effect=generate), aclose=AsyncMock())
        with patch('nova.model.adapters.make_adapter', return_value=adapter):
            self.assertIs(await requester.generate(request, timeout=1), reply)
        adapter.generate.assert_awaited_once()
        adapter.aclose.assert_awaited_once()
        self.assertEqual(request.messages[0]['content'], 'probe')
        self.assertEqual(requester.spec, spec)

    async def test_concurrent_calls_keep_independent_thinking_and_request_snapshots(self):
        spec = replace(resolved(), reasoning={'options': ['none', 'high'], 'default': 'high'})
        requester = IndependentRequester(spec)
        request = self.request()
        created = []
        ready = asyncio.Event()

        def factory(call_spec):
            created.append(call_spec)
            if len(created) == 2:
                ready.set()

            async def generate(value):
                await ready.wait()
                self.assertEqual(value.messages[0]['content'], 'probe')
                value.messages[0]['content'] = call_spec.reasoning_effort
                return ModelReply(call_spec.reasoning_effort)

            return SimpleNamespace(generate=generate, aclose=AsyncMock())

        with patch('nova.model.adapters.make_adapter', side_effect=factory):
            replies = await asyncio.wait_for(asyncio.gather(
                requester.generate(request, thinking=Thinking('off')),
                requester.generate(request, thinking=Thinking('effort', effort='high'))), timeout=1)
        self.assertEqual([reply.text for reply in replies], ['none', 'high'])
        self.assertEqual(created[0].parameters['reasoning_effort'], 'none')
        self.assertNotIn('thinking', created[0].parameters)
        self.assertNotIn('thinking', created[1].parameters)
        self.assertEqual(requester.spec, spec)
        self.assertEqual(request.messages[0]['content'], 'probe')

    async def test_timeout_cancel_and_stream_deadline_close(self):
        for mode in ('timeout', 'cancel', 'first_text', 'stall'):
            with self.subTest(mode=mode):
                started = asyncio.Event()
                async def generate(request):
                    started.set()
                    if mode == 'stall':
                        from nova.model.stream_progress import text_progress
                        text_progress('fragment')
                    await asyncio.sleep(10)
                adapter = SimpleNamespace(generate=AsyncMock(side_effect=generate), aclose=AsyncMock())
                with patch('nova.model.adapters.make_adapter', return_value=adapter):
                    kwargs = {'timeout': .03} if mode == 'timeout' else {}
                    if mode in ('first_text', 'stall'):
                        kwargs.update(first_timeout=.05, stall_timeout=.02)
                    task = asyncio.create_task(IndependentRequester(resolved()).generate(self.request(), **kwargs))
                    await started.wait()
                    if mode == 'cancel':
                        task.cancel()
                    with self.assertRaises(asyncio.CancelledError if mode == 'cancel' else TimeoutError):
                        await task
                adapter.generate.assert_awaited_once()
                adapter.aclose.assert_awaited_once()

    async def test_close_failure_does_not_replace_original_error_or_cancel(self):
        for error in (RuntimeError('original'), asyncio.CancelledError()):
            model = SimpleNamespace(generate=AsyncMock(side_effect=error),
                                    aclose=AsyncMock(side_effect=RuntimeError('close')))
            with patch('nova.model.adapters.make_adapter', return_value=model):
                with self.assertRaises(type(error)) as caught:
                    await IndependentRequester(resolved()).generate(self.request())
                self.assertIs(caught.exception, error)
                model.aclose.assert_awaited_once()

    async def test_stall_without_first_timeout_is_rejected(self):
        with patch('nova.model.adapters.make_adapter') as factory:
            with self.assertRaises(ModelConfigError):
                await IndependentRequester(resolved()).generate(self.request(), stall_timeout=1)
            factory.assert_not_called()

    async def test_failure_no_retry_and_no_adapter_when_expired_or_oversized(self):
        adapter = SimpleNamespace(generate=AsyncMock(side_effect=RuntimeError('upstream')), aclose=AsyncMock())
        with patch('nova.model.adapters.make_adapter', return_value=adapter):
            with self.assertRaises(RuntimeError):
                await IndependentRequester(resolved()).generate(self.request())
        adapter.generate.assert_awaited_once()
        adapter.aclose.assert_awaited_once()
        with patch('nova.model.adapters.make_adapter') as factory:
            with self.assertRaises(TimeoutError):
                await IndependentRequester(resolved()).generate(self.request(),
                                                               deadline=asyncio.get_running_loop().time() - 1)
            with self.assertRaisesRegex(ValueError, 'text_window_exceeded'):
                await IndependentRequester(replace(resolved(), context_window=1)).generate(self.request())
            factory.assert_not_called()
