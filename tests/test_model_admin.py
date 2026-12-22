import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import tomllib
from model_fixture import write_config
from unittest.mock import patch

from nova.app import main
from nova.model.drivers import DiscoveredModel, DiscoveryError


CONFIG = '''
[selection]
main = "fast"
[channels.gateway]
driver = "oai_models"
base_url = "https://gateway.example/v1"
[models.fast]
protocol = "oai_chat"
channel = "gateway"
model_id = "chat-main"
context_window = 128000
max_tokens = 4096
[tags]
fast = ["fast"]
'''


class NoEnvironment:
    def __init__(self):
        self.real = dict(os.environ)

    def _check(self, key):
        if key == 'NOVA_TEST_ADMIN_KEY':
            raise AssertionError('read-only administration read credentials')

    def get(self, key, default=None):
        self._check(key)
        return self.real.get(key, default)

    def __getitem__(self, key):
        self._check(key)
        return self.real[key]

    def __contains__(self, key):
        self._check(key)
        return key in self.real


class ModelAdminTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.home = self.root / 'home'
        self.config = write_config(self.root / 'config', tomllib.loads(CONFIG), key='unit-test-secret')

    def tearDown(self):
        self.temp.cleanup()

    def invoke(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            rc = main(['--home', str(self.home), *args])
        output = stdout.getvalue()
        return rc, json.loads(output) if output else None, stderr.getvalue()

    def admin_args(self, *args):
        return ['--config-dir', str(self.config), *args]

    def test_read_only_commands_have_no_credentials_network_or_session(self):
        commands = [
            ('models', 'validate'), ('models', 'list'),
            ('models', 'show', 'fast'), ('tags', 'list'), ('channels', 'list'),
        ]
        with patch('nova.model.admin.os.environ', NoEnvironment()), \
                patch('socket.create_connection', side_effect=AssertionError('network')):
            results = [self.invoke(*self.admin_args(*command)) for command in commands]
        self.assertTrue(all(rc == 0 for rc, _, _ in results), results)
        self.assertTrue(results[0][1]['valid'])
        self.assertEqual(results[1][1]['manual'][0]['profile'], 'fast')
        self.assertEqual(results[2][1]['base_url'],
                         {'configured': True, 'source': 'channels.gateway'})
        self.assertNotIn('gateway.example', json.dumps(results))
        self.assertEqual(results[3][1]['tags'], [{'tag': 'fast', 'models': ['fast']}])
        self.assertEqual(results[3][1]['unassigned_models'], [])
        self.assertEqual(results[4][1][0]['catalog']['state'], 'missing')
        self.assertFalse((self.home / 'state.db').exists())
        self.assertFalse(self.home.exists())

    def test_refresh_then_list_and_failures_preserve_old_catalog(self):
        os.environ.pop('NOVA_TEST_ADMIN_KEY', None)
        entry = DiscoveredModel('chat-main', 'Chat Main')
        with patch.dict(os.environ, {'NOVA_TEST_ADMIN_KEY': 'unit-test-secret'}), \
                patch('nova.model.admin.discover', return_value=[entry]) as fake:
            rc, result, error = self.invoke(*self.admin_args('channels', 'refresh', 'gateway'))
        self.assertEqual((rc, error), (0, ''))
        self.assertEqual(result['count'], 1)
        self.assertEqual(fake.call_args.args[1], 'unit-test-secret')
        raw = (self.config.parent / 'cache' / 'models' / 'model_catalog.json').read_bytes()
        self.assertNotIn(b'unit-test-secret', raw)
        rc, listed, _ = self.invoke(*self.admin_args('models', 'list'))
        self.assertEqual(rc, 0)
        self.assertTrue(listed['discovered'][0]['configured'])
        self.assertEqual(listed['unconfigured_discovered'], 0)
        self.assertEqual(listed['manual'], [])

        with patch('nova.model.admin.read_credential', side_effect=ValueError('missing channel credential')):
            rc, _, error = self.invoke(*self.admin_args('channels', 'refresh', 'gateway'))
        self.assertEqual(rc, 1)
        self.assertIn('credential', error)
        self.assertEqual((self.config.parent / 'cache' / 'models' / 'model_catalog.json').read_bytes(), raw)
        self.assertFalse((self.home / 'state.db').exists())

        failure = DiscoveryError('request https://gateway.example/private failed for unit-test-secret')
        with patch.dict(os.environ, {'NOVA_TEST_ADMIN_KEY': 'unit-test-secret'}), \
                patch('nova.model.admin.discover', side_effect=failure):
            rc, _, error = self.invoke(*self.admin_args('channels', 'refresh', 'gateway'))
        self.assertEqual(rc, 1)
        self.assertNotIn('unit-test-secret', error)
        self.assertNotIn('gateway.example', error)
        self.assertEqual((self.config.parent / 'cache' / 'models' / 'model_catalog.json').read_bytes(), raw)
        diagnostic = (self.config.parent / 'cache' / 'models' / 'model_catalog_error.json').read_text(encoding='utf-8')
        self.assertNotIn('unit-test-secret', diagnostic)
        self.assertNotIn('gateway.example', diagnostic)


if __name__ == '__main__':
    unittest.main()
