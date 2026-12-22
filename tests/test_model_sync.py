"""Comprehensive tests for NOVA encrypted model settings sync (NVMS1) and Bridge v2 model_sync plugin."""
from __future__ import annotations

import datetime as dt
import hashlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import httpx

from nova.bridge import NovaError, Principal
from nova.bridge.errors import BRIDGE_ACCESS_DENIED
from nova.desktop import DesktopBridge
from nova.model.sync_client import (
    MAGIC,
    ModelSyncService,
    SyncSecretStore,
    build_container,
    derive_storage_key,
    encode_bundle,
    export_onboarding_code,
    parse_container,
    parse_onboarding_code,
    sha256_hex,
)
from nova.store.sqlite import Store


class _MemorySecretStore(SyncSecretStore):
    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    def supported(self) -> bool:
        return True

    def backend_source(self) -> str:
        return 'wincred'

    def read(self, slot: str) -> str | None:
        return self._data.get(slot)

    def write(self, slot: str, value: str) -> None:
        self._data[slot] = value

    def delete(self, slot: str) -> None:
        self._data.pop(slot, None)


class _FakeBlobOrigin:
    """In-memory mock of the EdgeOne + SV dumb encrypted blob origin (GET/PUT + ETag + If-Match/412 + Bearer)."""

    def __init__(self, expected_write_token: str = 'secret-write-tok') -> None:
        self.expected_write_token = expected_write_token
        self.blobs: dict[str, tuple[bytes, str]] = {}
        self.requests: list[tuple[str, str, dict[str, str]]] = []

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path.lstrip('/')
            hdrs = {k.lower(): v for k, v in request.headers.items()}
            self.requests.append((request.method, path, hdrs))
            base_headers = {'X-Request-ID': 'req-12345678', 'X-MyKey-Origin': 'sv-mock'}

            if request.method == 'GET':
                if path not in self.blobs:
                    return httpx.Response(404, headers=base_headers, content=b'')
                body, etag = self.blobs[path]
                inm = hdrs.get('if-none-match', '').strip().strip('"')
                if inm and inm == etag:
                    return httpx.Response(304, headers={**base_headers, 'ETag': f'"{etag}"'})
                return httpx.Response(200, headers={**base_headers, 'ETag': f'"{etag}"'}, content=body)

            if request.method == 'PUT':
                auth = hdrs.get('authorization', '')
                if auth != f'Bearer {self.expected_write_token}':
                    return httpx.Response(403, headers=base_headers, json={'code': 'forbidden'})
                existing = self.blobs.get(path)
                if_match = hdrs.get('if-match', '').strip().strip('"')
                if_none_match = hdrs.get('if-none-match', '').strip()
                if if_none_match == '*' and existing is not None:
                    return httpx.Response(412, headers=base_headers, json={'code': 'conflict'})
                if if_match and (existing is None or existing[1] != if_match):
                    return httpx.Response(412, headers=base_headers, json={'code': 'conflict'})
                body = request.content
                etag = sha256_hex(body)
                self.blobs[path] = (body, etag)
                return httpx.Response(200, headers={**base_headers, 'ETag': f'"{etag}"'}, json={'etag': etag})

            return httpx.Response(405, headers=base_headers)

        return httpx.MockTransport(handler)

    def client_factory(self):
        t = self.transport()
        return lambda timeout: httpx.Client(transport=t, trust_env=False, follow_redirects=False, timeout=timeout)


def _write_device_config(
    cfg_dir: Path,
    *,
    channel_key: str = 'sk-master-plain',
    models: list[tuple[str, str]] | None = None,
    main: str = 'gpt-a',
) -> None:
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / 'channels.toml').write_text(
        f'[channels.axonhub]\nbase_url = "https://api.example.invalid/v1"\napi_key = "{channel_key}"\n',
        encoding='utf-8',
    )
    items = models or [('gpt-a', 'gpt-a-id'), ('gpt-b', 'gpt-b-id')]
    blocks = ['[defaults]\ncontext_window = 128000\n']
    for pid, mid in items:
        blocks.append(f'[models.{pid}]\nchannel = "axonhub"\nmodel_id = "{mid}"\nprotocol = "oai_responses"\nvision = true\n')
    (cfg_dir / 'models.toml').write_text('\n'.join(blocks), encoding='utf-8')
    pool = ', '.join(f'"{pid}"' for pid, _ in items)
    (cfg_dir / 'settings.toml').write_text(
        f'session_models = [{pool}]\n\n[selection]\nmain = "{main}"\n',
        encoding='utf-8',
    )


