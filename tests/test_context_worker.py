import unittest
from dataclasses import asdict
from model_fixture import resolved
from unittest.mock import patch

from nova.context.note_builder import build_note as build
from nova.context.diagnostics import NoteBuildError
from nova.core.types import ModelReply


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    def envelope(self):
        return {'profile': {'resolved': {**asdict(resolved()), 'max_tokens': 4096, 'output_reserve': 4096},
                            'window': 128000, 'safety': 2048},
                'job': {'id': 'job', 'note_budget': 600,
                        'old_note': '', 'records': []}}

    async def test_output_limit_becomes_safe_revision_feedback(self):
        from unittest.mock import AsyncMock
        from nova.core.errors import ModelError
        model = AsyncMock()
        model.generate.side_effect = ModelError('private detail', category='output_limit')
        with patch('nova.context.note_builder.make_adapter', return_value=model):
            with self.assertRaises(NoteBuildError) as caught:
                await build(self.envelope())
        self.assertEqual(caught.exception.payload()['code'], 'truncated_response')
        self.assertTrue(caught.exception.retryable)
        self.assertNotIn('private detail', str(caught.exception.payload()))
        model.aclose.assert_awaited_once()

    async def test_last_revision_prefers_configured_fallback_only(self):
        from unittest.mock import AsyncMock
        import json
        for revision, expected in ((1, 'primary'), (2, 'backup')):
            envelope = self.envelope()
            envelope['profile']['resolved']['model_id'] = 'primary'
            backup = dict(envelope['profile']['resolved'], model_id='backup')
            envelope['profile']['fallback'] = [backup]
            envelope['job'].update(revision=revision,
                                   revision_feedback={'code': 'empty_note'})
            model = AsyncMock()
            model.generate.return_value = ModelReply(text='complete note')
            with patch('nova.context.note_builder.make_adapter', return_value=model) as factory:
                result = await build(envelope)
            self.assertEqual(factory.call_args.args[0].model_id, expected)
            self.assertEqual(result['model'], expected)
            request = model.generate.call_args.args[0]
            self.assertEqual(json.loads(request.messages[1]['content']['text'])['revision'], revision)
            model.aclose.assert_awaited_once()

    async def test_invalid_note_responses_are_retryable_and_safe(self):
        from unittest.mock import AsyncMock
        bodies = ('', '  ', None)
        for body in bodies:
            with self.subTest(body=body):
                model = AsyncMock()
                model.generate.return_value = ModelReply(text=body)
                with patch('nova.context.note_builder.make_adapter', return_value=model):
                    with self.assertRaises(NoteBuildError) as caught:
                        await build(self.envelope())
                self.assertTrue(caught.exception.retryable)
                self.assertEqual(caught.exception.category, 'validation')
                self.assertNotIn('private-provider-detail', str(caught.exception))
                model.aclose.assert_awaited_once()

    async def test_degraded_note_responses_are_rejected_as_retryable(self):
        from unittest.mock import AsyncMock
        bad_bodies = (
            '--- ... !!!',
            'I am sorry, I cannot summarize this conversation.',
            'Summarization failed due to policy.',
            '<analysis>thinking only without final summary</analysis>',
            '抱歉，我无法完成此摘要。',
        )
        for body in bad_bodies:
            with self.subTest(body=body):
                model = AsyncMock()
                model.generate.return_value = ModelReply(text=body)
                with patch('nova.context.note_builder.make_adapter', return_value=model):
                    with self.assertRaises(NoteBuildError) as caught:
                        await build(self.envelope())
                self.assertEqual(caught.exception.payload()['code'], 'degraded_note')
                self.assertTrue(caught.exception.retryable)
                model.aclose.assert_awaited_once()

    async def test_note_generation_uses_low_thinking_without_mutating_profile(self):
        from dataclasses import asdict, replace
        from nova.model.adapters import worker_spec
        spec = replace(worker_spec(self.envelope()['profile']),
                       model_id='gpt-6-luna',
                       reasoning={'options': ['max'], 'default': 'max', 'values': {}},
                       reasoning_effort='max',
                       parameters={'thinking': {'type': 'enabled'},
                                   'reasoning_effort': 'xhigh'})
        envelope = self.envelope()
        envelope['profile'] = {'resolved': asdict(spec), 'window': 128000, 'safety': 2048}
        seen = {}
        class Model:
            def __init__(self, actual):
                seen['spec'] = actual
            async def generate(self, request):
                return ModelReply(text='short note')
            async def aclose(self):
                pass
        with patch('nova.context.note_builder.make_adapter', Model):
            await build(envelope)
        self.assertEqual(seen['spec'].reasoning_effort, 'none')
        self.assertEqual(seen['spec'].parameters.get('reasoning_effort'), 'none')
        self.assertNotIn('thinking', seen['spec'].parameters)
        self.assertEqual(envelope['profile']['resolved']['reasoning_effort'], 'max')
        self.assertEqual(envelope['profile']['resolved']['parameters']['reasoning_effort'], 'xhigh')
        self.assertEqual(envelope['profile']['resolved']['reasoning']['options'], ['max'])

    async def test_valid_plain_text_note_preserves_body(self):
        from unittest.mock import AsyncMock
        model = AsyncMock()
        model.generate.return_value = ModelReply(text='短便签。')
        with patch('nova.context.note_builder.make_adapter', return_value=model):
            result = await build(self.envelope())
        self.assertEqual(result['note'], '短便签。')
        model.aclose.assert_awaited_once()

    async def test_oversized_input_rejected_before_client_creation(self):
        envelope = self.envelope()
        envelope['profile']['window'] = 6200
        envelope['job']['records'] = [{'message': {'role': 'user', 'content': {'text': 'x' * 9000}}}]
        with patch('nova.context.note_builder.make_adapter') as model:
            with self.assertRaisesRegex(NoteBuildError, 'code=input_window'):
                await build(envelope)
            model.assert_not_called()

    async def test_uncapped_request_publishes_only_body(self):
        envelope = self.envelope()
        envelope['profile']['resolved']['max_tokens'] = None
        seen = {}
        class Model:
            def __init__(self, config):
                seen['cap'] = config.max_tokens
            async def generate(self, request):
                seen['prompt'] = request.messages[0]['content']['text']
                return ModelReply(text='short note', metadata={
                    'finish_reason': 'stop', 'reasoning_content': 'not part of the note'})
            async def aclose(self):
                pass
        with patch('nova.context.note_builder.make_adapter', Model):
            result = await build(envelope)
        self.assertIsNone(seen['cap'])
        self.assertIn('final plain-text note only', seen['prompt'])
        self.assertEqual(result['note'], 'short note')
        self.assertNotIn('reasoning_content', result)
        envelope['profile']['window'] = 10
        with patch('nova.context.note_builder.make_adapter') as model:
            with self.assertRaisesRegex(NoteBuildError, 'input_window'):
                await build(envelope)
            model.assert_not_called()

    async def test_resolved_profile_preflights_reserve_not_generation_cap(self):
        from dataclasses import asdict, replace
        from nova.model.adapters import worker_spec
        for cap in (None, 128):
            with self.subTest(cap=cap):
                spec = replace(worker_spec(self.envelope()['profile']), max_tokens=cap,
                               context_window=5121, context_safety=1024, output_reserve=4096)
                envelope = self.envelope()
                envelope['profile'] = {'resolved': asdict(spec), 'window': 5121, 'safety': 1024}
                with patch('nova.context.note_builder.make_adapter') as model:
                    with self.assertRaisesRegex(NoteBuildError, 'code=input_window'):
                        await build(envelope)
                    model.assert_not_called()

    async def test_resolved_envelope_preserves_transport_parameters(self):
        from dataclasses import asdict, replace
        from nova.model.adapters import transport_config, worker_spec
        spec = replace(worker_spec(self.envelope()['profile']), parameters={
            'output_field': 'max_completion_tokens', 'reasoning_effort': 'low',
            'stream_usage': False})
        envelope = self.envelope()
        envelope['profile'] = {'resolved': asdict(spec), 'window': 128000, 'safety': 2048}
        seen = {}
        class Model:
            def __init__(self, spec):
                seen['config'] = transport_config(spec)
            async def generate(self, request):
                return ModelReply(text='short note', metadata={'finish_reason': 'stop'})
            async def aclose(self):
                pass
        with patch('nova.context.note_builder.make_adapter', Model):
            result = await build(envelope)
        self.assertEqual(seen['config'].parameters['output_field'], 'max_completion_tokens')
        self.assertEqual(seen['config'].parameters['reasoning_effort'], 'none')
        self.assertFalse(seen['config'].include_usage)
        self.assertEqual(result['note'], 'short note')
        self.assertIsNone(envelope['profile']['resolved']['credential_file'])
        self.assertNotIn('api_key', envelope['profile']['resolved'])

    async def test_valid_request_uses_independent_output_budget(self):
        class Model:
            def __init__(self, config):
                self.config = config
            async def generate(self, request):
                assert self.config.max_tokens == 4096
                assert not request.tools
                return ModelReply(text='short note', metadata={'finish_reason': 'stop'})
            async def aclose(self):
                pass
        with patch('nova.context.note_builder.make_adapter', Model):
            result = await build(self.envelope())
        self.assertEqual(result['note'], 'short note')
        self.assertEqual(result['job_id'], 'job')

    async def test_request_uses_remaining_deadline_and_shorter_model_limit(self):
        import time
        from unittest.mock import AsyncMock
        for limit in (2, 240):
            envelope = self.envelope()
            envelope['profile']['resolved']['read_timeout'] = limit
            envelope['deadline'] = time.monotonic() + 10
            model = AsyncMock()
            model.generate.return_value = ModelReply(text='note')
            with patch('nova.context.note_builder.make_adapter', return_value=model) as factory:
                await build(envelope)
            actual = factory.call_args.args[0].read_timeout
            self.assertGreater(actual, 0)
            self.assertLessEqual(actual, min(limit, 10))
            if limit == 2:
                self.assertEqual(actual, 2)

    async def test_expired_deadline_does_not_create_client(self):
        import time
        envelope = self.envelope()
        envelope['deadline'] = time.monotonic() - 1
        with patch('nova.context.note_builder.make_adapter') as factory:
            with self.assertRaises(TimeoutError):
                await build(envelope)
            factory.assert_not_called()

    async def test_deadline_bounds_adapter_even_without_transport_timeout(self):
        import asyncio
        import time
        from unittest.mock import AsyncMock
        envelope = self.envelope()
        envelope['deadline'] = time.monotonic() + .2
        model = AsyncMock()
        async def slow(request):
            await asyncio.sleep(10)
        model.generate.side_effect = slow
        with patch('nova.context.note_builder.make_adapter', return_value=model):
            with self.assertRaises(TimeoutError):
                await build(envelope)
        model.generate.assert_awaited_once()
        model.aclose.assert_awaited_once()

    async def test_worker_deadline_has_safe_timeout_diagnostic(self):
        import asyncio
        import time
        from unittest.mock import AsyncMock
        from nova.context.diagnostics import worker_failure
        envelope = self.envelope()
        envelope['profile']['timeout'] = .03
        envelope['deadline'] = time.monotonic() + .03
        model = AsyncMock()
        async def slow(request):
            await asyncio.sleep(10)
        model.generate.side_effect = slow
        with patch('nova.context.note_builder.make_adapter', return_value=model):
            with self.assertRaises(TimeoutError) as caught:
                await build(envelope)
        safe = worker_failure(caught.exception, .03)
        self.assertEqual(safe.payload(), dict(category='timeout', stage='worker',
                                             retryable=True, elapsed=.03))
        model.aclose.assert_awaited_once()
