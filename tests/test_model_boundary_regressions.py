"""Channel/model boundary regressions; only loopback HTTP and synthetic keys."""
import copy
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from unittest.mock import patch

from nova.model.admin import list_models, validate_config
from nova.model.catalog import ModelCatalog
from nova.model.drivers import DiscoveredModel, DiscoveryError, discover
from nova.model.profiles import ModelConfigError, parse_model_config
from nova.model.resolve import resolve_model
from nova.model.oai_chat import ModelError, OAIChatConfig, OAIChatModel
from nova.model.oai_responses import OAIResponsesConfig, OAIResponsesModel
from nova.runtime import make_model


BASE = {
    'channels': {'c': {'base_url': 'http://127.0.0.1:1/v1',
                       'connect_timeout': 0.25}},
    'models': {'p': {'channel': 'c', 'model_id': 'demo', 'protocol': 'oai_chat', 'context_window': 8192,
                      'parameters': {'output_field': 'max_completion_tokens',
                                     'reasoning_effort': 'low'}}},
    'selection': {'main': 'p'}, 'tags': {'fast': ['p']},
}


class ChannelModelBoundaryTests(unittest.TestCase):
    def test_discovery_never_follows_redirects_with_bearer(self):
        received = []

        class Destination(BaseHTTPRequestHandler):
            def do_GET(self):
                received.append(self.headers.get('Authorization'))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"data": [{"id": "demo"}]}')

            def log_message(self, *args):
                pass

        destination = ThreadingHTTPServer(('127.0.0.1', 0), Destination)

        class Redirect(BaseHTTPRequestHandler):
            def do_GET(self):
                # The same-origin destination must not be requested either.
                if self.path == '/models':
                    received.append(self.headers.get('Authorization'))
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"data": []}')
                    return
                self.send_response(self.server.redirect_code)
                self.send_header('Location', self.server.location)
                self.end_headers()

            def log_message(self, *args):
                pass

        origin = ThreadingHTTPServer(('127.0.0.1', 0), Redirect)
        threads = [Thread(target=s.serve_forever, daemon=True) for s in (destination, origin)]
        for thread in threads:
            thread.start()
        try:
            data = copy.deepcopy(BASE)
            data['channels']['c']['base_url'] = f'http://127.0.0.1:{origin.server_port}/v1'
            channel = parse_model_config(data).channels['c']
            for code in (301, 302, 303, 307, 308):
                for port in (origin.server_port, destination.server_port):
                    with self.subTest(code=code, port=port):
                        origin.redirect_code = code
                        origin.location = f'http://127.0.0.1:{port}/models'
                        with self.assertRaises(DiscoveryError):
                            discover(channel, 'synthetic-boundary-key')
                        self.assertEqual(received, [])
        finally:
            for server in (origin, destination):
                server.shutdown()
                server.server_close()
            for thread in threads:
                thread.join(timeout=2)

    def test_no_usage_runtime_override_preserves_profile_parameters(self):
        config = parse_model_config(BASE)
        with patch('nova.model.profiles.load_model_config', return_value=config):
            model = make_model(SimpleNamespace(config_dir='synthetic.toml',
                               cli_options={'no_usage'}, no_usage=True))
        self.assertFalse(model.spec.parameters['stream_usage'])
        self.assertEqual(model.spec.parameters['output_field'], 'max_completion_tokens')
        self.assertEqual(model.spec.parameters['reasoning_effort'], 'low')
        self.assertNotIn('stream_usage', config.models['p'].parameters)
        self.assertEqual(model.spec.source['stream_usage'], 'override')
        with self.assertRaises(ModelConfigError):
            resolve_model(config, overrides={'parameters': {'reasoning_effort': 'high'}})
        with self.assertRaises(ModelConfigError):
            resolve_model(config, overrides={'stream_usage': 'false'})

    def test_no_usage_with_responses_does_not_add_chat_parameter(self):
        data = copy.deepcopy(BASE)
        data['models']['p']['protocol'] = 'oai_responses'
        data['models']['p']['parameters'] = {'reasoning_effort': 'low'}
        config = parse_model_config(data)
        with patch('nova.model.profiles.load_model_config', return_value=config):
            model = make_model(SimpleNamespace(config_dir='synthetic.toml',
                               cli_options={'no_usage'}, no_usage=True))
        self.assertNotIn('stream_usage', model.spec.parameters)

    def test_both_protocols_use_connect_and_read_timeouts(self):
        for adapter, config_class in ((OAIChatModel, OAIChatConfig),
                                      (OAIResponsesModel, OAIResponsesConfig)):
            for connect in (5, 0.25):
                with self.subTest(adapter=adapter.__name__, connect=connect):
                    config = config_class(model='demo', timeout=connect, read_timeout=90)
                    with patch('nova.model.credentials.read_credential', return_value='synthetic'), \
                            patch('openai.AsyncOpenAI') as client:
                        adapter(config)
                    timeout = client.call_args.kwargs['timeout']
                    self.assertEqual(timeout.connect, connect)
                    self.assertEqual((timeout.read, timeout.write, timeout.pool), (90, 90, 90))
                    self.assertEqual(client.call_args.kwargs['max_retries'], 0)

    def test_validate_resolves_assigned_purposes(self):
        for purpose in ('main', 'compaction'):
            data = copy.deepcopy(BASE)
            if purpose == 'main':
                data['models']['p'].update(max_tokens=9000)
            else:
                data['selection']['compaction'] = 'p'
                data['compaction'] = {'output_reserve': 8192}
            with self.subTest(purpose=purpose), self.assertRaises(ModelConfigError):
                validate_config(parse_model_config(data))

    def test_validate_accepts_unassigned_and_reports_readiness_without_io(self):
        data = copy.deepcopy(BASE)
        data['models']['draft'] = {'channel': 'c', 'model_id': 'draft', 'protocol': 'oai_chat',
                                    'context_window': 100, 'max_tokens': 90}
        config = parse_model_config(data)
        with patch('socket.create_connection', side_effect=AssertionError('network')), \
                patch('os.getenv', side_effect=AssertionError('credential')):
            result = validate_config(config)
        self.assertTrue(result['valid'])
        self.assertEqual(result['unassigned_models'], ['draft'])
        self.assertTrue(result['readiness']['main']['ready'])
        self.assertEqual(result['readiness']['compaction']['profile'], 'p')
        data['selection'] = {}
        result = validate_config(parse_model_config(data))
        self.assertTrue(result['valid'])
        self.assertFalse(result['readiness']['main']['ready'])
        self.assertFalse(result['readiness']['compaction']['ready'])

    def test_refresh_preserves_all_profiles_tags_and_assignment(self):
        data = copy.deepcopy(BASE)
        data['models']['other'] = copy.deepcopy(data['models']['p'])
        data['models']['other']['protocol'] = 'oai_responses'
        data['models']['other']['parameters'] = {}
        config = parse_model_config(data)
        with tempfile.TemporaryDirectory() as root:
            catalog = ModelCatalog(Path(root))
            before = list_models(config, catalog)
            catalog.publish('c', config.channels['c'], (DiscoveredModel('demo', 'Demo'),))
            after = list_models(config, catalog)
        self.assertEqual(before['profiles'], after['profiles'])
        profiles = {p['profile']: p for p in after['profiles']}
        self.assertEqual(set(profiles), {'p', 'other'})
        self.assertEqual(profiles['p']['tags'], ['fast'])
        self.assertTrue(profiles['p']['assigned'])
        self.assertFalse(profiles['other']['assigned'])
        self.assertEqual(profiles['other']['protocol'], 'oai_responses')
        self.assertEqual(after['manual'], [])  # legacy unmatched-only view
        self.assertEqual(after['discovered'][0]['profiles'], ['p', 'other'])


class ResponsesTerminalBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_missing_and_contradictory_status_cannot_publish_calls(self):
        model = OAIResponsesModel(OAIResponsesConfig(model='demo'), client=object())
        call = {'type': 'function_call', 'id': 'item1', 'call_id': 'call1',
                'name': 'effect', 'arguments': '{}', 'status': 'completed'}
        cases = [('completed', status) for status in ('in_progress', 'queued', 'unknown', None)]
        cases += [('incomplete', 'completed'), ('failed', 'completed'),
                  ('cancelled', 'completed'), ('completed', 'incomplete')]
        for event_status, response_status in cases:
            async def stream():
                yield {'type': 'response.' + event_status,
                       'response': {'status': response_status, 'output': [call]}}
            with self.subTest(event=event_status, status=response_status), self.assertRaises(ModelError):
                await model._collect(stream())

    async def test_multiple_terminal_events_are_rejected(self):
        async def stream():
            for status in ('completed', 'completed'):
                yield {'type': 'response.' + status, 'response': {'status': status, 'output': []}}
        model = OAIResponsesModel(OAIResponsesConfig(model='demo'), client=object())
        with self.assertRaises(ModelError):
            await model._collect(stream())
