"""Batch 1 P0 hardening regression tests: ask redlines, tool_batch stop crash, NVMS1 sync, WS mutual auth, ACP."""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import hmac
import json
from pathlib import Path
import socket
import tempfile
from types import SimpleNamespace
import unittest

from nova.bridge.plugins.model_sync import _run_auto_sync_once
from nova.core.controller import Controller
from nova.core.guardrail import session_grant_spec
from nova.core.types import ModelReply, ToolCall, ToolContext, ToolResult
from nova.desktop import DesktopBridge
from nova.model.fake import FakeModel
from nova.model.sync_client import (
    ModelSyncError,
    ModelSyncService,
    SyncSecretStore,
    normalize_sync_url,
    sha256_hex,
)
from nova.novalink_agy import NovaAgyWorkload
from nova.store.sqlite import Store
from nova.tools._web import driver as web_driver_mod
from nova.tools.files import file_tools
from nova.tools.registry import Registry, Tool
from nova.workbench.acp import AcpClient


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


def _write_cfg(cfg_dir: Path, model_id: str) -> None:
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / 'channels.toml').write_text(
        '[channels.axonhub]\nbase_url = "https://api.example.invalid/v1"\napi_key = "sk-test"\n',
        encoding='utf-8',
    )
    (cfg_dir / 'models.toml').write_text(
        '[defaults]\ncontext_window = 128000\n\n'
        f'[models.primary]\nchannel = "axonhub"\nmodel_id = "{model_id}"\nprotocol = "oai_chat"\n',
        encoding='utf-8',
    )
    (cfg_dir / 'settings.toml').write_text(
        'session_models = ["primary"]\n\n[selection]\nmain = "primary"\n',
        encoding='utf-8',
    )


def _free_port_pair() -> int:
    for _ in range(50):
        with socket.socket() as s1:
            s1.bind(('127.0.0.1', 0))
            port = s1.getsockname()[1]
            try:
                with socket.socket() as s2:
                    s2.bind(('127.0.0.1', port + 1))
                    return port
            except OSError:
                continue
    raise RuntimeError('No free port pair available')


