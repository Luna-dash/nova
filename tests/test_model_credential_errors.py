"""Credential failures use synthetic files, never user keys or live providers."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from model_fixture import data, resolved, write_config
from nova.core.errors import ModelError
from nova.core.types import ModelReply, ModelRequest
from nova.model.adapters import make_adapter
from nova.model.credentials import read_credential
from nova.model.independent import IndependentRequester
from nova.model.retry import recover_request
from nova.runtime import make_model


class CredentialErrorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'channels.toml'
        self.spec = replace(resolved(), credential_file=str(self.path))
        self.request = ModelRequest('fixture', ({'role': 'user', 'content': 'hi'},), ())

    def assert_authentication(self, error):
        self.assertEqual(error.category, 'authentication')
        self.assertFalse(error.retryable)
        self.assertNotIn('fixture-secret', str(error))
        self.assertIsNone(error.__cause__)

    def test_known_credential_failures_are_redacted_authentication_errors(self):
        cases = [None, b'[channels.gateway]\napi_key = ""\n',
                 b'[channels.gateway]\napi_key = "  "\n',
                 b'[channels.gateway]\napi_key = 7\n',
                 b'[channels.gateway]\n', b'[channels.other]\napi_key="fixture-secret"\n',
                 b'[channels.gateway]\napi_key="fixture-secret-broken', b'\xff']
        for content in cases:
            with self.subTest(content=content):
                if content is not None:
                    self.path.write_bytes(content)
                with self.assertRaises(ModelError) as caught:
                    read_credential(self.spec)
                self.assert_authentication(caught.exception)
        with self.assertRaises(ModelError) as caught:
            read_credential(replace(self.spec, credential_file=None))
        self.assert_authentication(caught.exception)
        with patch('nova.model.credentials.read_layer', side_effect=PermissionError('fixture-secret')):
            with self.assertRaises(ModelError) as caught:
                read_credential(self.spec)
            self.assert_authentication(caught.exception)

    def test_all_protocol_adapters_share_authentication_boundary(self):
        self.path.write_text('[channels.gateway]\napi_key=""\n', encoding='utf8')
        for protocol in ('oai_chat', 'oai_responses', 'anthropic_messages'):
            with self.subTest(protocol=protocol), self.assertRaises(ModelError) as caught:
                make_adapter(replace(self.spec, protocol=protocol))
            self.assert_authentication(caught.exception)

    async def test_independent_request_reports_authentication_without_network(self):
        with self.assertRaises(ModelError) as caught:
            await IndependentRequester(self.spec).generate(self.request)
        self.assert_authentication(caught.exception)

    async def test_lazy_runtime_skips_bad_primary_and_backup_without_retrying(self):
        config = data()
        config['models']['third'] = {**config['models']['note'], 'model_id': 'third'}
        config['fallback'] = {'main': ['note', 'third']}
        root = write_config(Path(self.temp.name) / 'config', config)
        model = make_model(SimpleNamespace(config_dir=root, tool_result_view='off'))
        # Simulate credential removal after configuration/snapshot resolution.
        (root / 'channels.toml').write_text('[channels.gateway]\napi_key=""\n', encoding='utf8')
        calls, events = [], []

        class Healthy:
            async def generate(inner, request):
                self.assertEqual(request, replace(self.request, prepared_context=True))
                return ModelReply('healthy')

            async def aclose(inner):
                pass

        def adapter(spec, **kwargs):
            calls.append(spec.profile_id)
            return Healthy() if spec.profile_id == 'third' else make_adapter(spec, **kwargs)

        with patch('nova.model.adapters.make_adapter', side_effect=adapter), \
                patch('nova.model.retry.asyncio.sleep') as sleep:
            try:
                reply = await recover_request(model, self.request, retries=3, timeout=5,
                                              emit=lambda *args, **kwargs: events.append((args, kwargs)))
            finally:
                await model.aclose()
        self.assertEqual(reply.text, 'healthy')
        self.assertEqual(calls, ['main', 'note', 'third'])
        self.assertEqual(model.active, 2)
        sleep.assert_not_called()
        self.assertEqual(sum(args[0] == 'fallback' for args, _ in events), 2)

    async def test_no_fallback_ends_with_authentication_not_retry_or_crash(self):
        root = write_config(Path(self.temp.name) / 'config', data(), key='')
        model = make_model(SimpleNamespace(config_dir=root, tool_result_view='off'))
        with patch('nova.model.retry.asyncio.sleep') as sleep:
            try:
                with self.assertRaises(ModelError) as caught:
                    await recover_request(model, self.request, retries=3, timeout=5,
                                          emit=lambda *args, **kwargs: None)
            finally:
                await model.aclose()
        self.assert_authentication(caught.exception)
        self.assertIsNone(caught.exception.diagnostics)
        sleep.assert_not_called()

    async def test_adapter_programming_error_does_not_trigger_fallback(self):
        config = data()
        config['fallback'] = {'main': ['note']}
        root = write_config(Path(self.temp.name) / 'config', config)
        model = make_model(SimpleNamespace(config_dir=root, tool_result_view='off'))
        with patch('nova.model.adapters.make_adapter', side_effect=ValueError('adapter bug')) as adapter:
            try:
                with self.assertRaisesRegex(ValueError, 'adapter bug'):
                    await recover_request(model, self.request, retries=3, timeout=5,
                                          emit=lambda *args, **kwargs: None)
            finally:
                await model.aclose()
        self.assertEqual(adapter.call_count, 1)
        self.assertEqual(model.active, 0)
