"""Phase 3 end-to-end tests: all 16 Bridge v2 plugins, slim DesktopBridge, feature gates, push events & idempotency."""
from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nova.bridge import NovaError
from nova.bridge.errors import FEATURE_DISABLED, SESSION_DELETED, WEB_SEARCH_REVISION_CONFLICT
from nova.desktop import DesktopBridge
from nova.store.sqlite import Store


def _seed_config(cfg_dir: Path) -> None:
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / 'channels.toml').write_text(
        '[channels.axonhub]\nbase_url = "https://example.invalid/v1"\napi_key = "sk-test-secret-123"\n',
        encoding='utf-8',
    )
    (cfg_dir / 'models.toml').write_text(
        '[defaults]\ncontext_window = 128000\n\n'
        '[models.gpt-a]\nchannel = "axonhub"\nmodel_id = "gpt-a"\nprotocol = "oai_responses"\nvision = true\n',
        encoding='utf-8',
    )
    (cfg_dir / 'settings.toml').write_text(
        'session_models = ["gpt-a"]\n\n[selection]\nmain = "gpt-a"\n',
        encoding='utf-8',
    )


class Phase3PluginsTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_16_plugins_registered_and_desktop_handlers_removed(self):
        repo_root = Path(__file__).resolve().parents[1]
        self.assertFalse(
            (repo_root / 'src' / 'nova' / 'desktop_handlers').exists(),
            'Legacy src/nova/desktop_handlers directory must be removed in Phase 3',
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / 'config'
            _seed_config(cfg_dir)
            args = SimpleNamespace(home=root, config_dir=cfg_dir)
            with Store(root / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    desc = await bridge.bridge_runtime.call('bridge.describe', {})
                    expected_plugins = {
                        'bridge',
                        'models',
                        'model_sync',
                        'credentials',
                        'runtime',
                        'fonts',
                        'extensions',
                        'web_search',
                        'subagent_scenarios',
                        'memory',
                        'projects',
                        'codegraph',
                        'automation',
                        'workbench',
                        'novalink',
                        'sessions',
                        'storage',
                    }
                    self.assertEqual(set(desc['plugins']), expected_plugins)
                    self.assertGreaterEqual(len(desc['ops']), 115)
                    for op in (
                        'sessions.list',
                        'sessions.create',
                        'sessions.send',
                        'fonts.catalog',
                        'extensions.list',
                        'web_search.get_config',
                        'subagent_scenarios.get_state',
                        'memory.list',
                        'projects.list',
                        'codegraph.status',
                        'automation.list',
                        'workbench.state',
                        'novalink.command',
                    ):
                        self.assertIn(op, desc['ops'])
                finally:
                    await bridge.close()

    async def test_sessions_lifecycle_idempotency_and_domain_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / 'data'
            cfg_dir = data_dir / 'config'
            ws = root / 'work'
            ws.mkdir()
            _seed_config(cfg_dir)
            args = SimpleNamespace(home=data_dir, config_dir=cfg_dir)
            with Store(data_dir / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    events = []
                    bridge.event_bus.subscribe(lambda ev: events.append((ev.topic, ev.event, ev.payload)))

                    # 1. Idempotent sessions.create stores durable receipt and replays without duplicate session.
                    created = await bridge.bridge_runtime.call(
                        'sessions.create',
                        {'workspace': str(ws)},
                        idempotency_key='idem-create-1',
                    )
                    sid = created['session']['id']
                    replayed = await bridge.bridge_runtime.call(
                        'sessions.create',
                        {'workspace': str(ws)},
                        idempotency_key='idem-create-1',
                    )
                    self.assertEqual(replayed['session']['id'], sid)

                    receipt = await bridge.bridge_runtime.call(
                        'bridge.receipt',
                        {'idempotency_key': 'idem-create-1'},
                    )
                    self.assertTrue(receipt['found'])
                    self.assertEqual(receipt['result']['session']['id'], sid)

                    # 2. Rename emits sessions.list and session.<sid> events.
                    events.clear()
                    renamed = await bridge.bridge_runtime.call(
                        'sessions.rename',
                        {'session': sid, 'title': 'Phase 3 Session'},
                    )
                    self.assertEqual(renamed['session']['title'], 'Phase 3 Session')
                    topics = {t for t, _, _ in events}
                    self.assertIn('sessions.list', topics)
                    self.assertIn(f'session.{sid}', topics)

                    # 3. Delete removes session and subsequent snapshot returns structured session/deleted.
                    events.clear()
                    deleted = await bridge.bridge_runtime.call('sessions.delete', {'session': sid})
                    self.assertTrue(deleted['deleted'])
                    self.assertIn('sessions.list', {t for t, _, _ in events})
                    with self.assertRaises(NovaError) as err_ctx:
                        await bridge.bridge_runtime.call('sessions.snapshot', {'session': sid})
                    self.assertEqual(err_ctx.exception.code, SESSION_DELETED)
                finally:
                    await bridge.close()

    async def test_fonts_web_search_scenarios_memory_and_remote_status_plugins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / 'config'
            _seed_config(cfg_dir)
            args = SimpleNamespace(home=root, config_dir=cfg_dir)
            with Store(root / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    events = []
                    bridge.event_bus.subscribe(lambda ev: events.append((ev.topic, ev.event)))

                    # Fonts catalog query
                    fonts = await bridge.bridge_runtime.call('fonts.catalog', {})
                    self.assertIsInstance(fonts['fonts'], list)
                    self.assertGreater(len(fonts['fonts']), 0)

                    # Web search get + save emits web_search event
                    ws_cfg = await bridge.bridge_runtime.call('web_search.get_config', {})
                    self.assertIn('search_order', ws_cfg)
                    saved_ws = await bridge.bridge_runtime.call(
                        'web_search.save_config',
                        {'config': {**ws_cfg, 'proxy': 'direct'}},
                    )
                    self.assertEqual(saved_ws['proxy'], 'direct')
                    self.assertIn(('web_search', 'updated'), events)

                    # Subagent scenarios get + save + reset emits subagent_scenarios event
                    sc_state = await bridge.bridge_runtime.call('subagent_scenarios.get_state', {})
                    self.assertGreater(len(sc_state['scenarios']), 0)
                    sc_reset = await bridge.bridge_runtime.call('subagent_scenarios.reset', {})
                    self.assertFalse(sc_reset['customized'])
                    self.assertIn(('subagent_scenarios', 'updated'), events)

                    # Memory create -> list -> archive -> restore emits memory events
                    created_mem = await bridge.bridge_runtime.call(
                        'memory.save',
                        {
                            'action': 'create',
                            'kind': 'fact',
                            'scope': 'global',
                            'title': 'Phase 3 Bridge Architecture',
                            'summary': 'All domains run on NOVA Bridge v2 plugins',
                            'body': 'Verified in automated Phase 3 tests.',
                            'basis': 'verified',
                        },
                    )
                    mem_id = created_mem['entry']['id']
                    mem_sha = created_mem['entry']['sha256']
                    listed = await bridge.bridge_runtime.call('memory.list', {'query': 'Bridge Architecture'})
                    self.assertTrue(any(e['id'] == mem_id for e in listed['entries']))
                    await bridge.bridge_runtime.call(
                        'memory.archive',
                        {'id': mem_id, 'expected_sha256': mem_sha, 'reason': 'test'},
                    )
                    archived_detail = await bridge.bridge_runtime.call('memory.get', {'id': mem_id})
                    restored = await bridge.bridge_runtime.call(
                        'memory.restore',
                        {'id': mem_id, 'expected_sha256': archived_detail['entry']['sha256']},
                    )
                    self.assertFalse(restored['entry']['archived'])
                    self.assertIn(('memory', 'updated'), events)

                    # NovaLink status command returns typed status without polling
                    nl_status = await bridge.bridge_runtime.call('novalink.command', {'action': 'status'})
                    self.assertIn('state', nl_status)
                finally:
                    await bridge.close()

    async def test_feature_gates_and_ungated_codegraph_push_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / 'data'
            cfg_dir = data_dir / 'config'
            ws = root / 'project-ws'
            ws.mkdir()
            _seed_config(cfg_dir)
            args = SimpleNamespace(
                home=data_dir,
                config_dir=cfg_dir,
                enable_projects=False,
                enable_automation=False,
                enable_workbench=False,
            )
            with Store(data_dir / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    events = []
                    bridge.event_bus.subscribe(lambda ev: events.append((ev.topic, ev.event)))
                    created = await bridge.bridge_runtime.call('sessions.create', {'workspace': str(ws)})
                    sid = created['session']['id']

                    # Feature-gated domains return BRIDGE_FEATURE_DISABLED when flags are off
                    for op, payload in (
                        ('projects.list', {'session': sid}),
                        ('automation.list', {}),
                        ('workbench.state', {}),
                    ):
                        with self.assertRaises(NovaError) as err_ctx:
                            await bridge.bridge_runtime.call(op, payload)
                        self.assertEqual(err_ctx.exception.code, FEATURE_DISABLED)

                    # CodeGraph global plugin is off by default: status is None, mutations fail with FEATURE_DISABLED.
                    self.assertIsNone(bridge.codegraph)
                    self.assertFalse(bridge.features()['codegraph'])
                    cg_off = await bridge.bridge_runtime.call('codegraph.status', {'session': sid})
                    self.assertIsNone(cg_off['status'])
                    for op, payload in (
                        ('codegraph.set_enabled', {'session': sid, 'enabled': False}),
                        ('codegraph.refresh', {'session': sid}),
                    ):
                        with self.assertRaises(NovaError) as err_ctx:
                            await bridge.bridge_runtime.call(op, payload)
                        self.assertEqual(err_ctx.exception.code, FEATURE_DISABLED)

                    # Hot-enabling CodeGraph plugin works independently of enable_projects and wires host sync & events.
                    await bridge.bridge_runtime.call(
                        'runtime.update_options', {'options': {'enable_codegraph_plugin': True}}
                    )
                    self.assertIsNotNone(bridge.codegraph)
                    self.assertTrue(bridge.features()['codegraph'])
                    cg_status = await bridge.bridge_runtime.call('codegraph.status', {'session': sid})
                    self.assertEqual(cg_status['status']['state'], 'off')
                    self.assertEqual(cg_status['status']['eligibility']['tier'], 'non_code')
                    self.assertFalse(cg_status['status']['eligibility']['allowed'])
                    await bridge.bridge_runtime.call('codegraph.set_enabled', {'session': sid, 'enabled': False})
                    self.assertTrue(any(topic == 'codegraph' for topic, _ in events))

                    # Hot-disabling tears down ProjectCodeGraph cleanly; re-enabling reattaches push listener.
                    await bridge.bridge_runtime.call(
                        'runtime.update_options', {'options': {'enable_codegraph_plugin': False}}
                    )
                    self.assertIsNone(bridge.codegraph)
                    events.clear()
                    await bridge.bridge_runtime.call(
                        'runtime.update_options', {'options': {'enable_codegraph_plugin': True}}
                    )
                    self.assertIsNotNone(bridge.codegraph)
                    # Verify ExecutionHost completion invokes notify_run_finished on the active ProjectCodeGraph.
                    with patch.object(bridge.codegraph, 'notify_run_finished') as spy_notify:
                        bridge.host._notify(sid)
                        spy_notify.assert_called_once_with(sid)
                    events.clear()
                    await bridge.bridge_runtime.call('codegraph.set_enabled', {'session': sid, 'enabled': False})
                    self.assertTrue(any(topic == 'codegraph' for topic, _ in events))
                finally:
                    await bridge.close()

    async def test_execution_host_settle_notifies_without_polling(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / 'data'
            cfg_dir = data_dir / 'config'
            _seed_config(cfg_dir)
            args = SimpleNamespace(home=data_dir, config_dir=cfg_dir)
            with Store(data_dir / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    settled = asyncio.Event()
                    seen_sessions: list[str] = []
                    unsub = bridge.host.subscribe(lambda sid: (seen_sessions.append(sid), settled.set()))
                    try:
                        class _StubController:
                            session = 'sess-notify-test'
                            context_manager = None
                            model = None

                            async def drain(self, _input_id=None):
                                return None

                        bridge.host.register(_StubController())
                        await bridge.host.start('sess-notify-test')
                        await asyncio.wait_for(settled.wait(), timeout=2.0)
                        self.assertEqual(seen_sessions, ['sess-notify-test'])
                    finally:
                        unsub()
                finally:
                    await bridge.close()

    async def test_web_search_get_config_serializes_behind_save_and_rejects_stale_revision(self):
        import threading
        from nova.tools import web_research as wr

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / 'config'
            _seed_config(cfg_dir)
            args = SimpleNamespace(home=root, config_dir=cfg_dir)
            with Store(root / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    initial = await bridge.bridge_runtime.call('web_search.get_config', {})
                    rev0 = initial['revision']
                    self.assertTrue(rev0)

                    entered = threading.Event()
                    release = threading.Event()
                    real_save = wr.save_web_search_config

                    def gated_save(cdir, payload, *, expected_revision=None):
                        entered.set()
                        release.wait(timeout=3.0)
                        return real_save(cdir, payload, expected_revision=expected_revision)

                    with patch('nova.tools.web_research.save_web_search_config', side_effect=gated_save):
                        save_task = asyncio.create_task(
                            bridge.bridge_runtime.call(
                                'web_search.save_config',
                                {'config': {**initial, 'proxy': 'http://127.0.0.1:18001'}, 'revision': rev0},
                            )
                        )
                        await asyncio.to_thread(entered.wait, 2.0)
                        get_task = asyncio.create_task(
                            bridge.bridge_runtime.call('web_search.get_config', {})
                        )
                        await asyncio.sleep(0.05)
                        # get_config must wait behind the in-flight save_config mutation lock.
                        self.assertFalse(get_task.done())
                        release.set()
                        saved, reread = await asyncio.gather(save_task, get_task)

                    self.assertEqual(saved['proxy'], 'http://127.0.0.1:18001')
                    self.assertEqual(reread['proxy'], 'http://127.0.0.1:18001')
                    self.assertEqual(reread['revision'], saved['revision'])
                    self.assertNotEqual(saved['revision'], rev0)

                    # Re-submitting against stale rev0 must fail with structured 409 conflict and preserve disk.
                    with self.assertRaises(NovaError) as conflict:
                        await bridge.bridge_runtime.call(
                            'web_search.save_config',
                            {'config': {**initial, 'enabled': False, 'proxy': ''}, 'revision': rev0},
                        )
                    self.assertEqual(conflict.exception.code, WEB_SEARCH_REVISION_CONFLICT)
                    self.assertTrue(conflict.exception.retryable)
                    self.assertEqual(conflict.exception.resolved_http_status(), 409)

                    final_view = await bridge.bridge_runtime.call('web_search.get_config', {})
                    self.assertEqual(final_view['proxy'], 'http://127.0.0.1:18001')
                    self.assertEqual(final_view['revision'], saved['revision'])
                finally:
                    await bridge.close()


if __name__ == '__main__':
    unittest.main()