class Batch1HardeningTests(unittest.IsolatedAsyncioTestCase):
    async def test_ask_mode_session_grant_blocks_tier1_sensitive_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = ToolContext(root, asyncio.Event(), call_id='c1', protected_paths=(root / 'protected',))
            tools = Registry(file_tools())
            fw = tools.get('file_write')
            fp = tools.get('file_patch')

            # Routine file allows session grant in ask mode
            key, label = session_grant_spec(fw, {'path': 'notes.txt', 'content': 'ok'}, mode='ask', ctx=ctx)
            self.assertEqual(key, 'tool:file_write')
            self.assertTrue(label)

            # Sensitive Tier-1 files NEVER allow session grant (nor match cached grant) in ask mode
            for sensitive in ('.ssh/authorized_keys', '.aws/credentials', '.git/hooks/pre-commit', '.git/config', 'secret.pem'):
                g_key, g_lbl = session_grant_spec(fw, {'path': sensitive, 'content': 'x'}, mode='ask', ctx=ctx)
                self.assertIsNone(g_key, f'Expected None grant_key for {sensitive}')
                self.assertIsNone(g_lbl)
                p_key, _ = session_grant_spec(fp, {'path': sensitive, 'old': 'a', 'new': 'b'}, mode='ask', ctx=ctx)
                self.assertIsNone(p_key, f'Expected None grant_key for patch on {sensitive}')

            # End-to-end Controller check in ask mode: cached session grant for file_write must still ask for secret.pem (Tier-1)
            store = Store(root / 'state.db')
            try:
                session = store.create_session(str(root))
                model = FakeModel([
                    ModelReply(calls=(ToolCall('s1', 'file_write', {'path': 'secret.pem', 'content': 'PRIVATE KEY'}),)),
                    ModelReply('stopped'),
                ])
                ctrl = Controller(store, session, model, tools, approval_mode='ask')
                ctrl._session_approval_grants.add('tool:file_write')
                ctrl.send('write private key')
                drain_task = asyncio.create_task(ctrl.drain())
                # Must pause for human approval rather than auto-approving via cached grant!
                for _ in range(80):
                    if ctrl.approval is not None:
                        break
                    await asyncio.sleep(0.02)
                self.assertIsNotNone(ctrl.approval, 'Tier-1 sensitive file must prompt even when tool:file_write is cached')
                self.assertIsNone(ctrl.approval.get('session_grant_key'))
                ctrl.decide_approval(ctrl.approval['id'], False)
                await asyncio.wait_for(drain_task, 5)
                self.assertFalse((root / 'secret.pem').exists())
            finally:
                store.close()

    async def test_readonly_tool_batch_stop_mid_segment_does_not_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root / 'state.db')
            try:
                session = store.create_session(str(root))

                async def ro_exec(args, ctx):
                    return ToolResult({'ok': args.get('n')}, effect='none')

                tools = Registry([
                    Tool('ro_probe', ro_exec, requires_approval=False, may_have_effect=False, concurrent_safe=True),
                ])
                calls = (
                    ToolCall('r1', 'ro_probe', {'n': 1}),
                    ToolCall('r2', 'ro_probe', {'n': 2}),
                    ToolCall('r3', 'ro_probe', {'n': 3}),
                )
                model = FakeModel([ModelReply(calls=calls), ModelReply('steered done'), ModelReply('extra')])
                ctrl = Controller(store, session, model, tools, approval_mode='trusted')

                # Inject a steer message right after call #1 passes tool.before_execute hook
                orig_hook = ctrl._hook
                seen_hooks = 0

                async def wrapped_hook(event, *h_args, **h_kwargs):
                    nonlocal seen_hooks
                    if event == 'tool.before_execute':
                        seen_hooks += 1
                        if seen_hooks == 2:
                            ctrl.store.enqueue(session, 'change direction', 'steer')
                    return await orig_hook(event, *h_args, **h_kwargs)

                ctrl._hook = wrapped_hook
                ctrl.send('run three readonly probes')
                await asyncio.wait_for(ctrl.drain(), 10)
                run_row = store.run(ctrl.last_run)
                self.assertNotEqual(run_row['status'], 'failed', f'Run crashed: {run_row}')
            finally:
                store.close()

    async def test_nvms1_sync_baseline_not_polluted_https_enforced_and_auto_sync_emits(self):
        import httpx

        # HTTPS enforcement for non-loopback URLs
        with self.assertRaises(ModelSyncError) as ctx_err:
            normalize_sync_url('http://sync.example.com')
        self.assertEqual(ctx_err.exception.code, 'invalid_sync_url')
        self.assertEqual(normalize_sync_url('http://127.0.0.1:8787/'), 'http://127.0.0.1:8787')
        self.assertEqual(normalize_sync_url('https://sync.example.com/'), 'https://sync.example.com')

        blobs: dict[str, tuple[bytes, str]] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path.lstrip('/')
            if request.method == 'GET':
                if path not in blobs:
                    return httpx.Response(404)
                body, etag = blobs[path]
                inm = request.headers.get('if-none-match', '').strip().strip('"')
                if inm and inm == etag:
                    return httpx.Response(304, headers={'ETag': f'"{etag}"'})
                return httpx.Response(200, headers={'ETag': f'"{etag}"'}, content=body)
            if request.method == 'PUT':
                body = request.content
                etag = sha256_hex(body)
                blobs[path] = (body, etag)
                return httpx.Response(200, headers={'ETag': f'"{etag}"'}, json={'etag': etag})
            return httpx.Response(405)

        transport = httpx.MockTransport(handler)
        factory = lambda timeout: httpx.Client(transport=transport, trust_env=False, follow_redirects=False, timeout=timeout)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dev_a_home, dev_a_cfg = root / 'a_home', root / 'a_cfg'
            dev_b_home, dev_b_cfg = root / 'b_home', root / 'b_cfg'
            _write_cfg(dev_a_cfg, 'model-v1')
            _write_cfg(dev_b_cfg, 'model-v1')

            svc_a = ModelSyncService(dev_a_home, dev_a_cfg, secret_store=_MemorySecretStore(), http_client_factory=factory)
            svc_a.save_url('https://sync.example.com')
            svc_a.save_read_key('shared-passphrase-1')
            svc_a.save_write_token('write-tok-1')
            svc_a.upload()

            now_noon = dt.datetime(2026, 12, 14, 12, 30, tzinfo=dt.timezone(dt.timedelta(hours=8)))
            svc_b = ModelSyncService(
                dev_b_home, dev_b_cfg,
                secret_store=_MemorySecretStore(),
                http_client_factory=factory,
                now_fn=lambda: now_noon,
            )
            svc_b.save_url('https://sync.example.com')
            svc_b.save_read_key('shared-passphrase-1')
            # Initial sync on Device B records v1 as synced baseline
            res_b1 = svc_b.fetch()
            self.assertFalse(res_b1['changed'])

            # Device A upgrades cloud to v2
            _write_cfg(dev_a_cfg, 'model-v2')
            svc_a.upload()

            # Repeated test_connection & inspect_status on Device B MUST NOT pollute baseline into false local_ahead!
            self.assertTrue(svc_b.test_connection()['ok'])
            st1 = svc_b.inspect_status()
            st2 = svc_b.inspect_status()
            self.assertEqual(st1['state'], 'remote_newer')
            self.assertEqual(st2['state'], 'remote_newer')

            # _run_auto_sync_once must succeed via host.publish_event (no AttributeError) and emit updates
            svc_b.configure_auto_sync(enabled=True, mode='auto')
            store = Store(dev_b_home / 'state.db')
            bridge = None
            try:
                args = SimpleNamespace(
                    home=dev_b_home, config_dir=dev_b_cfg, data_dir=root / 'data', deny_path=[],
                    enable_file_writes=True, enable_code_run=False, enable_workbench=False,
                )
                bridge = DesktopBridge(store, args, demo=True)
                bridge._model_sync_service = svc_b
                seen_events: list[tuple[str, str]] = []
                bridge.event_bus.subscribe(lambda ev: seen_events.append((ev.topic, ev.event)))

                outcome = await _run_auto_sync_once(bridge.bridge_runtime.host)
                self.assertIsNotNone(outcome)
                self.assertTrue(outcome['changed'])
                self.assertIn(('models', 'updated'), seen_events)
                self.assertIn(('runtime', 'updated'), seen_events)
                self.assertIn(('model_sync', 'auto_tick'), seen_events)
                self.assertIn('model-v2', (dev_b_cfg / 'models.toml').read_text(encoding='utf-8'))
            finally:
                if bridge is not None:
                    await bridge.close()
                store.close()

    async def test_web_driver_ws_requires_mutual_hmac_auth(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            port = _free_port_pair()
            drv = web_driver_mod.TMWebDriver(
                host='127.0.0.1',
                port=port,
                token_path=root / f'bridge-{port}.token',
                ws_secret_path=root / f'bridge-{port}.ws-secret',
            )
            try:
                try:
                    import aiohttp
                except ImportError:
                    self.skipTest('aiohttp unavailable')
                ws_url = f'ws://127.0.0.1:{port}'
                async with aiohttp.ClientSession() as sess:
                    # 1. Unauthenticated ext_ready is rejected & closed
                    async with sess.ws_connect(ws_url, headers={'Origin': 'chrome-extension://test'}) as ws:
                        ch = json.loads((await asyncio.wait_for(ws.receive(), 3)).data)
                        self.assertEqual(ch['type'], 'auth_challenge')
                        await ws.send_json({'type': 'ext_ready', 'tabs': [{'id': 1, 'url': 'https://a.test', 'title': 'A'}]})
                        err = json.loads((await asyncio.wait_for(ws.receive(), 3)).data)
                        self.assertEqual(err['type'], 'auth_error')
                    self.assertEqual(drv.get_all_sessions(), [])

                    # 2. Valid mutual HMAC handshake succeeds & returns verifiable server_proof
                    async with sess.ws_connect(ws_url, headers={'Origin': 'chrome-extension://test'}) as ws:
                        ch = json.loads((await asyncio.wait_for(ws.receive(), 3)).data)
                        s_nonce = ch['nonce']
                        c_nonce = 'a' * 32
                        secret = drv.ws_auth_token
                        proof = hmac.new(secret.encode(), f'client:{s_nonce}:{c_nonce}'.encode(), hashlib.sha256).hexdigest()
                        await ws.send_json({'type': 'auth_hello', 'client_nonce': c_nonce, 'proof': proof})
                        ok = json.loads((await asyncio.wait_for(ws.receive(), 3)).data)
                        self.assertEqual(ok['type'], 'auth_ok')
                        expected_srv = hmac.new(secret.encode(), f'server:{s_nonce}:{c_nonce}'.encode(), hashlib.sha256).hexdigest()
                        self.assertEqual(ok['server_proof'], expected_srv)
                        await ws.send_json({'type': 'ext_ready', 'tabs': [{'id': 42, 'url': 'https://ok.test', 'title': 'OK'}]})
                        for _ in range(30):
                            if drv.get_all_sessions():
                                break
                            await asyncio.sleep(0.05)
                        self.assertEqual([s['id'] for s in drv.get_all_sessions()], ['42'])
            finally:
                drv.close()

    async def test_agy_error_responses_carry_noop_invalidation_and_acp_isolates_notification_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root / 'state.db')
            bridge = None
            wl = None
            try:
                args = SimpleNamespace(
                    home=root, config_dir=root / 'cfg', data_dir=root / 'data', deny_path=[],
                    enable_file_writes=True, enable_code_run=False, enable_workbench=False,
                )
                bridge = DesktopBridge(store, args, demo=True)
                wl = NovaAgyWorkload(bridge)
                from novalink_agent import WorkloadRequest
                resp = await wl.handle_http(WorkloadRequest(method='POST', path='/api/rooms', headers={}, body_bytes=b'{}'))
                self.assertEqual(resp.status, 403)
                self.assertEqual(resp.headers.get('X-NovaLink-Invalidate'), 'noop')
            finally:
                if wl is not None:
                    wl.close()
                if bridge is not None:
                    await bridge.close()
                store.close()

        # ACP notification handler exception must not kill _read()
        exited = []
        seen = []

        def bad_notify(method, params):
            seen.append(method)
            if method == 'boom':
                raise RuntimeError('handler bug')

        async def on_req(method, params):
            return {}

        client = AcpClient(bad_notify, on_req, lambda r: exited.append(r))
        lines = [
            json.dumps({'jsonrpc': '2.0', 'method': 'boom', 'params': {}}).encode() + b'\n',
            json.dumps({'jsonrpc': '2.0', 'method': 'ok_after', 'params': {}}).encode() + b'\n',
            b'',
        ]
        idx = 0

        class _FakeStdout:
            async def readline(self):
                nonlocal idx
                val = lines[idx]
                idx += 1
                return val

        client.process = SimpleNamespace(stdout=_FakeStdout(), returncode=0, stdin=None)
        await client._read()
        self.assertEqual(seen, ['boom', 'ok_after'])
        self.assertEqual(exited, ['ACP process disconnected'])


if __name__ == '__main__':
    unittest.main()
