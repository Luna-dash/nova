import asyncio
import json
import unittest
from dataclasses import asdict
from model_fixture import resolved
from unittest.mock import AsyncMock, Mock, patch

from nova.context.diagnostics import NoteBuildError, NoteTimeoutError, worker_failure
from nova.context.note_builder import InProcessNoteBuilder
from nova.model.oai_chat import ModelError


class DiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_allowlisted_payload_rejects_untrusted_types(self):
        for value in ['SECRET', [], {}, None, 42]:
            error = NoteBuildError(value, stage=value, code=value, retryable='SECRET', elapsed=float('nan'))
            self.assertEqual(error.payload(), dict(category='worker', stage='process',
                                                   retryable=False, elapsed=0))
            self.assertNotIn('SECRET', str(error))

    async def test_model_classification_never_serializes_message_or_cause(self):
        for category in ['timeout', 'authentication', 'rate_limit', 'server',
                         'connection', 'protocol', 'request']:
            error = ModelError('SECRET prompt', category=category, retryable=True)
            error.__cause__ = RuntimeError('SECRET credential')
            safe = worker_failure(error, 1.25)
            self.assertEqual(safe.category, category)
            self.assertEqual(safe.stage, 'model')
            self.assertTrue(safe.retryable)
            self.assertNotIn('SECRET', json.dumps(safe.payload()) + str(safe))

    async def test_in_process_builder_sanitizes_model_failure(self):
        profile = {'resolved': {**asdict(resolved()), 'max_tokens': 4096, 'output_reserve': 4096},
                   'window': 128000, 'safety': 2048}
        builder = InProcessNoteBuilder(profile, timeout=5)
        model = AsyncMock()
        model.generate.side_effect = ModelError('SECRET prompt and key', category='rate_limit', retryable=True)
        with patch('nova.context.note_builder.make_adapter', return_value=model):
            with self.assertRaises(NoteBuildError) as caught:
                await builder.build({'id': 'test', 'old_note': '', 'records': []})
        self.assertEqual(caught.exception.category, 'rate_limit')
        self.assertEqual(caught.exception.stage, 'model')
        self.assertTrue(caught.exception.retryable)
        self.assertNotIn('SECRET', str(caught.exception))
        model.aclose.assert_awaited_once()

    async def test_in_process_builder_timeout_raises_note_timeout_error(self):
        profile = {'resolved': {**asdict(resolved()), 'max_tokens': 4096, 'output_reserve': 4096},
                   'window': 128000, 'safety': 2048}
        builder = InProcessNoteBuilder(profile, timeout=0.05)
        model = AsyncMock()

        async def slow(request):
            await asyncio.sleep(10)

        model.generate.side_effect = slow
        with patch('nova.context.note_builder.make_adapter', return_value=model):
            with self.assertRaises(TimeoutError) as caught:
                await builder.build({'id': 'timeout', 'old_note': '', 'records': []})
        self.assertIsInstance(caught.exception, NoteTimeoutError)
        self.assertEqual(caught.exception.category, 'timeout')
        self.assertTrue(caught.exception.retryable)
        model.aclose.assert_awaited_once()

    async def test_manager_records_diagnostic_without_publishing(self):
        from nova.context.manager import ContextManager

        class FailingBuilder:
            async def build(self, job):
                raise NoteBuildError('authentication', stage='model', elapsed=2)

        store = Mock()
        manager = ContextManager(store, 'session', FailingBuilder())
        candidate, job = await manager._build_candidate_sync(
            [{'id': 'm1', 'seq': 1, 'message': {'role': 'user', 'content': {'text': 'hi'}}}],
            {'version': 0, 'note': '', 'through_seq': 0, 'trimmed_seq': 0},
        )
        self.assertIsNone(candidate)
        self.assertIn('authentication', manager.error)
        self.assertIn('stage=model', manager.error)
        self.assertIn('retryable=False', manager.error)
        self.assertIsNone(manager.task)
        store.context_failure.assert_called_once_with(
            'session', job['id'],
            dict(category='authentication', stage='model', retryable=False, elapsed=2))
