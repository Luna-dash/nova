"""Phase 4 end-to-end tests: NovaLink Bridge v2 HTTP/WS adapter, cache safety, remote redaction & event sync."""
from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from nova.bridge.novalink_adapter import NovaLinkBridgeAdapter, format_novalink_event
from nova.bridge.events import DomainEvent
from nova.bridge.registry import AccessPolicy, BridgePluginSpec, OpSpec
from nova.bridge.schema import EmptyInput
from nova.desktop import DesktopBridge
from nova.novalink_plugin import attach_nova_bridge, chat_workload_asset_path
from nova.store.sqlite import Store

# Locate adjacent NovaLink server source for real cloud relay integration tests (zero modification to NovaLink).
for _ancestor in Path(__file__).resolve().parents:
    _cand = _ancestor / 'NovaLink' / 'packages' / 'novalink-server' / 'src'
    if _cand.is_dir():
        if str(_cand) not in sys.path:
            sys.path.insert(0, str(_cand))
        break

try:
    from novalink_agent import FileTokenBackend, NovaLinkHost, WorkloadRequest
    from novalink_agent.transport import pair_node
    from novalink_protocol.events import normalize_control_event
    from novalink_server import NovaLinkServer
    from novalink_server.push import PushGateway
    _HAS_NOVALINK_STACK = True
except ImportError:  # pragma: no cover
    _HAS_NOVALINK_STACK = False


def _seed_config(cfg_dir: Path) -> None:
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / 'channels.toml').write_text(
        '[channels.axonhub]\nbase_url = "https://secret-lan.internal/v1"\napi_key = "sk-top-secret-999"\n',
        encoding='utf-8',
    )
    (cfg_dir / 'models.toml').write_text(
        '[defaults]\ncontext_window = 128000\n\n'
        '[models.gpt-a]\nchannel = "axonhub"\nmodel_id = "gpt-a"\nprotocol = "oai_responses"\nvision = true\n\n'
        '[models.gpt-b]\nchannel = "axonhub"\nmodel_id = "gpt-b"\nprotocol = "oai_chat"\nvision = false\n',
        encoding='utf-8',
    )
    (cfg_dir / 'settings.toml').write_text(
        'session_models = ["gpt-a", "gpt-b"]\n\n[selection]\nmain = "gpt-a"\n',
        encoding='utf-8',
    )


def _b64url_json(obj: dict) -> str:
    raw = json.dumps(obj, separators=(',', ':'), sort_keys=True).encode('utf-8')
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


@dataclass(frozen=True, slots=True)
class _TickInput:
    count: int = 3
    delay_ms: int = 0


@dataclass(frozen=True, slots=True)
class _TickChunk:
    step: int
    label: str


@dataclass(frozen=True, slots=True)
class _TickDone:
    done: bool = True


def _register_remote_demo_plugins(bridge: DesktopBridge) -> None:
    async def _ticks(ctx, args):
        count = int(args.get('count', 3))
        delay_s = max(0.0, int(args.get('delay_ms', 0)) / 1000.0)
        for i in range(1, count + 1):
            ctx.cancel_token.raise_if_cancelled()
            if delay_s > 0:
                await asyncio.sleep(delay_s)
                ctx.cancel_token.raise_if_cancelled()
            yield {'step': i, 'label': f'tick-{i}'}

    async def _boom(_ctx, _args):
        raise RuntimeError('simulated uncaught crash')

    bridge.bridge_registry.register(
        BridgePluginSpec(
            id='remote_demo',
            ops=(
                OpSpec(
                    name='remote_demo.ticks',
                    handler=_ticks,
                    input_schema=_TickInput,
                    output_schema=_TickDone,
                    chunk_schema=_TickChunk,
                    kind='stream',
                    timeout_ms=30_000,
                    access=AccessPolicy(surfaces=frozenset({'desktop', 'remote'}), require_owner_on_remote=False),
                ),
                OpSpec(
                    name='remote_demo.boom',
                    handler=_boom,
                    input_schema=EmptyInput,
                    output_schema=_TickDone,
                    kind='mutation',
                    access=AccessPolicy(surfaces=frozenset({'desktop', 'remote'}), require_owner_on_remote=True),
                    invalidates=('sessions',),
                ),
            ),
        )
    )


