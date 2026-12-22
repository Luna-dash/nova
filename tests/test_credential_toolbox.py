"""Credential boundary regressions; all passwords and tokens here are synthetic."""
import json
from pathlib import Path
import socket
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from nova.credential_vault import CredentialVault, VaultError, service_url
from nova.credential_plugin import CredentialPlugin, _perform, _public_addresses

PASSWORD = 'synthetic-master-password'
SECRET = 'synthetic-private-token-12345'


def card(**changes):
    return {'name': 'example', 'title': 'Example', 'endpoint': 'https://example.com/action',
            'method': 'POST', 'enabled': True,
            'fields': [{'name': 'api_key', 'value': SECRET,
                        'header': 'Authorization', 'prefix': 'Bearer '}], **changes}


class VaultFixture:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'credentials.vault'
        self.vault = CredentialVault(self.path)
        self.addCleanup(self.vault.lock)
        self.vault.unlock(PASSWORD, create=True)


class VaultTests(VaultFixture, unittest.TestCase):
    def test_simple_website_credentials_roundtrip_without_request_authority(self):
        result = self.vault.save({'title': '我的网站', 'website': 'https://example.com/login',
                                 'kind': 'login', 'fields': [
                                     {'name': 'username', 'label': '账号', 'value': 'synthetic-user'},
                                     {'name': 'password', 'label': '密码', 'value': SECRET}]})
        saved = result['cards'][0]
        name = saved['name']
        self.assertTrue(name.startswith('service_'))
        self.assertEqual(saved['website'], 'https://example.com/login')
        self.assertEqual(saved['kind'], 'login')
        self.assertFalse(saved['enabled'])
        self.assertEqual(saved['endpoint'], '')
        self.assertEqual(saved['fields'][0]['label'], '账号')
        with self.assertRaises(VaultError):
            self.vault._request_material(name)
        self.assertNotIn(SECRET, json.dumps(saved))
        self.vault.save({**saved, 'title': '改名不改引用'})
        self.vault.lock()
        self.vault.unlock(PASSWORD)
        again = self.vault.status()['cards'][0]
        self.assertEqual(again['fields'][1]['reference'], f'credential://{name}/password')
        self.assertEqual(again['website'], saved['website'])
        self.assertEqual(self.vault._load()[name]['fields'][1]['value'], SECRET)

    def test_old_card_metadata_is_optional_and_blank_edit_keeps_material(self):
        # Reproduce a pre-metadata encrypted record, not just an old save payload.
        self.vault._write({'example': card()})
        old = self.vault.status()['cards'][0]
        self.assertEqual(old['website'], old['endpoint'])
        self.assertEqual(old['kind'], 'custom')
        self.vault.save({**old, 'title': 'Updated', 'website': 'https://example.org'})
        self.assertEqual(self.vault._request_material('example'),
                         ('https://example.com/action', 'POST', {'Authorization': 'Bearer ' + SECRET}))

    def test_website_validation_does_not_change_endpoint_security(self):
        for website in ['javascript:alert(1)', 'https://user:pass@example.com',
                        'https://example.com?token=secret', 'https://example.com/#secret',
                        'https://example.com/white space', 'https://example.com:bad']:
            with self.subTest(website=website), self.assertRaises(VaultError):
                self.vault.save(card(website=website))
        with self.assertRaises(VaultError):
            self.vault.save(card(endpoint='', website='https://example.com'))

    def test_encrypted_roundtrip_and_blank_edit(self):
        result = self.vault.save(card())
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertNotIn(SECRET.encode(), self.path.read_bytes())
        self.assertNotIn(b'example.com', self.path.read_bytes())
        public = result['cards'][0]
        self.assertEqual(public['fields'][0]['reference'], 'credential://example/api_key')
        self.assertNotIn('value', public['fields'][0])
        self.vault.save({**public, 'title': 'Renamed'})
        self.vault.lock()
        self.assertEqual(self.vault.status()['cards'], [])
        other = CredentialVault(self.path)
        self.addCleanup(other.lock)
        self.assertTrue(other.status()['locked'])
        other.unlock(PASSWORD)
        self.assertEqual(other._request_material('example')[2]['Authorization'], 'Bearer ' + SECRET)
        other.delete('example')
        self.assertEqual(other.status()['cards'], [])

    def test_wrong_password_tampering_and_external_changes_fail_closed(self):
        self.vault.save(card())
        other = CredentialVault(self.path)
        self.addCleanup(other.lock)
        with self.assertRaises(VaultError):
            other.unlock('wrong-password-long-enough')
        self.assertTrue(other.status()['locked'])
        other.unlock(PASSWORD)
        self.vault.save(card(title='Changed'))
        with self.assertRaises(VaultError):
            other.save(card(title='Stale'))
        self.assertTrue(other.status()['locked'])
        self.assertEqual(self.vault.status()['cards'][0]['title'], 'Changed')
        blob = bytearray(self.path.read_bytes())
        blob[-1] ^= 1
        self.path.write_bytes(blob)
        with self.assertRaises(VaultError):
            other.unlock(PASSWORD)

    def test_expiry_and_create_failure_clear_key(self):
        self.vault._deadline = 0
        self.vault._expire()
        self.assertTrue(self.vault.status()['locked'])
        with self.assertRaises(VaultError):
            self.vault._request_material('example')
        other = CredentialVault(Path(self.tmp.name) / 'failed.vault')
        self.addCleanup(other.lock)
        with patch.object(other, '_write', side_effect=OSError('synthetic failure')):
            with self.assertRaises(OSError):
                other.unlock(PASSWORD, create=True)
        self.assertTrue(other.status()['locked'])

    def test_headers_and_endpoint_validation(self):
        for endpoint in ('http://example.com', 'https://user:pass@example.com',
                         'https://example.com/?secret=x', 'https://example.com/#x',
                         'https://example.com:444', 'https://example.com/\r\nx'):
            with self.subTest(endpoint=endpoint), self.assertRaises(VaultError):
                service_url(endpoint)
        for header, value in [('Host', SECRET), ('Content-Length', SECRET),
                              ('Authorization', 'value\r\ninjected: true')]:
            with self.subTest(header=header), self.assertRaises(VaultError):
                self.vault.save(card(fields=[{'name': 'api_key', 'value': value,
                                             'header': header, 'prefix': ''}]))
        self.vault.save(card(enabled=False))
        with self.assertRaises(VaultError):
            self.vault._request_material('example')

    def test_transport_only_returns_status_and_never_follows_redirect(self):
        self.vault.save(card())
        for status in (200, 302, 500):
            connection = Mock()
            response = connection.getresponse.return_value
            response.status = status
            response.read.side_effect = AssertionError('must not read response body')
            with patch('nova.credential_plugin._PinnedHTTPS', return_value=connection) as factory:
                result = _perform(self.vault, 'example', {'message': 'hello'})
            self.assertEqual(result.content['status'], status)
            self.assertNotIn(SECRET, json.dumps(result.content))
            self.assertEqual(result.success, status == 200)
            self.assertEqual(result.effect, 'confirmed')
            factory.assert_called_once()
            connection.request.assert_called_once()
            self.assertEqual(connection.request.call_args.kwargs['headers']['Authorization'], 'Bearer ' + SECRET)
            response.read.assert_not_called()
            connection.close.assert_called_once()

    def test_transport_errors_and_close_errors_never_escape(self):
        self.vault.save(card())
        connection = Mock()
        connection.request.side_effect = RuntimeError(SECRET)
        connection.close.side_effect = RuntimeError(SECRET)
        with patch('nova.credential_plugin._PinnedHTTPS', return_value=connection):
            result = _perform(self.vault, 'example', {})
        self.assertFalse(result.success)
        self.assertNotIn(SECRET, json.dumps(result.content))
        self.vault.lock()
        with patch('nova.credential_plugin._PinnedHTTPS') as factory:
            result = _perform(self.vault, 'example', {})
        self.assertFalse(result.success)
        factory.assert_not_called()

    def test_approval_preview_uses_public_metadata_and_changes_with_target(self):
        from nova.core.approval import snapshot
        self.vault.save(card())
        tool = CredentialPlugin(self.vault).tools()[1]
        args, ctx = {'service': 'example'}, SimpleNamespace(access_paths=(),
            access_paths_provider=None, directory_binding_provider=None)
        with patch.object(self.vault, '_request_material', side_effect=AssertionError('secret lookup')):
            frozen = snapshot(tool, args, ctx)
        self.assertNotIn(SECRET, frozen)
        preview = json.loads(frozen)['preview']
        self.assertEqual(preview['endpoint'], card()['endpoint'])
        self.assertEqual(preview['method'], 'POST')
        for changes in [{'endpoint': 'https://other.example/action'}, {'method': 'DELETE'}]:
            self.vault.save(card(**changes))
            self.assertNotEqual(snapshot(tool, args, ctx), frozen)
        self.vault.save(card(enabled=False))
        with self.assertRaises(ValueError):
            snapshot(tool, args, ctx)
        self.vault.lock()
        with self.assertRaises(ValueError):
            snapshot(tool, args, ctx)

    def test_transport_effect_tracks_dispatch_stage(self):
        self.vault.save(card())
        for stage, effect in [('connect', 'none'), ('request', 'unknown'), ('getresponse', 'unknown')]:
            with self.subTest(stage=stage):
                connection = Mock()
                getattr(connection, stage).side_effect = TimeoutError(SECRET)
                with patch('nova.credential_plugin._PinnedHTTPS', return_value=connection):
                    result = _perform(self.vault, 'example', {})
                self.assertFalse(result.success)
                self.assertEqual(result.effect, effect)
                self.assertNotIn(SECRET, json.dumps(result.content))
                connection.close.assert_called_once()
                if stage == 'connect':
                    connection.request.assert_not_called()
        self.vault.lock()
        with patch('nova.credential_plugin._PinnedHTTPS') as factory:
            result = _perform(self.vault, 'example', {})
        self.assertEqual(result.effect, 'none')
        factory.assert_not_called()

    def test_dns_rejects_private_and_mixed_answers(self):
        def answer(ip):
            return (socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 443))
        for ips in ([], ['127.0.0.1'], ['169.254.169.254'], ['8.8.8.8', '10.0.0.1']):
            with self.subTest(ips=ips), patch('socket.getaddrinfo', return_value=list(map(answer, ips))):
                with self.assertRaises(VaultError):
                    _public_addresses('example.com')
        with patch('socket.getaddrinfo', return_value=[answer('8.8.8.8')]):
            self.assertEqual(_public_addresses('example.com')[0][4][0], '8.8.8.8')


