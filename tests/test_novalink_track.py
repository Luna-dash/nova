"""Integration & isolation tests for NOVA's clean dual-track NovaLink v3 plugin."""
import asyncio
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from nova.desktop import DesktopBridge
from nova.novalink_plugin import NovaLinkPlugin, validate_novalink_origin
from nova.store.sqlite import Store
from novalink_agent import FileTokenBackend


class NovaLinkTrackTests(unittest.IsolatedAsyncioTestCase):
    def test_origin_validation_guards_scheme_and_format(self):
        self.assertEqual(validate_novalink_origin('https://novalink.example.com/'), 'https://novalink.example.com')
        self.assertEqual(validate_novalink_origin('https://nova.example.com/'), 'https://nova.example.com')
        self.assertEqual(validate_novalink_origin('http://127.0.0.1:18771/'), 'http://127.0.0.1:18771')
        self.assertEqual(validate_novalink_origin('http://localhost:8080'), 'http://localhost:8080')
        for bad in (
            '',
            'http://example.com',
            'https://novalink.example.com/subpath',
            'https://user:pass@novalink.example.com',
            'ftp://127.0.0.1:21',
            'https://host.example.com:99999',
            'https://host.example.com:bad',
            'https://host.example.com?query',
            'https://host.example.com#fragment',
            'https://bad host.example.com',
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    validate_novalink_origin(bad)

    async def test_origin_required_no_fallback_and_scoped_pairing(self):
        first = 'https://one.example.com'
        other = 'https://two.example.com'
        with tempfile.TemporaryDirectory() as tmp, patch.dict('os.environ', NOVA_NOVALINK_ORIGIN=''):
            home = Path(tmp)
            meta = home / 'novalink_identity.json'
            args = SimpleNamespace(home=home, config_dir=home, data_dir=home / 'data', deny_path=[],
                                   enable_file_writes=True, enable_code_run=False)
            with Store(home / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=False)
                backend = FileTokenBackend(home / 'test_tokens.json')
                try:
                    plugin = bridge.novalink = NovaLinkPlugin(bridge, token_backend=backend)
                    self.assertIsNone(plugin.status()['portal'])
                    self.assertFalse(plugin.status()['enabled'])
                    self.assertFalse(await plugin.auto_connect_on_startup())
                    for action in ('quick_pair', 'set_enabled', 'connect', 'set_auto_connect'):
                        with self.assertRaisesRegex(ValueError, '先配置'):
                            await plugin.command(action, enabled=True)
                    self.assertFalse(meta.exists())
                    await plugin.close()

                    with patch.dict('os.environ', NOVA_NOVALINK_ORIGIN=other):
                        for invalid in ('{', json.dumps({'origin': 'http://invalid.example.com'})):
                            meta.write_text(invalid, encoding='utf-8')
                            plugin = bridge.novalink = NovaLinkPlugin(bridge, token_backend=backend)
                            self.assertIsNone(plugin.status()['portal'])
                            self.assertTrue(plugin.status()['error'])
                            self.assertFalse(await plugin.auto_connect_on_startup())
                            await plugin.close()
                        meta.write_text('{}', encoding='utf-8')
                        plugin = bridge.novalink = NovaLinkPlugin(bridge, token_backend=backend)
                        self.assertEqual(plugin.status()['portal'], other)
                        await plugin.close()

                        # Previously saved preferences win, but old unscoped authorization does not.
                        meta.write_text(json.dumps({'origin': first, 'enabled': True, 'auto_connect': True}),
                                        encoding='utf-8')
                        plugin = bridge.novalink = NovaLinkPlugin(bridge, token_backend=backend)
                        self.assertEqual(plugin.status()['portal'], first)
                        self.assertFalse(plugin.status()['auto_connect'])
                        node = plugin._host.identity.ensure_node_id()
                        self.assertNotEqual(plugin._host.identity.state_dir, home / 'novalink_state')
                        plugin._host.identity.save_credentials(node, 'test-only' * 5)
                        self.assertTrue(plugin.status()['paired'])
                        await plugin.command('set_auto_connect', enabled=True)
                        with self.assertRaises(ValueError):
                            await plugin.command('set_origin', origin='not a URL')
                        self.assertEqual(plugin.status()['portal'], first)
                        self.assertTrue(plugin.status()['auto_connect'])
                        switched = await plugin.command('set_origin', origin=other)
                        self.assertFalse(switched['paired'])
                        self.assertFalse(switched['auto_connect'])
                        self.assertNotEqual(plugin._host.identity.ensure_node_id(), node)
                        restored = await plugin.command('set_origin', origin=first.upper() + ':443/')
                        self.assertTrue(restored['paired'])
                        self.assertEqual(plugin._host.identity.ensure_node_id(), node)
                finally:
                    await bridge.close()

    async def test_dual_track_pairing_unpair_isolation_and_startup_autoconnect(self):
        bound_ids: set[str] = set()
        code_seq = 0
        ws_hellos: list[dict] = []

        async def pair_handler(request):
            nonlocal code_seq
            action = request.match_info['action']
            payload = await request.json()
            if action == 'start':
                code_seq += 1
                return web.json_response({
                    'code': f'{code_seq:010X}',
                    'secret': f'sec-{code_seq}',
                    'expires_in': 600,
                })
            if action == 'poll':
                return web.json_response({'status': 'approved'})
            if action == 'finish':
                nid = payload.get('node_id')
                if nid in bound_ids:
                    return web.json_response({'detail': 'Node already bound'}, status=409)
                bound_ids.add(nid)
                return web.json_response({'node': nid, 'protocol': 3})
            return web.json_response({}, status=404)

        async def connect_handler(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.send_json({'kind': 'hello', 'protocol': 3, 'features': ['binary', 'generic_stream']})
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    pkt = json.loads(msg.data)
                    if pkt.get('kind') == 'hello_ack':
                        ws_hellos.append(pkt)
                    elif pkt.get('kind') == 'ping':
                        await ws.send_json({'kind': 'pong'})
                elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                    break
            return ws

        app = web.Application()
        app.router.add_post('/v1/agent/pair/{action}', pair_handler)
        app.router.add_get('/v1/agent/connect', connect_handler)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'home'
            cfg_dir = root / 'cfg'
            home.mkdir()
            cfg_dir.mkdir()
            args = SimpleNamespace(
                home=home, config_dir=cfg_dir, data_dir=root / 'data', deny_path=[],
                enable_file_writes=True, enable_code_run=False,
            )
            with Store(home / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=False)
                async with TestServer(app) as srv:
                    origin = str(srv.make_url('')).rstrip('/')
                    creds = FileTokenBackend(home / 'test_tokens.json')
                    bridge.novalink = NovaLinkPlugin(bridge, origin=origin, token_backend=creds)
                    try:
                        # Initial NovaLink status is disabled & isolated.
                        st0 = await bridge.handle({'op': 'novalink_command', 'action': 'status'})
                        self.assertFalse(st0['enabled'])
                        self.assertEqual(st0['state'], 'disabled')

                        with self.assertRaises(ValueError):
                            await bridge.handle({'op': 'novalink_command', 'action': 'pair_start'})

                        await bridge.handle({'op': 'novalink_command', 'action': 'set_enabled', 'enabled': True})
                        await bridge.handle({'op': 'novalink_command', 'action': 'set_origin', 'origin': origin})

                        p_st = await bridge.handle({'op': 'novalink_command', 'action': 'pair_start'})
                        self.assertEqual(p_st['state'], 'pairing')
                        node1 = p_st['device']

                        conn_st = await bridge.handle({'op': 'novalink_command', 'action': 'pair_connect'})
                        self.assertTrue(conn_st['paired'])
                        self.assertIn(node1, bound_ids)

                        for _ in range(40):
                            st_now = await bridge.handle({'op': 'novalink_command', 'action': 'status'})
                            if st_now['state'] == 'connected' and ws_hellos:
                                break
                            await asyncio.sleep(0.05)
                        st_now = await bridge.handle({'op': 'novalink_command', 'action': 'status'})
                        self.assertEqual(st_now['state'], 'connected')
                        self.assertEqual(ws_hellos[0]['manifest']['workloads'][0]['id'], 'nova')

                        # Unpair clears credentials, rotates node_id, and allows clean re-pairing.
                        unp = await bridge.handle({'op': 'novalink_command', 'action': 'unpair'})
                        self.assertFalse(unp['paired'])
                        self.assertNotEqual(unp['device'], node1)
                        self.assertFalse((home / 'portal_identity.json').exists())

                        await bridge.handle({'op': 'novalink_command', 'action': 'pair_start'})
                        re_conn = await bridge.handle({'op': 'novalink_command', 'action': 'pair_connect'})
                        self.assertTrue(re_conn['paired'])

                        # Persist auto_connect=True and verify start_novalink_if_enabled on fresh bridge.
                        await bridge.handle({'op': 'novalink_command', 'action': 'set_auto_connect', 'enabled': True})
                        await bridge.handle({'op': 'novalink_command', 'action': 'disconnect'})
                    finally:
                        await bridge.close()

                    # Fresh bridge startup honors novalink_identity.json auto_connect while TestServer is still up.
                    bridge2 = DesktopBridge(store, args, demo=False)
                    creds2 = FileTokenBackend(home / 'test_tokens.json')
                    bridge2.novalink = NovaLinkPlugin(bridge2, origin=origin, token_backend=creds2)
                    try:
                        started = await bridge2.start_novalink_if_enabled()
                        self.assertTrue(started)
                        for _ in range(40):
                            if bridge2.novalink.status()['state'] == 'connected':
                                break
                            await asyncio.sleep(0.05)
                        self.assertEqual(bridge2.novalink.status()['state'], 'connected', bridge2.novalink.status())
                    finally:
                        await bridge2.close()

    async def test_desktop_novalink_end_to_end_with_real_novalink_server(self):
        if importlib.util.find_spec('novalink_server') is None:
            novalink_srv_src = Path(__file__).resolve().parents[3] / 'NovaLink' / 'packages' / 'novalink-server' / 'src'
            if novalink_srv_src.is_dir() and str(novalink_srv_src) not in sys.path:
                sys.path.insert(0, str(novalink_srv_src))
        if importlib.util.find_spec('novalink_server') is None:
            self.skipTest('novalink_server package unavailable')

        from novalink_server import NovaLinkServer

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'nova_home'
            cfg_dir = root / 'cfg'
            home.mkdir()
            cfg_dir.mkdir()
            server = NovaLinkServer(root / 'novalink.db', public='http://127.0.0.1', admin_users='alice')
            invite = server.store.invite()

            nova_store = Store(home / 'state.db')
            args = SimpleNamespace(
                home=home, config_dir=cfg_dir, data_dir=root / 'data', deny_path=[],
                enable_file_writes=True, enable_code_run=False,
            )
            # Attach real novalink plugin using FileTokenBackend onto a demo-free bridge.
            bridge = DesktopBridge(nova_store, args, demo=False)
            try:
                app = server.build_app()
                async with TestServer(app) as srv, TestClient(srv) as client:
                    base_url = str(srv.make_url('')).rstrip('/')
                    server.public = base_url

                    reg = await client.post('/register', data={
                        'name': 'alice', 'password': 'very-strong-password-1', 'invite': invite,
                    }, headers={'Origin': base_url})
                    self.assertEqual(reg.status, 200)

                    bridge.novalink = NovaLinkPlugin(
                        bridge,
                        origin=base_url,
                        token_backend=FileTokenBackend(home / 'novalink_tokens.json'),
                    )
                    await bridge.handle({'op': 'novalink_command', 'action': 'set_enabled', 'enabled': True})
                    st_pair = await bridge.handle({'op': 'novalink_command', 'action': 'pair_start'})
                    code = st_pair['code']

                    appr = await client.post('/v1/pair/approve', json={
                        'code': code, 'name': 'NOVA-Desktop-Track',
                    }, headers={'Origin': base_url})
                    self.assertEqual(appr.status, 200)

                    st_conn = await bridge.handle({'op': 'novalink_command', 'action': 'pair_connect'})
                    node_id = st_conn['device']

                    online_node = None
                    for _ in range(50):
                        me = await (await client.get('/v1/me')).json()
                        online_node = next((n for n in me['nodes'] if n['id'] == node_id), None)
                        if online_node and online_node['online'] and online_node['manifest']:
                            break
                        await asyncio.sleep(0.05)
                    self.assertIsNotNone(online_node)
                    self.assertTrue(online_node['online'])
                    self.assertEqual(online_node['manifest']['workloads'][0]['id'], 'nova')

                    # Exercise NOVA routes through NovaLink gateway -> bridge.novalink workload
                    c_resp = await client.post(
                        f'/n/{node_id}/w/nova/api/sessions',
                        json={'request_id': 'dual-1'},
                        headers={'Origin': base_url},
                    )
                    c_body = await c_resp.text()
                    self.assertEqual(c_resp.status, 201, c_body)
                    sid = json.loads(c_body)['id']

                    r_resp = await client.patch(
                        f'/n/{node_id}/w/nova/api/sessions/{sid}',
                        json={'title': '双轨验证会话'},
                        headers={'Origin': base_url},
                    )
                    self.assertEqual(r_resp.status, 200)
                    self.assertEqual((await r_resp.json())['title'], '双轨验证会话')

                    # Desktop deletion updates bridge.novalink cleanly
                    await bridge.handle({'op': 'delete', 'session': sid})
                    s_list = await (await client.get(f'/n/{node_id}/w/nova/api/sessions')).json()
                    self.assertFalse(any(row['id'] == sid for row in s_list['items']))

                    # Re-test streamlined quick_pair + background poll auto-finish & browser launch
                    await bridge.handle({'op': 'novalink_command', 'action': 'unpair'})
                    await bridge.handle({'op': 'novalink_command', 'action': 'set_enabled', 'enabled': False})
                    bridge.novalink._pair_poll_interval = 0.05
                    opened_urls: list[str] = []
                    with patch('nova.novalink_plugin.webbrowser.open', side_effect=lambda url, new=2: opened_urls.append(url) or True):
                        q_st = await bridge.handle({'op': 'novalink_command', 'action': 'quick_pair'})
                        self.assertTrue(q_st['enabled'])
                        self.assertEqual(q_st['state'], 'pairing')
                        self.assertEqual(q_st['confirm_url'], f"{base_url}/devices?code={q_st['code']}")
                        self.assertEqual(opened_urls, [q_st['confirm_url']])
                        await bridge.handle({'op': 'novalink_command', 'action': 'open_pair_page'})
                        self.assertEqual(len(opened_urls), 2)

                    appr2 = await client.post('/v1/pair/approve', json={
                        'code': q_st['code'], 'name': 'NOVA-Quick-Pair',
                    }, headers={'Origin': base_url})
                    self.assertEqual(appr2.status, 200)

                    # Background watcher automatically polls, calls pair_finish, and brings node online.
                    auto_connected = None
                    for _ in range(60):
                        st_auto = await bridge.handle({'op': 'novalink_command', 'action': 'status'})
                        if st_auto['state'] == 'connected' and st_auto['paired']:
                            auto_connected = st_auto
                            break
                        await asyncio.sleep(0.05)
                    self.assertIsNotNone(auto_connected, await bridge.handle({'op': 'novalink_command', 'action': 'status'}))
                    # Explicit pair_connect remains idempotent if background watcher already completed pairing.
                    idem = await bridge.handle({'op': 'novalink_command', 'action': 'pair_connect'})
                    self.assertTrue(idem['paired'])
            finally:
                await bridge.close()
                nova_store.close()
                server.snapshots.db.close()
                server.store.db.close()

    async def test_nova_snapshot_stream_delivers_state_after_restart_with_high_cursor(self):
        from nova.novalink_plugin import NovaDesktopWorkload

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'nova_home'
            cfg_dir = root / 'cfg'
            home.mkdir()
            cfg_dir.mkdir()
            nova_store = Store(home / 'state.db')
            args = SimpleNamespace(
                home=home, config_dir=cfg_dir, data_dir=root / 'data', deny_path=[],
                enable_file_writes=True, enable_code_run=False,
            )
            bridge = DesktopBridge(nova_store, args, demo=True)
            workload = NovaDesktopWorkload(bridge)
            try:
                created_resp = await workload.portal.dispatch(
                    'POST', '/api/sessions', body=b'{"request_id":"snap-restart-1"}',
                )
                sid = json.loads(created_resp.body)['id']
                delivered = []

                async def on_msg(payload):
                    delivered.append(json.loads(payload))

                async def on_close(_reason):
                    pass

                # Stale high after=50 from a previous host epoch must still receive current revision=1 immediately
                handle = await workload.open_stream(
                    f'/stream/sessions/{sid}?mode=snapshot&after=50&epoch=stale-prev-epoch',
                    on_msg,
                    on_close,
                )
                try:
                    self.assertEqual(handle.delivery_mode, 'snapshot')
                    self.assertTrue(handle.shareable)
                    self.assertTrue(bool(handle.stream_epoch))
                    for _ in range(40):
                        if delivered:
                            break
                        await asyncio.sleep(0.02)
                    self.assertGreaterEqual(len(delivered), 1)
                    self.assertEqual(delivered[0]['session_id'], sid)
                    self.assertEqual(delivered[0]['mode'], 'snapshot')
                    self.assertEqual(delivered[0]['epoch'], handle.stream_epoch)
                    self.assertEqual(delivered[0]['seq'], 1)
                finally:
                    await handle.close()
            finally:
                workload.close()
                await bridge.close()
                nova_store.close()

    async def test_nova_workload_passes_standard_contract_suite_and_keeps_legacy_portal_independent(self):
        from novalink_agent import verify_workload_adapter_contract
        from nova.novalink_plugin import NovaDesktopWorkload
        from nova.remote_desktop import DesktopPortal

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'nova_home'
            cfg_dir = root / 'cfg'
            home.mkdir()
            cfg_dir.mkdir()
            nova_store = Store(home / 'state.db')
            args = SimpleNamespace(
                home=home, config_dir=cfg_dir, data_dir=root / 'data', deny_path=[],
                enable_file_writes=True, enable_code_run=False,
            )
            bridge = DesktopBridge(nova_store, args, demo=True)
            workload = NovaDesktopWorkload(bridge)
            legacy_portal = DesktopPortal(bridge)
            try:
                created_resp = await workload.portal.dispatch(
                    'POST', '/api/sessions', body=b'{"request_id":"contract-1"}',
                )
                sid = json.loads(created_resp.body)['id']

                summary = await verify_workload_adapter_contract(
                    workload,
                    read_path='/api/sessions',
                    stream_path=f'/stream/sessions/{sid}',
                    expect_etag=True,
                    expect_cache_header=True,
                    expect_stream_mode='snapshot',
                    expect_snapshot_restart_recovery=True,
                )
                self.assertEqual(summary['workload_id'], 'nova')
                self.assertEqual(summary['stream_mode'], 'snapshot')
                self.assertGreaterEqual(summary['restart_recovery_seq'], 1)
                self.assertLess(summary['restart_recovery_seq'], 9999)

                # Legacy DesktopPortal continues serving independently without NovaLink host running
                legacy_sessions = await legacy_portal.dispatch('GET', '/api/sessions')
                self.assertEqual(legacy_sessions.status, 200)
                self.assertTrue(any(row['id'] == sid for row in json.loads(legacy_sessions.body)['items']))
            finally:
                legacy_portal.close()
                workload.close()
                await bridge.close()
                nova_store.close()


if __name__ == '__main__':
    unittest.main()