class Phase4NovaLinkAdapterUnitTests(unittest.IsolatedAsyncioTestCase):
    def test_chat_workload_bundle_exists_and_has_zero_tauri_imports(self):
        bundle = chat_workload_asset_path()
        self.assertTrue(bundle.is_file(), f'Expected built workload bundle at {bundle}')
        source = bundle.read_text(encoding='utf-8')
        self.assertNotIn('@tauri-apps/', source)
        self.assertRegex(source, r'\.nl-workload-mount\[data-workload-id=["\']?nova["\']?\]')
        self.assertIn('mount', source)

    def test_format_novalink_event_bounds_oversized_payload_and_respects_surfaces(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / 'config'
            _seed_config(cfg_dir)
            args = SimpleNamespace(home=root, config_dir=cfg_dir)
            with Store(root / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    # Desktop-only topic is never forwarded to NovaLink.
                    cred_ev = DomainEvent(epoch='e1', seq=1, topic='credentials', event='updated', payload={'locked': False})
                    self.assertIsNone(format_novalink_event(bridge.bridge_registry, cred_ev, workload_id='nova'))

                    # Oversized session event payload (> 8192 B) is truncated to pass NovaLink protocol validation.
                    huge_ev = DomainEvent(
                        epoch='e1',
                        seq=2,
                        topic='session.abc123',
                        event='live_updated',
                        payload={'session': 'abc123', 'cursor': 9, 'live': {'text': 'X' * 20000}},
                        invalidate=('sessions', 'session:abc123'),
                    )
                    formatted = format_novalink_event(bridge.bridge_registry, huge_ev, workload_id='nova')
                    self.assertIsNotNone(formatted)
                    self.assertEqual(formatted['topic'], 'session')
                    self.assertEqual(formatted['workload'], 'nova')
                    self.assertEqual(formatted['data']['session_id'], 'abc123')
                    self.assertTrue(formatted['data'].get('truncated'))
                    if _HAS_NOVALINK_STACK:
                        validated = normalize_control_event(formatted)
                        self.assertIsNotNone(validated, 'Formatted event must pass novalink_protocol.normalize_control_event')
                finally:
                    asyncio.run(bridge.close())

    async def test_stream_open_validation_rejects_multiplexed_or_unmarked_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / 'config'
            _seed_config(cfg_dir)
            args = SimpleNamespace(home=root, config_dir=cfg_dir)
            with Store(root / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    adapter = NovaLinkBridgeAdapter(bridge, workload_id='nova')

                    async def _noop_msg(_m):
                        pass

                    async def _noop_close(_r):
                        pass

                    for bad_path in (
                        '/stream/bridge-rpc',
                        '/stream/bridge-rpc?share=1',
                        '/stream/bridge-rpc?share=0&mode=snapshot',
                        '/stream/bridge-rpc?share=0&after=5',
                    ):
                        with self.subTest(bad_path=bad_path):
                            with self.assertRaises(ValueError):
                                await adapter.open_stream(bad_path, _noop_msg, _noop_close)
                finally:
                    await bridge.close()

    async def test_rejects_x_idempotency_key_and_preserves_cache_on_error(self):
        if not _HAS_NOVALINK_STACK:
            self.skipTest('novalink-agent not installed')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / 'config'
            _seed_config(cfg_dir)
            args = SimpleNamespace(home=root, config_dir=cfg_dir)
            with Store(root / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    adapter = NovaLinkBridgeAdapter(bridge, workload_id='nova')
                    resp = await adapter.handle_http(
                        WorkloadRequest(
                            method='POST',
                            path='/api/bridge/call/sessions.create',
                            headers={'X-NovaLink-Owner': 'owner-1', 'X-Idempotency-Key': 'wrong-hdr'},
                            body_bytes=b'{"workspace":""}',
                        )
                    )
                    self.assertEqual(resp.status, 400)
                    self.assertEqual(resp.headers.get('X-NovaLink-Invalidate'), 'noop')
                    body = json.loads(resp.body.decode('utf-8'))
                    self.assertFalse(body['ok'])
                    self.assertEqual(body['error']['code'], 'bridge/invalid_args')
                finally:
                    await bridge.close()


@unittest.skipUnless(_HAS_NOVALINK_STACK, 'NovaLink server/agent stack required for relay E2E tests')
class Phase4NovaLinkRelayE2ETests(unittest.IsolatedAsyncioTestCase):
    async def test_full_bridge_v2_over_real_novalink_server_zero_mod(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            async def _push_sender(_sub, _payload):
                return True

            server = NovaLinkServer(
                tmp_path / 'novalink.db',
                public='http://127.0.0.1',
                admin_users='alice',
                push_gateway=PushGateway(sender=_push_sender),
            )
            invite = server.store.invite()

            data_dir = tmp_path / 'nova_data'
            cfg_dir = data_dir / 'config'
            _seed_config(cfg_dir)
            local_ws = tmp_path / 'host_secret_workspace'
            local_ws.mkdir()

            args = SimpleNamespace(home=data_dir, config_dir=cfg_dir)
            with Store(data_dir / 'state.db') as nova_store:
                bridge = DesktopBridge(nova_store, args, demo=True)
                _register_remote_demo_plugins(bridge)

                # Seed one desktop session pointing at a real host path AND one hidden child delegation session.
                desktop_created = await bridge.bridge_runtime.call('sessions.create', {'workspace': str(local_ws)})
                desktop_sid = desktop_created['session']['id']
                nova_store.enqueue(desktop_sid, 'delegate work', 'inp-sub-p4')
                run_id = nova_store.claim_next(desktop_sid).run_id
                step_id = nova_store.start_step(run_id, {})
                with nova_store.db:
                    nova_store.db.execute(
                        "INSERT INTO calls (id,step_id,ordinal,provider_call_id,tool_name,tool_version,"
                        "args_json,args_hash,state,effect,intent_seq,result_seq,result_json) "
                        "VALUES ('call-sub-p4',?,0,'prov-sub-p4','subagent_run','1','{}','h','planned','none',NULL,NULL,NULL)",
                        (step_id,),
                    )
                del_id = nova_store.create_delegation(
                    origin_run_id=run_id,
                    origin_call_id='call-sub-p4',
                    task='inspect',
                    profile_snapshot={'model_profile': 'gpt-a'},
                    effective_policy={'mode': 'readonly'},
                    budget_scope_id='budget-p4',
                )
                child_sid = nova_store.db.execute(
                    'SELECT child_session_id FROM delegations WHERE id=?', (del_id,)
                ).fetchone()['child_session_id']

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

                    agent_state = tmp_path / 'agent_state'
                    host = NovaLinkHost(
                        base_url,
                        agent_state,
                        host_kind='nova',
                        host_version='3.0.0',
                        token_backend=FileTokenBackend(agent_state / 'tokens.json'),
                        ping_interval=30.0,
                    )
                    _workload, event_sync = attach_nova_bridge(host, bridge)

                    seen_codes: list[str] = []

                    async def approve_pair():
                        while not seen_codes:
                            await asyncio.sleep(0.03)
                        r = await client.post(
                            '/v1/pair/approve',
                            json={'code': seen_codes[0], 'name': 'NOVA-P4'},
                            headers={'Origin': base_url},
                        )
                        self.assertEqual(r.status, 200)

                    approver = asyncio.create_task(approve_pair())
                    node_id, _ = await pair_node(
                        base_url,
                        'NOVA-P4',
                        host.identity,
                        poll_interval=0.03,
                        on_code=lambda code, _u: seen_codes.append(code),
                    )
                    await approver

                    host.start()
                    event_sync.start()
                    try:
                        # Wait for node manifest to register online.
                        node = None
                        for _ in range(50):
                            me = await (await client.get('/v1/me')).json()
                            node = next((n for n in me['nodes'] if n['id'] == node_id), None)
                            if node and node['online'] and node['manifest']:
                                break
                            await asyncio.sleep(0.05)
                        self.assertIsNotNone(node)
                        self.assertIn('bridge_v2', node['manifest']['workloads'][0]['capabilities'])

                        api_base = f'/n/{node_id}/w/nova/api/bridge'

                        # 1. GET /api/bridge/query/models.get_state -> redacted remote output + ETag + 304 + Cloud Snapshot
                        m_resp = await client.get(f'{api_base}/query/models.get_state')
                        self.assertEqual(m_resp.status, 200)
                        etag = m_resp.headers.get('ETag')
                        self.assertTrue(etag and etag.startswith('"'))
                        m_env = await m_resp.json()
                        self.assertTrue(m_env['ok'])
                        self.assertEqual(m_env['result']['channels'][0]['base_url'], '')
                        self.assertEqual(m_env['result']['channels'][0]['credential_ref'], '')
                        self.assertEqual(m_env['result']['settings'], {})

                        m_304 = await client.get(f'{api_base}/query/models.get_state', headers={'If-None-Match': etag})
                        self.assertEqual(m_304.status, 304)

                        snap_hit = await client.get(f'/n/{node_id}/w/nova/snapshot?path=/api/bridge/query/models.get_state')
                        self.assertEqual(snap_hit.status, 200)
                        self.assertEqual(snap_hit.headers.get('X-NovaLink-Cache-Hit'), 'snapshot')

                        # 2. bridge.describe on remote only exposes remote-accessible ops
                        desc_resp = await client.get(f'{api_base}/query/bridge.describe')
                        self.assertEqual(desc_resp.status, 200)
                        desc_ops = (await desc_resp.json())['result']['ops']
                        self.assertIn('models.get_state', desc_ops)
                        self.assertIn('sessions.list', desc_ops)
                        self.assertNotIn('credentials.status', desc_ops)

                        # 3. POST /api/bridge/query/* (long-args fallback) MUST NOT wipe cloud snapshots!
                        post_q = await client.post(
                            f'{api_base}/query/sessions.list',
                            json={},
                            headers={'Origin': base_url},
                        )
                        self.assertEqual(post_q.status, 200)
                        post_q_body = await post_q.json()
                        self.assertTrue(post_q_body['ok'])
                        # Remote sessions.list redacts raw host workspace path to folder basename only!
                        listed_desktop = next(s for s in post_q_body['result']['sessions'] if s['id'] == desktop_sid)
                        self.assertEqual(listed_desktop['workspace'], 'host_secret_workspace')
                        self.assertNotIn(str(tmp_path), listed_desktop['workspace'])

                        snap_still_there = await client.get(
                            f'/n/{node_id}/w/nova/snapshot?path=/api/bridge/query/models.get_state'
                        )
                        self.assertEqual(snap_still_there.status, 200, 'POST /bridge/query/* must never wipe snapshots')

                        # 4. Remote security: block raw host workspace on sessions.create + block desktop-only ops + block child session
                        bad_ws = await client.post(
                            f'{api_base}/call/sessions.create',
                            json={'workspace': str(local_ws)},
                            headers={'Origin': base_url, 'Idempotency-Key': 'bad-ws-1'},
                        )
                        self.assertEqual(bad_ws.status, 403)
                        self.assertEqual((await bad_ws.json())['error']['code'], 'bridge/access_denied')

                        bad_cred = await client.post(
                            f'{api_base}/call/credentials.delete',
                            json={'name': 'x'},
                            headers={'Origin': base_url},
                        )
                        self.assertEqual(bad_cred.status, 403)
                        self.assertEqual((await bad_cred.json())['error']['code'], 'bridge/access_denied')

                        bad_child = await client.get(
                            f'{api_base}/query/sessions.snapshot?args={_b64url_json({"session": child_sid})}'
                        )
                        self.assertEqual(bad_child.status, 404)
                        self.assertEqual((await bad_child.json())['error']['code'], 'session/not_found')

                        # Uncaught exception inside handler returns 500 + X-NovaLink-Invalidate: noop (NEVER wipes snapshots!)
                        boom_resp = await client.post(
                            f'{api_base}/call/remote_demo.boom',
                            json={},
                            headers={'Origin': base_url},
                        )
                        self.assertEqual(boom_resp.status, 500)
                        self.assertEqual((await boom_resp.json())['error']['code'], 'bridge/internal')
                        snap_after_errors = await client.get(
                            f'/n/{node_id}/w/nova/snapshot?path=/api/bridge/query/models.get_state'
                        )
                        self.assertEqual(
                            snap_after_errors.status,
                            200,
                            'Failed/rejected POST /bridge/call/* must preserve cloud snapshots via X-NovaLink-Invalidate: noop',
                        )

                        # 5. Idempotent sessions.create via Idempotency-Key + bridge.receipt lookup
                        c1 = await client.post(
                            f'{api_base}/call/sessions.create',
                            json={'workspace': ''},
                            headers={'Origin': base_url, 'Idempotency-Key': 'nl-create-key-1'},
                        )
                        self.assertEqual(c1.status, 200)
                        sid1 = (await c1.json())['result']['session']['id']

                        c2 = await client.post(
                            f'{api_base}/call/sessions.create',
                            json={'workspace': ''},
                            headers={'Origin': base_url, 'Idempotency-Key': 'nl-create-key-1'},
                        )
                        self.assertEqual(c2.status, 200)
                        self.assertEqual((await c2.json())['result']['session']['id'], sid1)

                        rcpt = await client.get(
                            f'{api_base}/query/bridge.receipt?args={_b64url_json({"idempotency_key": "nl-create-key-1"})}'
                        )
                        self.assertEqual(rcpt.status, 200)
                        rcpt_body = await rcpt.json()
                        self.assertTrue(rcpt_body['result']['found'])
                        self.assertEqual(rcpt_body['result']['result']['session']['id'], sid1)

                        # 6. Direct WS /stream/bridge-rpc?share=0: ordered chunks, access deny, & cancel
                        ws_url = f'/n/{node_id}/w/nova/stream/bridge-rpc?share=0'
                        async with client.ws_connect(ws_url, origin=base_url) as rpc_ws:
                            # Desktop-only stream is rejected cleanly.
                            await rpc_ws.send_json({
                                'v': 2,
                                'kind': 'stream_open',
                                'id': 'deny-1',
                                'op': 'models.probe_channel',
                                'args': {'channel': 'axonhub'},
                            })
                            denied_frame = json.loads((await rpc_ws.receive(timeout=5)).data)
                            self.assertEqual(denied_frame['kind'], 'stream_end')
                            self.assertFalse(denied_frame['ok'])
                            self.assertEqual(denied_frame['error']['code'], 'bridge/access_denied')

                            # Valid remote read-only stream delivers ordered chunks + stream_end.
                            await rpc_ws.send_json({
                                'v': 2,
                                'kind': 'stream_open',
                                'id': 'ticks-1',
                                'op': 'remote_demo.ticks',
                                'args': {'count': 3, 'delay_ms': 0},
                            })
                            frames = []
                            for _ in range(4):
                                frames.append(json.loads((await rpc_ws.receive(timeout=5)).data))
                            self.assertEqual([f['kind'] for f in frames], ['stream_chunk', 'stream_chunk', 'stream_chunk', 'stream_end'])
                            self.assertEqual([f['chunk_seq'] for f in frames[:3]], [1, 2, 3])
                            self.assertEqual([f['data']['step'] for f in frames[:3]], [1, 2, 3])
                            self.assertTrue(frames[3]['ok'])

                            # Slow stream cancels cleanly on stream_cancel.
                            await rpc_ws.send_json({
                                'v': 2,
                                'kind': 'stream_open',
                                'id': 'cancel-1',
                                'op': 'remote_demo.ticks',
                                'args': {'count': 20, 'delay_ms': 250},
                            })
                            first_chunk = json.loads((await rpc_ws.receive(timeout=5)).data)
                            self.assertEqual(first_chunk['kind'], 'stream_chunk')
                            await rpc_ws.send_json({
                                'v': 2,
                                'kind': 'stream_cancel',
                                'id': 'cancel-1',
                                'reason': 'user_aborted',
                            })
                            end_frame = None
                            for _ in range(5):
                                f = json.loads((await rpc_ws.receive(timeout=5)).data)
                                if f['id'] == 'cancel-1' and f['kind'] == 'stream_end':
                                    end_frame = f
                                    break
                            self.assertIsNotNone(end_frame)
                            self.assertFalse(end_frame['ok'])
                            self.assertEqual(end_frame['error']['code'], 'bridge/cancelled')

                        # 7. DomainEventBus -> NovaBridgeEventSync -> /v1/events for non-session topics (models)
                        async with client.ws_connect(f'/v1/events?node={node_id}', origin=base_url) as ev_ws:
                            first_ev = json.loads((await ev_ws.receive(timeout=5)).data)
                            self.assertEqual(first_ev['event'], 'node.status')

                            # Trigger desktop models mutation -> emits models event -> forwards via NovaLink & invalidates models snapshot.
                            cur_models = await bridge.bridge_runtime.call('models.get_state', {})
                            await bridge.bridge_runtime.call(
                                'models.update_routing',
                                {'revision': cur_models['revision'], 'session_models': ['gpt-b', 'gpt-a']},
                            )
                            received_models_ev = None
                            for _ in range(5):
                                msg = await ev_ws.receive(timeout=5)
                                if msg.type != WSMsgType.TEXT:
                                    continue
                                pkt = json.loads(msg.data)
                                if pkt.get('data', {}).get('topic') == 'models':
                                    received_models_ev = pkt
                                    break
                            self.assertIsNotNone(received_models_ev, 'models DomainEvent must propagate to /v1/events')
                            self.assertEqual(received_models_ev['data']['workload'], 'nova')

                            # Cloud models snapshot was invalidated by the control event!
                            snap_invalidated = await client.get(
                                f'/n/{node_id}/w/nova/snapshot?path=/api/bridge/query/models.get_state'
                            )
                            self.assertEqual(snap_invalidated.status, 204)
                    finally:
                        await event_sync.stop()
                        await host.stop()
                        await bridge.close()
                        server.snapshots.db.close()
                        server.store.db.close()


if __name__ == '__main__':
    unittest.main()
