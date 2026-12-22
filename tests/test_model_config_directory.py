"""Independent layered configuration and credential-boundary integration tests."""
from contextlib import nullcontext
from dataclasses import asdict, replace
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import httpx

from nova.core.errors import ModelError
from nova.core.types import ModelRequest
from nova.model.adapters import make_adapter
from nova.model.credentials import read_credential
from nova.model.profiles import ModelConfigError, load_model_config
from nova.model.resolve import resolve_model


class DirectoryConfigTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        templates = Path(__file__).resolve().parents[1] / 'examples' / 'config'
        for source in templates.glob('*.toml'):
            shutil.copyfile(source, self.root / source.name)
        self.write_key('fixture-secret-one')

    def write_key(self, key):
        (self.root / 'channels.toml').write_text(
            '[channels.axonhub]\n'
            'base_url = "https://fixture.invalid/v1"\n'
            f'api_key = {json.dumps(key)}\n', encoding='utf-8')

    def test_resolution_and_serialization_never_retain_secret(self):
        config = load_model_config(self.root)
        main = resolve_model(config)
        note = resolve_model(config, purpose='compaction')
        self.assertEqual((main.profile_id, note.profile_id), ('gpt-sol', 'fastext'))
        self.assertEqual(note.protocol, 'oai_chat')
        self.assertEqual(note.max_tokens, 4096)
        self.assertEqual(main.max_tokens, config.models['gpt-sol'].max_tokens)
        self.assertEqual(main.output_reserve, main.max_tokens)
        self.assertNotIn('fixture-secret-one', repr(config) + json.dumps(asdict(main)))
        self.assertEqual(read_credential(main), 'fixture-secret-one')
        self.write_key('fixture-secret-two')
        self.assertEqual(read_credential(main), 'fixture-secret-two')

    def test_empty_or_malformed_credential_has_actionable_redacted_error(self):
        self.write_key('')
        spec = resolve_model(load_model_config(self.root))
        with self.assertRaisesRegex(ModelError, 'fill api_key') as caught:
            read_credential(spec)
        self.assertEqual(caught.exception.category, 'authentication')
        self.assertFalse(caught.exception.retryable)
        (self.root / 'channels.toml').write_text(
            '[channels.axonhub]\napi_key="fixture-secret-broken', encoding='utf-8')
        for operation in (lambda: load_model_config(self.root), lambda: read_credential(spec)):
            with self.assertRaises((ModelConfigError, ModelError)) as caught:
                operation()
            self.assertNotIn('fixture-secret', str(caught.exception))

    def test_layers_reject_wrong_fields_and_missing_files(self):
        settings = self.root / 'settings.toml'
        settings.write_text('api_key="misplaced"\n', encoding='utf-8')
        with self.assertRaises(ModelConfigError):
            load_model_config(self.root)
        settings.unlink()
        with self.assertRaisesRegex(ModelConfigError, 'Missing configuration file'):
            load_model_config(self.root)

    def test_environment_channel_is_rejected(self):
        path = self.root / 'channels.toml'
        path.write_text(path.read_text(encoding='utf-8').replace(
            'api_key = "fixture-secret-one"', 'api_key_env = "NOVA_FIXTURE_KEY"'), encoding='utf-8')
        with self.assertRaises(ModelConfigError):
            load_model_config(self.root)

    async def test_owned_adapters_send_file_credential_in_all_three_protocols(self):
        from openai import AsyncOpenAI
        real_client = httpx.AsyncClient
        spec = resolve_model(load_model_config(self.root))
        for protocol in ('oai_chat', 'oai_responses', 'anthropic_messages'):
            with self.subTest(protocol=protocol):
                requests = []
                def handler(request):
                    requests.append(request)
                    if protocol == 'oai_chat':
                        body = {'id': 'c', 'object': 'chat.completion', 'created': 1, 'model': 'fixture',
                                'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'done'},
                                             'finish_reason': 'stop'}]}
                    elif protocol == 'oai_responses':
                        body = {'id': 'r', 'object': 'response', 'status': 'completed',
                                'output': [{'id': 'm', 'type': 'message', 'role': 'assistant', 'status': 'completed',
                                            'content': [{'type': 'output_text', 'text': 'done', 'annotations': []}]}]}
                    else:
                        body = {'id': 'm', 'type': 'message', 'role': 'assistant',
                                'content': [{'type': 'text', 'text': 'done'}], 'stop_reason': 'end_turn', 'usage': {}}
                    return httpx.Response(200, json=body)
                discarded_clients = []
                def sdk_factory(**kwargs):
                    injected = kwargs.pop('http_client', None)
                    if injected is not None:
                        self.assertFalse(injected.follow_redirects)
                        discarded_clients.append(injected)
                    return AsyncOpenAI(**kwargs, http_client=real_client(transport=httpx.MockTransport(handler)))
                def native_factory(**kwargs):
                    return real_client(**kwargs, transport=httpx.MockTransport(handler))
                current = replace(spec, protocol=protocol, max_tokens=64, parameters={'stream': False})
                with patch('openai.AsyncOpenAI', side_effect=sdk_factory), \
                        (patch('httpx.AsyncClient', side_effect=native_factory)
                         if protocol == 'anthropic_messages' else nullcontext()):
                    model = make_adapter(current)
                try:
                    reply = await model.generate(ModelRequest('fixture', ({'role': 'user', 'content': 'hi'},), ()))
                    self.assertEqual(reply.text, 'done')
                    header = 'x-api-key' if protocol == 'anthropic_messages' else 'authorization'
                    expected = 'fixture-secret-one' if protocol == 'anthropic_messages' else 'Bearer fixture-secret-one'
                    self.assertEqual(requests[0].headers[header], expected)
                    self.assertNotIn('fixture-secret-one', json.dumps(model.snapshot()))
                    self.assertNotIn('fixture-secret-one', requests[0].content.decode())
                finally:
                    await model.aclose()
                    for client in discarded_clients:
                        await client.aclose()