class DesktopCredentialTests(VaultFixture, unittest.IsolatedAsyncioTestCase):
    async def test_request_effect_controls_batch_continuation(self):
        from nova.core.controller import Controller
        from nova.core.types import ModelReply, ToolCall
        from nova.store.sqlite import Store
        from nova.tools.registry import Registry, Tool
        for mode in ('auto', 'ask'):
            for stage, effect in [('response', 'confirmed'), ('getresponse', 'unknown'), ('connect', 'none')]:
                with self.subTest(mode=mode, stage=stage), tempfile.TemporaryDirectory() as tmp:
                    self.vault.save(card())
                    plugin, tail, approvals = CredentialPlugin(self.vault), [], []
                    connection = Mock()
                    connection.getresponse.return_value = SimpleNamespace(status=200)
                    if stage != 'response':
                        getattr(connection, stage).side_effect = TimeoutError(SECRET)
                    class Model:
                        def __init__(self):
                            self.calls = 0
                        async def generate(self, request):
                            self.calls += 1
                            if self.calls == 1:
                                return ModelReply(calls=(ToolCall('request', 'credential_request',
                                    {'service': 'example'}), ToolCall('tail', 'tail')))
                            return ModelReply('done')
                    async def after(args, ctx):
                        tail.append(True)
                        return {}
                    tools = Registry([*plugin.tools(), Tool('tail', after)])
                    store = Store(Path(tmp) / 'state.db')
                    try:
                        session = store.create_session(tmp)
                        def approve(pending):
                            if pending is not None:
                                approvals.append(pending['snapshot'])
                                c.decide_approval(pending['id'], True)
                        c = Controller(store, session, Model(), tools, approval_mode=mode,
                                       on_approval=approve)
                        with patch('nova.credential_plugin._PinnedHTTPS', return_value=connection):
                            c.send('work')
                            await c.drain()
                        await plugin.finish_run()
                        calls = store.calls(c.last_run)
                        self.assertEqual(calls[0]['effect'], effect)
                        status = 'needs_review' if effect == 'unknown' else 'completed'
                        self.assertEqual(store.run(c.last_run)['status'], status)
                        self.assertEqual(bool(tail), effect != 'unknown')
                        self.assertEqual(c.paused, effect == 'unknown')
                        self.assertEqual(len(approvals), int(mode == 'ask'))
                        if approvals:
                            preview = approvals[0]['preview']
                            self.assertEqual(preview['endpoint'], card()['endpoint'])
                            self.assertEqual(preview['method'], 'POST')
                        self.assertNotIn(SECRET, json.dumps([calls, approvals]))
                    finally:
                        store.close()

    async def test_bridge_roundtrip_has_no_secret_receipts_and_close_locks(self):
        from nova.desktop import DesktopBridge
        from nova.store.sqlite import Store
        store = Store(Path(self.tmp.name) / 'state.db')
        self.addCleanup(store.close)
        bridge = DesktopBridge(store, SimpleNamespace(home=Path(self.tmp.name)))
        await bridge.handle({'op': 'credentials_unlock', 'password': PASSWORD})
        saved = await bridge.handle({'op': 'credentials_save', 'card': card()})
        self.assertNotIn(SECRET, json.dumps(saved))
        self.assertEqual(store.db.execute('SELECT COUNT(*) FROM desktop_receipts').fetchone()[0], 0)
        plugin = CredentialPlugin(bridge.credential_vault)
        self.assertEqual((await plugin.catalog({}, None))['cards'][0]['name'], 'example')
        await bridge.close()
        self.assertTrue(bridge.credential_vault.status()['locked'])
        result = await plugin.request({'service': 'example'}, None)
        self.assertFalse(result.success)
        await plugin.finish_run()

    async def test_remembered_unlock_idle_config_and_rich_catalog_search(self):
        from nova.desktop import DesktopBridge
        from nova.store.sqlite import Store

        class MemoryKeyStore:
            def __init__(self):
                self.item = None

            def supported(self):
                return True

            def has_entry(self):
                return self.item is not None

            def read(self):
                return self.item

            def save(self, salt, key):
                self.item = (salt, key)

            def delete(self):
                self.item = None

        ks = MemoryKeyStore()
        path = Path(self.tmp.name) / 'opt_a.vault'
        v1 = CredentialVault(path, key_store=ks)
        self.addCleanup(v1.lock)
        status = v1.unlock(PASSWORD, create=True, remember=True, idle_seconds=0)
        self.assertTrue(status['remembered'])
        self.assertEqual(status['idle_seconds'], 0)
        v1.save({
            'name': 'edgeone',
            'title': '腾讯云 EdgeOne',
            'website': 'https://console.cloud.tencent.com',
            'kind': 'key_pair',
            'tags': ['teo', 'cdn', 'example'],
            'notes': 'Zone 管理与 L7 规则',
            'fields': [
                {'name': 'secret_id', 'label': 'SecretId', 'value': 'id-pub-123',
                 'env_var': 'TENCENTCLOUD_SECRET_ID', 'sensitive': False},
                {'name': 'secret_key', 'label': 'SecretKey', 'value': SECRET,
                 'env_var': 'TENCENTCLOUD_SECRET_KEY', 'sensitive': True},
            ],
        })
        # Fresh instance loads persisted idle_seconds=0 and auto-unlocks via remembered key store.
        v2 = CredentialVault(path, key_store=ks)
        self.addCleanup(v2.lock)
        self.assertEqual(v2.idle_seconds, 0)
        self.assertTrue(v2.auto_unlock())
        self.assertFalse(v2.status()['locked'])
        # Catalog searches across tags, notes, field names, and env_var (multi-token).
        plugin = CredentialPlugin(v2)
        for query in ('teo secret_key', 'TENCENTCLOUD_SECRET_ID', 'example L7'):
            found = await plugin.catalog({'query': query}, None)
            self.assertEqual([c['name'] for c in found['cards']], ['edgeone'], query)
            self.assertNotIn(SECRET, json.dumps(found))
        # Manual lock keeps vault locked against passive auto_unlock, but allows explicit use_remembered.
        v2.lock()
        self.assertFalse(v2.auto_unlock())
        locked_cat = await plugin.catalog({}, None)
        self.assertTrue(locked_cat['locked'])
        self.assertIn('hint', locked_cat)
        resumed = v2.unlock(use_remembered=True)
        self.assertFalse(resumed['locked'])
        # Bridge configure & forget lock clear OS key store cleanly.
        store = Store(Path(self.tmp.name) / 'opt_a.db')
        self.addCleanup(store.close)
        args = SimpleNamespace(home=Path(self.tmp.name), credential_vault=v2)
        bridge = DesktopBridge(store, args)
        cfg = await bridge.handle({'op': 'credentials_configure', 'idle_seconds': 3600})
        self.assertEqual(cfg['idle_seconds'], 3600)
        locked = await bridge.handle({'op': 'credentials_lock', 'forget': True})
        self.assertTrue(locked['locked'])
        self.assertFalse(locked['remembered'])
        self.assertIsNone(ks.read())
        await bridge.close()

    async def test_field_version_history_rollback_backup_and_audit(self):
        from nova.desktop import DesktopBridge
        from nova.store.sqlite import Store
        import base64

        store = Store(Path(self.tmp.name) / 'audit_state.db')
        self.addCleanup(store.close)
        vault_path = Path(self.tmp.name) / 'credentials.vault'
        # Reuse the fixture vault initialized in VaultFixture.setUp
        bridge = DesktopBridge(store, SimpleNamespace(home=Path(self.tmp.name), credential_vault=self.vault))
        self.addCleanup(bridge.credential_vault.lock)

        secret_v1 = 'synthetic-v1-alpha'
        secret_v2 = 'synthetic-v2-beta'
        secret_v3 = 'synthetic-v3-gamma'

        def card_with_secret(val):
            return card(fields=[{'name': 'api_key', 'value': val, 'header': 'Authorization', 'prefix': 'Bearer '}])

        c1 = card_with_secret(secret_v1)
        st1 = await bridge.handle({'op': 'credentials_save', 'card': c1})
        f1 = st1['cards'][0]['fields'][0]
        self.assertEqual(f1['version'], 1)
        self.assertEqual(f1['history'], [])

        # Saving without changing value preserves version and history.
        st_same = await bridge.handle({'op': 'credentials_save', 'card': {**c1, 'fields': [{**c1['fields'][0], 'value': ''}]}})
        self.assertEqual(st_same['cards'][0]['fields'][0]['version'], 1)
        self.assertEqual(st_same['cards'][0]['fields'][0]['history'], [])

        # Rotate twice: v1 -> v2 -> v3
        await bridge.handle({'op': 'credentials_save', 'card': card_with_secret(secret_v2)})
        st3 = await bridge.handle({'op': 'credentials_save', 'card': card_with_secret(secret_v3)})
        f3 = st3['cards'][0]['fields'][0]
        self.assertEqual(f3['version'], 3)
        self.assertEqual([h['version'] for h in f3['history']], [2, 1])
        for sec in (secret_v1, secret_v2, secret_v3):
            self.assertNotIn(sec, json.dumps(st3))

        # Capture v3 approval preview, then roll back to v1 via desktop RPC.
        preview_v3 = self.vault._execution_bindings({'API_TOKEN': 'credential://example/api_key'})
        st_rb = await bridge.handle({'op': 'credentials_rollback', 'name': 'example', 'field': 'api_key', 'version': 1})
        f_rb = st_rb['cards'][0]['fields'][0]
        self.assertEqual(f_rb['version'], 4)
        self.assertEqual([h['version'] for h in f_rb['history']], [3, 2])
        # Stale v3 approval must be rejected after rollback.
        with self.assertRaises(VaultError) as stale:
            self.vault._execution_bindings(
                {'API_TOKEN': 'credential://example/api_key'},
                resolve=True, expected=preview_v3,
                audit_context={'session_id': 'sess-1', 'run_id': 'run-1', 'call_id': 'call-1'},
            )
        self.assertEqual(stale.exception.code, 'approval_stale')
        # Fresh preview resolves to v1 secret and records code_run_bind audit entry.
        preview_v4 = self.vault._execution_bindings({'API_TOKEN': 'credential://example/api_key'})
        _, resolved = self.vault._execution_bindings(
            {'API_TOKEN': 'credential://example/api_key'},
            resolve=True, expected=preview_v4,
            audit_context={'session_id': 'sess-1', 'run_id': 'run-1', 'call_id': 'call-2'},
        )
        self.assertEqual(resolved['API_TOKEN'], secret_v1)

        # Export encrypted backup and verify it decrypts with the same master password.
        backup = await bridge.handle({'op': 'credentials_backup', 'save_local': True})
        self.assertEqual(backup['format'], 'NOVA-VAULT-1')
        backup_path = Path(backup['path'])
        self.assertTrue(backup_path.is_file())
        raw_bytes = base64.b64decode(backup['content_base64'])
        self.assertEqual(raw_bytes, backup_path.read_bytes())
        for sec in (secret_v1, secret_v2, secret_v3, PASSWORD):
            self.assertNotIn(sec.encode(), raw_bytes)
        restored = CredentialVault(backup_path)
        self.addCleanup(restored.lock)
        restored.unlock(PASSWORD)
        _, restored_vals = restored._execution_bindings(
            {'API_TOKEN': 'credential://example/api_key'},
            resolve=True,
            expected=restored._execution_bindings({'API_TOKEN': 'credential://example/api_key'}),
        )
        self.assertEqual(restored_vals['API_TOKEN'], secret_v1)

        # Verify audit log via RPC and on-disk JSONL: records actions and never leaks secrets.
        audit_res = await bridge.handle({'op': 'credentials_audit', 'limit': 50})
        actions = [entry['action'] for entry in audit_res['entries']]
        for expected_action in ('vault_backup', 'code_run_bind', 'field_rollback', 'card_save'):
            self.assertIn(expected_action, actions)
        denied_bind = [e for e in audit_res['entries'] if e['action'] == 'code_run_bind' and e['outcome'] == 'denied']
        self.assertTrue(any(e['detail'] == 'approval_stale' and e['session_id'] == 'sess-1' for e in denied_bind))
        audit_file_text = vault_path.with_suffix('.audit.jsonl').read_text(encoding='utf-8')
        for sec in (secret_v1, secret_v2, secret_v3, PASSWORD):
            self.assertNotIn(sec, audit_file_text)
            self.assertNotIn(sec, json.dumps(audit_res))
        await bridge.close()

    async def test_bridge_channel_migration_rpc(self):
        from nova.desktop import DesktopBridge
        from nova.store.sqlite import Store
        from model_fixture import write_config
        import tomllib

        config_dir = write_config(Path(self.tmp.name) / 'config')
        state_dir = Path(self.tmp.name) / 'state'
        state_dir.mkdir(parents=True, exist_ok=True)
        store = Store(state_dir / 'state.db')
        self.addCleanup(store.close)
        args = SimpleNamespace(home=state_dir, config_dir=config_dir)
        bridge = DesktopBridge(store, args)
        await bridge.handle({'op': 'credentials_unlock', 'password': PASSWORD, 'create': True})
        res = await bridge.handle({'op': 'credentials_migrate_channel', 'channel': 'gateway'})
        self.assertEqual(res['reference'], 'credential://channel_gateway/api_key')
        self.assertEqual(res['config']['channels']['gateway']['credential_source'], 'vault')
        self.assertNotIn('synthetic-test-key', json.dumps(res))
        self.assertEqual(
            tomllib.loads((config_dir / 'channels.toml').read_text(encoding='utf-8'))['channels']['gateway']['api_key'],
            'credential://channel_gateway/api_key',
        )
        await bridge.close()
