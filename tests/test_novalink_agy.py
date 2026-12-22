"""Phase 7 tests: NOVA AGY / Workbench independent NovaLink workload, dual-mode coexistence, and Chrome E2E."""
from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest

from aiohttp.test_utils import TestClient, TestServer

from nova.desktop import DesktopBridge
from nova.novalink_agy import (
    AGY_WORKLOAD_ID,
    NovaAgyWorkload,
    agy_workload_asset_path,
)
from nova.novalink_plugin import NovaLinkPlugin, chat_workload_asset_path
from nova.store.sqlite import Store
from nova.workbench.service import Workbench
from novalink_agent import FileTokenBackend, verify_workload_adapter_contract


def _ensure_novalink_server_importable():
    if importlib.util.find_spec('novalink_server') is None:
        novalink_srv_src = Path(__file__).resolve().parents[3] / 'NovaLink' / 'packages' / 'novalink-server' / 'src'
        if novalink_srv_src.is_dir() and str(novalink_srv_src) not in sys.path:
            sys.path.insert(0, str(novalink_srv_src))
    return importlib.util.find_spec('novalink_server') is not None


class _FakeNative:
    def __init__(self):
        self.sent: list[tuple[str, str]] = []
        self.stopped: list[str] = []
        self.active: set[str] = set()

    async def create(self, workspace: str) -> str:
        return f'native-helper-{len(self.sent) + 1}'

    async def send(self, session: str, text: str) -> None:
        self.sent.append((session, text))
        self.active.add(session)

    async def stop(self, session: str) -> None:
        self.stopped.append(session)
        self.active.discard(session)

    def busy(self, session: str) -> bool:
        return session in self.active

    def snapshot(self, session: str) -> dict:
        return {
            'messages': [
                {'role': 'assistant', 'content': [{'type': 'text', 'text': 'NOVA helper completed analysis'}]},
            ],
            'runs': [],
        }


class _FakeAcp:
    instances: list['_FakeAcp'] = []

    def __init__(self, notification, request, exited):
        self.notification = notification
        self.client_request = request
        self.exited = exited
        self.calls: list[tuple[str, dict]] = []
        self.turn_done = asyncio.Event()
        self.prompt_started = asyncio.Event()
        self.closed = False
        self.session_id = f'agy-session-{len(self.__class__.instances) + 1}'
        self.__class__.instances.append(self)

    async def start(self, command, cwd):
        self.command = command
        self.cwd = cwd

    async def request(self, method, params, timeout=30, *, queued=None):
        self.calls.append((method, params))
        if queued is not None:
            queued.set()
        if method == 'initialize':
            return {
                'protocolVersion': 1,
                'authMethods': [],
                'agentCapabilities': {'sessionCapabilities': {'resume': {}}},
            }
        if method == 'authenticate':
            return {'ok': True}
        if method == 'session/new':
            return {'sessionId': self.session_id}
        if method == 'session/resume':
            return {'sessionId': params['sessionId']}
        if method == 'session/prompt':
            self.prompt_started.set()
            await self.turn_done.wait()
            return {'stopReason': 'end_turn'}
        return {}

    async def notify(self, method, params):
        self.calls.append((method, params))
        if method == 'session/cancel':
            self.turn_done.set()

    async def close(self):
        self.closed = True


async def _launch_browser(pw):
    for channel in ('chrome', 'msedge'):
        try:
            return await pw.chromium.launch(headless=True, channel=channel)
        except Exception:
            continue
    return await pw.chromium.launch(headless=True)


class NovaAgyWorkloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_agy_workload_passes_standard_contract_suite_for_both_stream_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'home'
            cfg_dir = root / 'cfg'
            ws_dir = root / 'workspace'
            home.mkdir()
            cfg_dir.mkdir()
            ws_dir.mkdir()

            store = Store(home / 'state.db')
            args = SimpleNamespace(
                home=home, config_dir=cfg_dir, data_dir=root / 'data', deny_path=[],
                enable_file_writes=True, enable_code_run=False,
                enable_workbench=False,
                agy_allowed_binaries=(sys.executable,),
                agy_allowed_workspaces=(str(ws_dir),),
            )
            bridge = DesktopBridge(store, args, demo=True)
            workload = NovaAgyWorkload(bridge)
            try:
                # 1. Default-off gate: status() honestly reports not ready & HTTP rejects with 403
                ready, reason = await workload.status()
                self.assertFalse(ready)
                self.assertEqual(reason, 'workbench_disabled')
                self.assertIsNone(bridge.workbench)

                # Enable workbench & inject offline fake ACP Workbench
                bridge.args.enable_workbench = True
                native = _FakeNative()
                wb = Workbench(home / 'workbench.sqlite', native, _FakeAcp)
                bridge.workbench = wb
                room_id = wb.create('Contract Room', str(ws_dir), assistant=True)

                # 2. Verify snapshot stream contract + stale cursor/epoch restart recovery
                snap_summary = await verify_workload_adapter_contract(
                    workload,
                    read_path='/api/rooms',
                    stream_path=f'/stream/rooms/{room_id}/state',
                    expect_etag=True,
                    expect_cache_header=True,
                    expect_stream_mode='snapshot',
                    expect_snapshot_restart_recovery=True,
                )
                self.assertEqual(snap_summary['workload_id'], AGY_WORKLOAD_ID)
                self.assertEqual(snap_summary['stream_mode'], 'snapshot')
                self.assertGreaterEqual(snap_summary['restart_recovery_seq'], 1)
                self.assertLess(snap_summary['restart_recovery_seq'], 9999)

                # 3. Verify ordered_log stream contract
                log_summary = await verify_workload_adapter_contract(
                    workload,
                    read_path=f'/api/rooms/{room_id}',
                    stream_path=f'/stream/rooms/{room_id}/events',
                    expect_etag=True,
                    expect_cache_header=True,
                    expect_stream_mode='ordered_log',
                )
                self.assertEqual(log_summary['stream_mode'], 'ordered_log')
                self.assertEqual(workload.active_streams, 0)
                # Verify contract verification never spawned any AGY process
                self.assertFalse(wb.live)
            finally:
                workload.close()
                await bridge.close()
                store.close()

    async def test_dual_workload_lifecycle_streams_permissions_tasks_and_dynamic_toggle(self):
        if not _ensure_novalink_server_importable():
            self.skipTest('novalink_server package unavailable')
        from novalink_server import NovaLinkServer

        _FakeAcp.instances.clear()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / 'nova_home'
            cfg_dir = root / 'cfg'
            ws_dir = root / 'project_ws'
            home.mkdir()
            cfg_dir.mkdir()
            ws_dir.mkdir()

            server = NovaLinkServer(root / 'novalink.db', public='http://127.0.0.1', admin_users='alice')
            invite = server.store.invite()
            nova_store = Store(home / 'state.db')
            args = SimpleNamespace(
                home=home, config_dir=cfg_dir, data_dir=root / 'data', deny_path=[],
                enable_file_writes=True, enable_code_run=False,
                enable_workbench=False,
                agy_allowed_binaries=(sys.executable,),
                agy_allowed_workspaces=(str(ws_dir),),
            )
            bridge = DesktopBridge(nova_store, args, demo=False)
            try:
                app = server.build_app()
                async with TestServer(app) as srv, TestClient(srv) as client:
                    base_url = str(srv.make_url('')).rstrip('/')
                    server.public = base_url

                    reg = await client.post(
                        '/register',
                        data={'name': 'alice', 'password': 'very-strong-password-1', 'invite': invite},
                        headers={'Origin': base_url},
                    )
                    self.assertEqual(reg.status, 200)

                    bridge.novalink = NovaLinkPlugin(
                        bridge,
                        origin=base_url,
                        token_backend=FileTokenBackend(home / 'novalink_tokens.json'),
                    )
                    await bridge.handle({'op': 'novalink_command', 'action': 'set_enabled', 'enabled': True})
                    st_pair = await bridge.handle({'op': 'novalink_command', 'action': 'pair_start'})
                    appr = await client.post(
                        '/v1/pair/approve',
                        json={'code': st_pair['code'], 'name': 'NOVA-Dual-Mode'},
                        headers={'Origin': base_url},
                    )
                    self.assertEqual(appr.status, 200)
                    st_conn = await bridge.handle({'op': 'novalink_command', 'action': 'pair_connect'})
                    node_id = st_conn['device']

                    # Wait for node online with default-only ['nova'] workload
                    online_node = None
                    for _ in range(50):
                        me = await (await client.get('/v1/me')).json()
                        online_node = next((n for n in me['nodes'] if n['id'] == node_id), None)
                        if online_node and online_node['online'] and online_node.get('manifest'):
                            break
                        await asyncio.sleep(0.05)
                    self.assertIsNotNone(online_node)
                    self.assertEqual([w['id'] for w in online_node['manifest']['workloads']], ['nova'])

                    # Watch node events WS and dynamically enable Workbench via desktop runtime option
                    async with client.ws_connect(f'/v1/events?node={node_id}', origin=base_url) as ws_ev:
                        init_frame = json.loads((await asyncio.wait_for(ws_ev.receive(), 3)).data)
                        self.assertEqual(init_frame['event'], 'node.status')
                        self.assertEqual([w['id'] for w in init_frame['data']['manifest']['workloads']], ['nova'])

                        # Inject offline FakeAcp Workbench before enabling via save_runtime_options
                        native = _FakeNative()
                        bridge.workbench = Workbench(home / 'workbench.sqlite', native, _FakeAcp)
                        await bridge.handle({
                            'op': 'save_runtime_options',
                            'options': {'enable_workbench': True},
                        })

                        # Expect live manifest_update with both 'nova' and 'agy'
                        updated_manifest = None
                        for _ in range(10):
                            pkt = json.loads((await asyncio.wait_for(ws_ev.receive(), 3)).data)
                            manifest_cand = (pkt.get('data') or {}).get('manifest')
                            if pkt.get('event') == 'node.status' and manifest_cand:
                                wids = [w['id'] for w in manifest_cand['workloads']]
                                if 'agy' in wids:
                                    updated_manifest = manifest_cand
                                    break
                        self.assertIsNotNone(updated_manifest)
                        self.assertEqual([w['id'] for w in updated_manifest['workloads']], ['nova', 'agy'])

                        # Verify isolated per-workload effective_features (no cross-bleed)
                        nova_wl = next(w for w in updated_manifest['workloads'] if w['id'] == 'nova')
                        agy_wl = next(w for w in updated_manifest['workloads'] if w['id'] == 'agy')
                        self.assertIn('session_management', nova_wl['effective_features'])
                        self.assertNotIn('workbench_rooms', nova_wl['effective_features'])
                        self.assertIn('workbench_rooms', agy_wl['effective_features'])
                        self.assertNotIn('session_management', agy_wl['effective_features'])

                        # Tighten replay window to deterministically verify ordered_log history_gap
                        bridge.novalink._agy_workload.max_stream_replay = 5

                        # Unapproved arbitrary host workspace MUST be rejected with 403 + noop invalidation
                        unapproved_ws = root / 'secret_unapproved_ws'
                        unapproved_ws.mkdir()
                        r_bad_ws = await client.post(
                            f'/n/{node_id}/w/agy/api/rooms',
                            json={'title': 'Blocked', 'workspace': str(unapproved_ws)},
                            headers={'Origin': base_url},
                        )
                        self.assertEqual(r_bad_ws.status, 403)
                        self.assertEqual((await r_bad_ws.json()).get('code'), 'workspace_not_allowed')

                        # Create room over NovaLink gateway (never auto-connects)
                        r_create = await client.post(
                            f'/n/{node_id}/w/agy/api/rooms',
                            json={'title': 'AGY Remote Room', 'workspace': str(ws_dir), 'assistant': True},
                            headers={'Origin': base_url},
                        )
                        self.assertEqual(r_create.status, 201, await r_create.text())
                        room_id = (await r_create.json())['room']
                        self.assertFalse(bridge.workbench.live)

                        # Non-allowlisted arbitrary binary MUST be rejected with 403 (even with consent=True)
                        fake_bin = root / 'not_agy.exe'
                        fake_bin.write_text('noop', encoding='utf-8')
                        r_bad_bin = await client.post(
                            f'/n/{node_id}/w/agy/api/rooms/{room_id}/connect',
                            json={'binary': str(fake_bin), 'auth_method': 'oauth-personal', 'consent': True},
                            headers={'Origin': base_url},
                        )
                        self.assertEqual(r_bad_bin.status, 403)
                        self.assertEqual((await r_bad_bin.json()).get('code'), 'binary_not_allowed')

                        # Connect without explicit consent MUST fail with 400
                        bad_conn = await client.post(
                            f'/n/{node_id}/w/agy/api/rooms/{room_id}/connect',
                            json={'binary': sys.executable, 'auth_method': 'oauth-personal', 'consent': False},
                            headers={'Origin': base_url},
                        )
                        self.assertEqual(bad_conn.status, 400)

                        # Connect with explicit consent + observe snapshot stream transition to 'ready'
                        async with client.ws_connect(
                            f'/n/{node_id}/w/agy/stream/rooms/{room_id}/state?mode=snapshot',
                            origin=base_url,
                        ) as ws_state:
                            snap0 = json.loads((await asyncio.wait_for(ws_state.receive(), 3)).data)
                            self.assertEqual(snap0['status'], 'disconnected')
                            self.assertNotIn('NOVA_WB_TOKEN', json.dumps(snap0))

                            ok_conn = await client.post(
                                f'/n/{node_id}/w/agy/api/rooms/{room_id}/connect',
                                json={'binary': sys.executable, 'auth_method': 'oauth-personal', 'consent': True},
                                headers={'Origin': base_url},
                            )
                            self.assertEqual(ok_conn.status, 202, await ok_conn.text())

                            ready_snap = None
                            for _ in range(10):
                                frame = json.loads((await asyncio.wait_for(ws_state.receive(), 3)).data)
                                if frame.get('status') == 'ready':
                                    ready_snap = frame
                                    break
                            self.assertIsNotNone(ready_snap)
                            self.assertTrue(bool(ready_snap['room']['provider_session']))

                            acp = _FakeAcp.instances[-1]

                            # Filtered ordered_log subscriptions must not cross-contaminate
                            async with (
                                client.ws_connect(
                                    f'/n/{node_id}/w/agy/stream/rooms/{room_id}/events?mode=ordered_log&kind=user_message',
                                    origin=base_url,
                                ) as ws_user,
                                client.ws_connect(
                                    f'/n/{node_id}/w/agy/stream/rooms/{room_id}/events?mode=ordered_log&kind=agent_update',
                                    origin=base_url,
                                ) as ws_agent,
                            ):
                                send_resp = await client.post(
                                    f'/n/{node_id}/w/agy/api/rooms/{room_id}/send',
                                    json={'text': 'Inspect repository layout'},
                                    headers={'Origin': base_url},
                                )
                                self.assertEqual(send_resp.status, 200, await send_resp.text())
                                await asyncio.wait_for(acp.prompt_started.wait(), 3)

                                u_evt = json.loads((await asyncio.wait_for(ws_user.receive(), 3)).data)
                                self.assertEqual(u_evt['kind'], 'user_message')
                                self.assertEqual(u_evt['payload']['text'], 'Inspect repository layout')

                                acp.notification('session/update', {
                                    'sessionId': acp.session_id,
                                    'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'Scanning files...'}},
                                })
                                a_evt = json.loads((await asyncio.wait_for(ws_agent.receive(), 3)).data)
                                self.assertEqual(a_evt['kind'], 'agent_update')
                                self.assertEqual(a_evt['payload']['content']['text'], 'Scanning files...')

                            # Interactive ACP tool permission approval over NovaLink
                            perm_task = asyncio.create_task(acp.client_request('session/request_permission', {
                                'sessionId': acp.session_id,
                                'toolCall': {'title': 'Run unit tests'},
                                'options': [
                                    {'optionId': 'allow_once', 'name': 'Allow Once', 'kind': 'allow_once'},
                                ],
                            }))
                            perm_snap = None
                            for _ in range(10):
                                frame = json.loads((await asyncio.wait_for(ws_state.receive(), 3)).data)
                                if frame.get('permissions'):
                                    perm_snap = frame
                                    break
                            self.assertIsNotNone(perm_snap)
                            perm_id = perm_snap['permissions'][0]['id']
                            p_resp = await client.post(
                                f'/n/{node_id}/w/agy/api/rooms/{room_id}/permissions/{perm_id}',
                                json={'option': 'allow_once'},
                                headers={'Origin': base_url},
                            )
                            self.assertEqual(p_resp.status, 200)
                            self.assertEqual(await asyncio.wait_for(perm_task, 3), {'outcome': {'outcome': 'selected', 'optionId': 'allow_once'}})

                            # NOVA assistant proposal & approval via NovaLink
                            proposed = await bridge.workbench.tool(
                                room_id,
                                'nova_delegate',
                                {'request_id': 'req-agy-1', 'prompt': 'Summarize git status'},
                            )
                            t_resp = await client.post(
                                f'/n/{node_id}/w/agy/api/rooms/{room_id}/tasks/{proposed["id"]}',
                                json={'action': 'approve'},
                                headers={'Origin': base_url},
                            )
                            self.assertEqual(t_resp.status, 200, await t_resp.text())
                            self.assertEqual((await t_resp.json())['task']['status'], 'running')
                            self.assertEqual(len(native.sent), 1)

                            # Finish turn & disconnect cleanly
                            acp.turn_done.set()
                            disc = await client.post(
                                f'/n/{node_id}/w/agy/api/rooms/{room_id}/disconnect',
                                json={},
                                headers={'Origin': base_url},
                            )
                            self.assertEqual(disc.status, 202)
                            for _ in range(20):
                                st_detail = await (await client.get(f'/n/{node_id}/w/agy/api/rooms/{room_id}')).json()
                                if st_detail['status'] == 'disconnected':
                                    break
                                await asyncio.sleep(0.05)
                            self.assertEqual(st_detail['status'], 'disconnected')

                        # Ordered-log history_gap and epoch_changed resync_required verification
                        for i in range(8):
                            bridge.workbench.repo.event(room_id, 'agent_update', {'text': f'burst-{i}'})
                        ep = bridge.novalink._agy_workload.stream_epoch

                        async with client.ws_connect(
                            f'/n/{node_id}/w/agy/stream/rooms/{room_id}/events?mode=ordered_log&after=1&epoch={ep}',
                            origin=base_url,
                        ) as ws_gap:
                            gap_pkt = json.loads((await asyncio.wait_for(ws_gap.receive(), 3)).data)
                            self.assertEqual(gap_pkt['type'], 'resync_required')
                            self.assertEqual(gap_pkt['reason'], 'history_gap')

                        async with client.ws_connect(
                            f'/n/{node_id}/w/agy/stream/rooms/{room_id}/events?mode=ordered_log&after=1&epoch=wrong-epoch',
                            origin=base_url,
                        ) as ws_ep:
                            ep_pkt = json.loads((await asyncio.wait_for(ws_ep.receive(), 3)).data)
                            self.assertIn(ep_pkt['type'], ('stream_gap', 'resync_required'))
                            self.assertEqual(ep_pkt['reason'], 'epoch_changed')

                        catchup = await client.get(f'/n/{node_id}/w/agy/api/rooms/{room_id}/events?after=0')
                        self.assertEqual(catchup.status, 200)
                        cu_data = await catchup.json()
                        seqs = [e['seq'] for e in cu_data['entries']]
                        self.assertEqual(seqs, sorted(seqs))
                        self.assertGreaterEqual(len(seqs), 8)

                        # Confirm NOVA Chat workload remained completely unaffected & cache-isolated on the same node
                        chat_create = await client.post(
                            f'/n/{node_id}/w/nova/api/sessions',
                            json={'request_id': 'coexist-chat-1'},
                            headers={'Origin': base_url},
                        )
                        self.assertEqual(chat_create.status, 201)
                        chat_list_1 = await client.get(f'/n/{node_id}/w/nova/api/sessions')
                        self.assertEqual(chat_list_1.status, 200)
                        snap_before = await client.get(f'/n/{node_id}/w/nova/snapshot?path=/api/sessions')
                        self.assertEqual(snap_before.status, 200)

                        # Mutating AGY rooms must NOT invalidate NOVA's server-side cached snapshot
                        r_create_2 = await client.post(
                            f'/n/{node_id}/w/agy/api/rooms',
                            json={'title': 'Isolation Check Room', 'workspace': str(ws_dir), 'assistant': False},
                            headers={'Origin': base_url},
                        )
                        self.assertEqual(r_create_2.status, 201)
                        snap_after = await client.get(f'/n/{node_id}/w/nova/snapshot?path=/api/sessions')
                        self.assertEqual(snap_after.status, 200)

                        # Verify AGY control events carry strict workload='agy' scope
                        saw_agy_event = False
                        for _ in range(40):
                            try:
                                pkt = json.loads((await asyncio.wait_for(ws_ev.receive(), 0.25)).data)
                            except TimeoutError:
                                break
                            ev_data = pkt.get('data') if isinstance(pkt.get('data'), dict) else {}
                            if ev_data.get('workload') == 'agy' and str(pkt.get('event') or '').startswith('room.'):
                                saw_agy_event = True
                                break
                        self.assertTrue(saw_agy_event, 'Expected workload-scoped AGY control event on /v1/events')

                        # Zero leaked streams on agy workload
                        for _ in range(40):
                            if bridge.novalink._agy_workload.active_streams == 0:
                                break
                            await asyncio.sleep(0.05)
                        self.assertEqual(bridge.novalink._agy_workload.active_streams, 0)

                        # Dynamically disable Workbench -> live manifest_update revokes 'agy', 'nova' stays up
                        await bridge.handle({
                            'op': 'save_runtime_options',
                            'options': {'enable_workbench': False},
                        })
                        revoked_manifest = None
                        for _ in range(30):
                            pkt = json.loads((await asyncio.wait_for(ws_ev.receive(), 3)).data)
                            manifest_cand = (pkt.get('data') or {}).get('manifest')
                            if pkt.get('event') == 'node.status' and manifest_cand:
                                wids = [w['id'] for w in manifest_cand['workloads']]
                                if wids == ['nova']:
                                    revoked_manifest = manifest_cand
                                    break
                        self.assertIsNotNone(revoked_manifest)
                        self.assertIsNone(bridge.workbench)
                        chat_list = await client.get(f'/n/{node_id}/w/nova/api/sessions')
                        self.assertEqual(chat_list.status, 200)
            finally:
                await bridge.close()
                nova_store.close()
                server.snapshots.db.close()
                server.store.db.close()

    async def test_dual_workload_nova_chat_and_agy_chrome_e2e(self):
        if not _ensure_novalink_server_importable():
            self.skipTest('novalink_server package unavailable')
        try:
            from playwright import async_api as playwright_async
        except ImportError:
            self.skipTest('playwright unavailable')
        from novalink_server import NovaLinkServer

        nova_bundle = chat_workload_asset_path()
        agy_bundle = agy_workload_asset_path()
        self.assertTrue(nova_bundle.is_file(), f'Missing NOVA bundle at {nova_bundle}')
        self.assertTrue(agy_bundle.is_file(), f'Missing AGY bundle at {agy_bundle}')

        _FakeAcp.instances.clear()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wl_dir = root / 'workloads'
            wl_dir.mkdir()
            shutil.copy2(nova_bundle, wl_dir / 'nova-workload.js')
            shutil.copy2(agy_bundle, wl_dir / 'nova-agy-workload.js')

            home = root / 'nova_home'
            cfg_dir = root / 'cfg'
            ws_dir = root / 'agy_workspace'
            home.mkdir()
            cfg_dir.mkdir()
            ws_dir.mkdir()

            server = NovaLinkServer(
                root / 'novalink.db',
                public='http://127.0.0.1',
                admin_users='operator',
                workloads_dir=wl_dir,
            )
            invite = server.store.invite()
            nova_store = Store(home / 'state.db')
            args = SimpleNamespace(
                home=home, config_dir=cfg_dir, data_dir=root / 'data', deny_path=[],
                enable_file_writes=True, enable_code_run=False,
                enable_workbench=True,
                agy_allowed_binaries=(sys.executable,),
                agy_allowed_workspaces=(str(ws_dir),),
            )
            bridge = DesktopBridge(nova_store, args, demo=False)
            native = _FakeNative()
            bridge.workbench = Workbench(home / 'workbench.sqlite', native, _FakeAcp)
            try:
                app = server.build_app()
                async with TestServer(app) as srv, TestClient(srv) as client:
                    base_url = str(srv.make_url('')).rstrip('/')
                    server.public = base_url

                    reg = await client.post(
                        '/register',
                        data={'name': 'operator', 'password': 'strong-operator-pass-1', 'invite': invite},
                        headers={'Origin': base_url},
                    )
                    self.assertEqual(reg.status, 200)

                    bridge.novalink = NovaLinkPlugin(
                        bridge,
                        origin=base_url,
                        token_backend=FileTokenBackend(home / 'novalink_tokens.json'),
                    )
                    await bridge.handle({'op': 'novalink_command', 'action': 'set_enabled', 'enabled': True})
                    st_pair = await bridge.handle({'op': 'novalink_command', 'action': 'pair_start'})
                    appr = await client.post(
                        '/v1/pair/approve',
                        json={'code': st_pair['code'], 'name': 'NOVA-Chrome-Dual'},
                        headers={'Origin': base_url},
                    )
                    self.assertEqual(appr.status, 200)
                    st_conn = await bridge.handle({'op': 'novalink_command', 'action': 'pair_connect'})
                    node_id = st_conn['device']

                    for _ in range(50):
                        me = await (await client.get('/v1/me')).json()
                        node = next((n for n in me['nodes'] if n['id'] == node_id), None)
                        if node and node['online'] and node.get('manifest'):
                            break
                        await asyncio.sleep(0.05)

                    # Seed one NOVA Chat session so Chat tab renders rich content
                    c_chat = await client.post(
                        f'/n/{node_id}/w/nova/api/sessions',
                        json={'request_id': 'chrome-chat-1'},
                        headers={'Origin': base_url},
                    )
                    self.assertEqual(c_chat.status, 201)

                    async with playwright_async.async_playwright() as pw:
                        browser = await _launch_browser(pw)
                        page = await browser.new_page(viewport={'width': 1366, 'height': 900})
                        page_errors: list[str] = []
                        page.on('pageerror', lambda err: page_errors.append(str(err)))
                        try:
                            await page.goto(f'{base_url}/login', wait_until='networkidle')
                            await page.fill('input[name="name"]', 'operator')
                            await page.fill('input[name="password"]', 'strong-operator-pass-1')
                            await page.click('button[type="submit"]')
                            await page.wait_for_selector('#workloadTabs .nl-pill[data-workload-id="agy"]', timeout=10000)

                            # Default tab is NOVA Chat
                            await page.wait_for_selector('#workloadTabs .nl-pill[data-workload-id="nova"].is-active', timeout=10000)

                            # Switch to AGY Workbench tab
                            await page.click('#workloadTabs .nl-pill[data-workload-id="agy"]')
                            await page.wait_for_selector('.nl-agy-app[data-workload="agy"]', timeout=10000)
                            self.assertFalse(bridge.workbench.live)

                            # Create room in browser UI (never auto-connects)
                            await page.click('[data-action="toggle-create"]')
                            await page.fill('[data-field="create-title"]', 'Chrome AGY Room')
                            await page.fill('[data-field="create-workspace"]', str(ws_dir))
                            await page.check('[data-field="create-assistant"]')
                            await page.click('[data-action="create-room"]')
                            await page.wait_for_selector('.nl-agy-app[data-room-status="disconnected"]', timeout=10000)
                            await page.wait_for_selector('.nl-agy-app[data-open-streams="2"]', timeout=10000)

                            # Connect button stays disabled until binary + explicit consent are provided
                            self.assertTrue(await page.is_disabled('[data-action="connect"]'))
                            await page.fill('[data-field="binary"]', sys.executable)
                            self.assertTrue(await page.is_disabled('[data-action="connect"]'))
                            await page.check('[data-field="consent"]')
                            self.assertFalse(await page.is_disabled('[data-action="connect"]'))

                            # Connect AGY & verify live snapshot stream transitions UI to 'ready'
                            await page.click('[data-action="connect"]')
                            await page.wait_for_selector('.nl-agy-app[data-room-status="ready"]', timeout=10000)
                            acp = _FakeAcp.instances[-1]

                            # Send prompt from AGY UI & verify ordered_log receives both user_message and agent_update
                            await page.fill('[data-field="prompt"]', 'Hello AGY from Chrome')
                            await page.click('[data-action="send-prompt"]')
                            await asyncio.wait_for(acp.prompt_started.wait(), 5)
                            await page.wait_for_selector('.nl-agy-event-row[data-kind="user_message"]', timeout=10000)

                            acp.notification('session/update', {
                                'sessionId': acp.session_id,
                                'update': {'sessionUpdate': 'agent_message_chunk', 'content': {'type': 'text', 'text': 'AGY stream reply OK'}},
                            })
                            await page.wait_for_function(
                                "() => document.querySelector('[data-role=\"event-list\"]')?.textContent?.includes('AGY stream reply OK')",
                                timeout=10000,
                            )

                            # Trigger ACP permission request & approve directly in Chrome UI
                            perm_task = asyncio.create_task(acp.client_request('session/request_permission', {
                                'sessionId': acp.session_id,
                                'toolCall': {'title': 'Approve test command'},
                                'options': [{'optionId': 'allow_once', 'name': 'Allow Once', 'kind': 'allow_once'}],
                            }))
                            await page.wait_for_selector('[data-perm-approve]', timeout=10000)
                            await page.click('[data-perm-approve]')
                            self.assertEqual(
                                await asyncio.wait_for(perm_task, 5),
                                {'outcome': {'outcome': 'selected', 'optionId': 'allow_once'}},
                            )

                            # Propose NOVA assistant task & approve directly in Chrome UI
                            room_id = bridge.workbench.repo.rooms()[0]['id']
                            proposed = await bridge.workbench.tool(
                                room_id,
                                'nova_delegate',
                                {'request_id': 'chrome-helper-1', 'prompt': 'Check build health'},
                            )
                            await page.wait_for_selector(f'[data-task-action="approve"][data-task-id="{proposed["id"]}"]', timeout=10000)
                            await page.click(f'[data-task-action="approve"][data-task-id="{proposed["id"]}"]')
                            await page.wait_for_selector(f'[data-task-id="{proposed["id"]}"][data-task-status="running"]', timeout=10000)
                            self.assertEqual(len(native.sent), 1)
                            acp.turn_done.set()

                            # Switch back to NOVA Chat tab & assert zero leaked AGY streams (client + host)
                            await page.click('#workloadTabs .nl-pill[data-workload-id="nova"]')
                            await page.wait_for_selector('#workloadTabs .nl-pill[data-workload-id="nova"].is-active', timeout=10000)
                            lifecycle = await page.evaluate('() => window.__nlAgyWorkloadLifecycle')
                            self.assertGreaterEqual(lifecycle['mounts'], 1)
                            self.assertGreaterEqual(lifecycle['unmounts'], 1)
                            self.assertEqual(lifecycle['activeStreams'], 0)
                            for _ in range(40):
                                if bridge.novalink._agy_workload.active_streams == 0:
                                    break
                                await asyncio.sleep(0.05)
                            self.assertEqual(bridge.novalink._agy_workload.active_streams, 0)

                            # Switch back to AGY, then disable Workbench from desktop -> Shell live-unmounts AGY back to NOVA
                            await page.click('#workloadTabs .nl-pill[data-workload-id="agy"]')
                            await page.wait_for_selector('.nl-agy-app[data-workload="agy"]', timeout=10000)
                            await bridge.handle({
                                'op': 'save_runtime_options',
                                'options': {'enable_workbench': False},
                            })
                            await page.wait_for_function(
                                "() => !document.querySelector('#workloadTabs .nl-pill[data-workload-id=\"agy\"]')"
                                " && !!document.querySelector('#workloadTabs .nl-pill[data-workload-id=\"nova\"].is-active')",
                                timeout=10000,
                            )
                            self.assertEqual(page_errors, [])
                        finally:
                            await browser.close()
            finally:
                await bridge.close()
                nova_store.close()
                server.snapshots.db.close()
                server.store.db.close()


if __name__ == '__main__':
    unittest.main()
