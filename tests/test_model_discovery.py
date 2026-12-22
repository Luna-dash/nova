import json
from pathlib import Path
import tempfile
import unittest
from urllib.error import HTTPError

from nova.model.catalog import ModelCatalog, channel_fingerprint
from nova.model.drivers import DiscoveredModel, DiscoveryError, discover, get_driver
from nova.model.profiles import ChannelConfig, ModelConfigError


class FakeResponse:
    def __init__(self, value, headers=None):
        self.body = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.headers = headers or {}
        self.status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        return self.body[:limit]


class DriverTests(unittest.TestCase):
    def setUp(self):
        self.channel = ChannelConfig(base_url='https://models.example/v1',
                                     driver='oai_models',
                                     connect_timeout=3.5)

    def test_registry_is_finite_and_does_not_import_names(self):
        self.assertEqual(get_driver('oai_models').driver_id, 'oai_models')
        with self.assertRaises(ModelConfigError):
            get_driver('nova.model.fake')

    def test_discovery_uses_selected_endpoint_auth_timeout_and_pagination(self):
        responses = [
            {'data': [{'id': 'one', 'owned_by': 'vendor'}],
             'has_more': True, 'next': '/v1/models?cursor=two'},
            {'data': [{'id': 'two', 'protocol': 'oai_responses'}]},
        ]
        calls = []

        def opener(request, timeout):
            calls.append((request, timeout))
            return FakeResponse(responses.pop(0))

        entries = discover(self.channel, 'secret-value', opener=opener)
        self.assertEqual([entry.model_id for entry in entries], ['one', 'two'])
        self.assertIs(entries[0].vision, False)
        self.assertIsNone(entries[0].protocol)
        self.assertEqual(entries[1].protocol, 'oai_responses')
        self.assertEqual(calls[0][0].full_url, 'https://models.example/v1/models')
        self.assertEqual(calls[0][0].get_header('Authorization'), 'Bearer secret-value')
        self.assertEqual(calls[0][1], 3.5)
        self.assertEqual(calls[1][0].full_url, 'https://models.example/v1/models?cursor=two')

    def test_cursor_pagination_and_incomplete_page_fail_closed(self):
        pages = [
            {'data': [{'id': 'one'}], 'has_more': True, 'next_cursor': 'next value'},
            {'data': [{'id': 'two'}]},
        ]
        calls = []

        def cursor_opener(request, timeout):
            calls.append(request.full_url)
            return FakeResponse(pages.pop(0))

        entries = discover(self.channel, 'key', opener=cursor_opener)
        self.assertEqual([entry.model_id for entry in entries], ['one', 'two'])
        self.assertIn('after=next+value', calls[1])
        # A continuation without a cursor/URL is incomplete, not a successful empty tail.
        with self.assertRaisesRegex(DiscoveryError, 'incomplete'):
            discover(self.channel, 'key', opener=lambda request, timeout: FakeResponse({
                'data': [{'id': 'one'}], 'has_more': True
            }))
        with self.assertRaisesRegex(DiscoveryError, 'data'):
            discover(self.channel, 'key', opener=lambda request, timeout: FakeResponse({'object': 'list'}))

    def test_cross_origin_and_oversized_responses_are_rejected_safely(self):
        with self.assertRaises(DiscoveryError) as caught:
            discover(self.channel, 'top-secret', opener=lambda request, timeout: FakeResponse({
                'data': [], 'next': 'https://other.example/models?key=top-secret'
            }))
        self.assertEqual(caught.exception.kind, 'format')
        self.assertNotIn('top-secret', str(caught.exception))
        response = FakeResponse({}, headers={'Content-Length': str(2 * 1024 * 1024 + 1)})
        with self.assertRaises(DiscoveryError) as caught:
            discover(self.channel, 'key', opener=lambda request, timeout: response)
        self.assertEqual(caught.exception.kind, 'format')

    def test_http_error_does_not_copy_response_body_or_url(self):
        def opener(request, timeout):
            raise HTTPError(request.full_url, 401, 'secret-body', {}, None)

        with self.assertRaises(DiscoveryError) as caught:
            discover(self.channel, 'top-secret', opener=opener)
        self.assertEqual(caught.exception.kind, 'auth')
        self.assertNotIn('top-secret', str(caught.exception))
        self.assertNotIn('models.example', str(caught.exception))


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.channel = ChannelConfig(base_url='https://models.example/v1',
                                     driver='oai_models',
                                     connect_timeout=5)

    def test_atomic_success_retains_history_and_failure_preserves_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = ModelCatalog(directory)
            catalog.publish('main', self.channel, [DiscoveredModel('one', 'One')])
            first_seen = catalog.entries('main')[0]['first_seen']
            before = catalog.path if hasattr(catalog, 'path') else Path(directory) / 'model_catalog.json'
            old_bytes = before.read_bytes()
            error = catalog.record_failure('main', RuntimeError('key=top-secret https://models.example/v1'),
                                           secret='top-secret')
            self.assertNotIn('top-secret', json.dumps(error))
            self.assertNotIn('models.example', json.dumps(error))
            self.assertEqual(before.read_bytes(), old_bytes)

            catalog.publish('main', self.channel, [DiscoveredModel('two', 'Two')])
            entries = {entry['model_id']: entry for entry in catalog.entries('main')}
            self.assertEqual(entries['one']['last_status'], 'not_seen')
            self.assertEqual(entries['one']['first_seen'], first_seen)
            self.assertEqual(entries['two']['last_status'], 'seen')
            self.assertFalse(catalog.error_path.exists())
            raw = catalog.path.read_text(encoding='utf-8')
            self.assertNotIn('api_key', raw)
            self.assertNotIn('base_url', raw)
            self.assertEqual(catalog.status('main', 'changed')['state'], 'stale')
            self.assertEqual(catalog.status('main', channel_fingerprint(self.channel))['state'], 'complete')

    def test_publish_whitelists_provider_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = ModelCatalog(directory)
            catalog.publish('main', self.channel, [{
                'model_id': 'one', 'name': 'One', 'api_key': 'do-not-store',
                'base_url': 'https://models.example/private', 'unexpected': 'raw',
            }])
            raw = catalog.path.read_text(encoding='utf-8')
            self.assertNotIn('do-not-store', raw)
            self.assertNotIn('private', raw)
            self.assertNotIn('unexpected', raw)


if __name__ == '__main__':
    unittest.main()