class ModelSyncTests(unittest.IsolatedAsyncioTestCase):
    def test_crypto_container_roundtrip_and_ga_hub_domain_separation(self):
        key = 'shared-user-passphrase'
        nova_slot = derive_storage_key(key)
        self.assertEqual(len(nova_slot), 32)

        # Verify NOVA storage key does NOT collide with GA-Hub's GA-mykey-sync/v1 slot
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        ga_slot = HKDF(
            algorithm=hashes.SHA256(),
            length=16,
            salt=b'GA-mykey-sync/v1',
            info=b'manifest-path',
        ).derive(key.encode('utf-8')).hex()
        self.assertNotEqual(nova_slot, ga_slot)

        payload = encode_bundle({
            'channels.toml': '[channels.a]\nbase_url = "https://x"\napi_key = "sk-1"\n',
            'models.toml': '[models.m]\nchannel = "a"\nmodel_id = "m"\nprotocol = "oai_chat"\ncontext_window = 64000\n',
            'settings.toml': '[selection]\nmain = "m"\n',
        })
        blob, meta = build_container(key, 1, payload, device='master-pc')
        self.assertTrue(blob.startswith(MAGIC))
        parsed_meta, parsed_data = parse_container(key, blob)
        self.assertEqual(parsed_meta['version'], 1)
        self.assertEqual(parsed_meta['source_sha256'], meta['source_sha256'])
        self.assertEqual(parsed_data, payload)

        with self.assertRaises(ValueError):
            parse_container('wrong-passphrase', blob)

        # Onboarding code carries URL + read key only
        code = export_onboarding_code('sync.example.com', key)
        self.assertTrue(code.startswith('nvms1:'))
        url, decoded_key = parse_onboarding_code(code)
        self.assertEqual(url, 'https://sync.example.com')
        self.assertEqual(decoded_key, key)

    async def test_bridge_plugin_e2e_upload_compare_fetch_conflict_and_access_gate(self):
        origin = _FakeBlobOrigin(expected_write_token='tok-admin-999')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            master_home, master_cfg = root / 'master', root / 'master' / 'config'
            slave_home, slave_cfg = root / 'slave', root / 'slave' / 'config'
            _write_device_config(
                master_cfg,
                channel_key='credential://axonhub/api_key',
                models=[('gpt-2', 'gpt-2-id'), ('gpt-1', 'gpt-1-id')],
                main='gpt-2',
            )
            _write_device_config(
                slave_cfg,
                channel_key='sk-old-slave-key',
                models=[('gpt-1', 'gpt-1-id')],
                main='gpt-1',
            )

            with Store(master_home / 'state.db') as s_master, Store(slave_home / 'state.db') as s_slave:
                b_master = DesktopBridge(s_master, SimpleNamespace(home=master_home, config_dir=master_cfg), demo=True)
                b_slave = DesktopBridge(s_slave, SimpleNamespace(home=slave_home, config_dir=slave_cfg), demo=True)
                b_master._model_sync_service = ModelSyncService(
                    master_home, master_cfg,
                    secret_store=_MemorySecretStore(),
                    http_client_factory=origin.client_factory(),
                    sleep_fn=lambda _: None,
                )
                b_slave._model_sync_service = ModelSyncService(
                    slave_home, slave_cfg,
                    secret_store=_MemorySecretStore(),
                    http_client_factory=origin.client_factory(),
                    sleep_fn=lambda _: None,
                )
                try:
                    # Remote surface MUST be blocked from model_sync ops
                    with self.assertRaises(NovaError) as cm:
                        await b_master.bridge_runtime.call(
                            'model_sync.get_config',
                            {},
                            principal=Principal(surface='remote', owner='u1', client='novalink'),
                        )
                    self.assertEqual(cm.exception.code, BRIDGE_ACCESS_DENIED)

                    # 1. Master configures URL + read key + write token
                    await b_master.bridge_runtime.call('model_sync.save_config', {'sync_url': 'sync.example.test'})
                    await b_master.bridge_runtime.call('model_sync.save_key', {'sync_key': 'read-pass-abc12345'})
                    cfg_m = await b_master.bridge_runtime.call('model_sync.save_write_token', {'write_token': 'tok-admin-999'})
                    self.assertTrue(cfg_m['can_upload'])
                    self.assertEqual(cfg_m['key_preview'], 'read***2345')
                    # Verify no secrets leaked into model-sync.json
                    state_json = (master_home / 'state' / 'model-sync.json').read_text(encoding='utf-8')
                    self.assertNotIn('read-pass-abc12345', state_json)
                    self.assertNotIn('tok-admin-999', state_json)

                    # 2. Master tests connection (empty slot 404 still passes) and uploads v1
                    test_res = await b_master.bridge_runtime.call('model_sync.test_connection', {})
                    self.assertTrue(test_res['ok'])
                    self.assertFalse(test_res['remote_exists'])
                    self.assertTrue(test_res['can_upload'])

                    up = await b_master.bridge_runtime.call('model_sync.upload', {})
                    self.assertTrue(up['uploaded'])
                    self.assertEqual(up['version'], 1)
                    self.assertTrue(any('credential://axonhub/api_key' in w for w in up['vault_ref_warnings']))

                    # 3. Export read-only onboarding code (never includes write_token) and import on slave
                    exported = await b_master.bridge_runtime.call('model_sync.export_onboarding', {})
                    self.assertNotIn('tok-admin-999', exported['code'])
                    cfg_s = await b_slave.bridge_runtime.call('model_sync.import_onboarding', {'code': exported['code']})
                    self.assertTrue(cfg_s['configured'])
                    self.assertFalse(cfg_s['can_upload'])

                    # Slave cannot upload in read-only mode
                    with self.assertRaises(NovaError) as cm_ro:
                        await b_slave.bridge_runtime.call('model_sync.upload', {})
                    self.assertEqual(cm_ro.exception.code, 'model_sync/sync_write_key_not_configured')

                    # 4. Slave inspects status -> sees structured diff & vault ref warning, NEVER raw API key
                    st = await b_slave.bridge_runtime.call('model_sync.inspect_status', {})
                    self.assertEqual(st['state'], 'diverged')
                    self.assertEqual([m['id'] for m in st['fetch_diff']['models_added']], ['gpt-2'])
                    self.assertIn('api_key', st['fetch_diff']['channels_modified'][0]['changed_fields'])
                    self.assertNotIn('sk-old-slave-key', str(st))

                    # 5. Slave fetches -> backs up old config, replaces 3 TOMLs, emits events, updates ModelsState
                    slave_events = []
                    b_slave.event_bus.subscribe(lambda ev: slave_events.append((ev.topic, ev.event)))
                    fetched = await b_slave.bridge_runtime.call('model_sync.fetch', {})
                    self.assertTrue(fetched['changed'])
                    self.assertEqual(fetched['version'], 1)
                    self.assertTrue(fetched['backup_path'] and Path(fetched['backup_path']).is_dir())
                    self.assertEqual([p['id'] for p in fetched['models_state']['profiles']], ['gpt-2', 'gpt-1'])
                    self.assertEqual(fetched['models_state']['default_profile'], 'gpt-2')
                    self.assertTrue(any(t == 'models' for t, _ in slave_events))
                    self.assertTrue(any(t == 'runtime' for t, _ in slave_events))

                    # Second fetch hits 304 Not Modified
                    fetched2 = await b_slave.bridge_runtime.call('model_sync.fetch', {})
                    self.assertFalse(fetched2['changed'])
                    self.assertIn('304', fetched2['message'])

                    # 6. Optimistic locking conflict check (stale expected_etag rejected)
                    with self.assertRaises(NovaError) as cm_conflict:
                        await b_master.bridge_runtime.call('model_sync.upload', {'expected_etag': 'stale-etag-000'})
                    self.assertEqual(cm_conflict.exception.code, 'model_sync/sync_conflict')
                finally:
                    await b_master.close()
                    await b_slave.close()

    def test_daily_auto_sync_notify_and_auto_modes(self):
        origin = _FakeBlobOrigin(expected_write_token='tok-auto')
        clock = [dt.datetime(2026, 12, 13, 11, 30, tzinfo=dt.timezone.utc)]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            m_home, m_cfg = root / 'm', root / 'm' / 'config'
            s_home, s_cfg = root / 's', root / 's' / 'config'
            _write_device_config(m_cfg, models=[('gpt-new', 'gpt-new-id')], main='gpt-new')
            _write_device_config(s_cfg, models=[('gpt-old', 'gpt-old-id')], main='gpt-old')

            master = ModelSyncService(
                m_home, m_cfg, secret_store=_MemorySecretStore(),
                http_client_factory=origin.client_factory(), sleep_fn=lambda _: None,
            )
            master.save_url('https://sync.example.test')
            master.save_read_key('auto-key-123456')
            master.save_write_token('tok-auto')
            master.upload()

            slave = ModelSyncService(
                s_home, s_cfg, secret_store=_MemorySecretStore(),
                http_client_factory=origin.client_factory(),
                now_fn=lambda: clock[0],
                sleep_fn=lambda _: None,
            )
            slave.import_onboarding(master.export_onboarding())
            slave.configure_auto_sync(enabled=True, mode='notify')

            # Before 12:00 -> skipped
            self.assertIsNone(slave.run_daily_auto_sync_if_due())

            # At 12:05 -> runs notify once
            clock[0] = dt.datetime(2026, 12, 13, 12, 5, tzinfo=dt.timezone.utc)
            res = slave.run_daily_auto_sync_if_due()
            self.assertIsNotNone(res)
            self.assertEqual(res['outcome'], 'update_available')
            self.assertFalse(res['changed'])
            # Same day second tick -> skipped
            self.assertIsNone(slave.run_daily_auto_sync_if_due())

            # Next day in 'auto' mode -> silently downloads & applies
            slave.configure_auto_sync(enabled=True, mode='auto')
            clock[0] = dt.datetime(2026, 12, 14, 12, 1, tzinfo=dt.timezone.utc)
            res2 = slave.run_daily_auto_sync_if_due()
            self.assertIsNotNone(res2)
            self.assertEqual(res2['outcome'], 'updated')
            self.assertTrue(res2['changed'])
            self.assertIn('[models.gpt-new]', (s_cfg / 'models.toml').read_text(encoding='utf-8'))

    def test_corrupt_remote_toml_rejected_without_touching_local(self):
        origin = _FakeBlobOrigin()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / 'config'
            _write_device_config(cfg, models=[('gpt-safe', 'gpt-safe-id')], main='gpt-safe')
            before = (cfg / 'models.toml').read_text(encoding='utf-8')
            svc = ModelSyncService(
                root, cfg, secret_store=_MemorySecretStore(),
                http_client_factory=origin.client_factory(), sleep_fn=lambda _: None,
            )
            svc.save_url('https://sync.example.test')
            svc.save_read_key('corrupt-check-key')
            bad_bundle = encode_bundle({
                'channels.toml': '[channels.a]\nbase_url = "https://x"\napi_key = "sk-1"\n',
                'models.toml': '[models.broken\nnot valid toml = ???',
                'settings.toml': '[selection]\nmain = "broken"\n',
            })
            blob, _ = build_container('corrupt-check-key', 2, bad_bundle)
            slot = derive_storage_key('corrupt-check-key')
            origin.blobs[slot] = (blob, hashlib.sha256(blob).hexdigest())

            with self.assertRaises(Exception) as cm:
                svc.fetch()
            self.assertIn('TOML', str(cm.exception))
            self.assertEqual((cfg / 'models.toml').read_text(encoding='utf-8'), before)


if __name__ == '__main__':
    unittest.main()
