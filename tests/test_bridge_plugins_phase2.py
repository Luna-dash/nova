"""Phase 2 end-to-end tests for models, credentials, runtime plugins, 3-TOML recovery, & streaming cancel."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nova.bridge import CancelToken, NovaError, Principal
from nova.bridge.errors import BRIDGE_ACCESS_DENIED, BRIDGE_CANCELLED, BRIDGE_INVALID_ARGS, MODELS_REVISION_CONFLICT
from nova.desktop import DesktopBridge
from nova.model.drivers import DiscoveredModel
from nova.model.settings import _TXN_FILENAME, _file_sha, read_config, recover_pending_config_txn
from nova.store.sqlite import Store


def _seed_config(cfg_dir: Path) -> None:
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / 'channels.toml').write_text(
        '[channels.axonhub]\nbase_url = "https://example.invalid/v1"\napi_key = "sk-test-secret-123"\n',
        encoding='utf-8',
    )
    (cfg_dir / 'models.toml').write_text(
        '[defaults]\ncontext_window = 128000\n\n'
        '[models.gpt-a]\nchannel = "axonhub"\nmodel_id = "gpt-a"\nprotocol = "oai_responses"\nvision = true\n\n'
        '[models.gpt-b]\nchannel = "axonhub"\nmodel_id = "gpt-b"\nprotocol = "oai_chat"\nvision = false\n',
        encoding='utf-8',
    )
    (cfg_dir / 'settings.toml').write_text(
        'session_models = ["gpt-a", "gpt-b"]\n\n[selection]\nmain = "gpt-a"\ncompaction = "gpt-b"\n',
        encoding='utf-8',
    )


class Phase2PluginsTests(unittest.IsolatedAsyncioTestCase):
    async def test_models_projection_remote_redaction_and_domain_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / 'config'
            _seed_config(cfg_dir)
            args = SimpleNamespace(home=root, config_dir=cfg_dir)
            with Store(root / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    events = []
                    bridge.event_bus.subscribe(lambda ev: events.append((ev.topic, ev.event, ev.payload)))

                    # Desktop gets full projection with roles and usage_refs
                    state = await bridge.bridge_runtime.call('models.get_state', {})
                    self.assertEqual(state['default_profile'], 'gpt-a')
                    self.assertEqual(state['channels'][0]['base_url'], 'https://example.invalid/v1')
                    self.assertEqual(state['channels'][0]['credential_source'], 'plaintext')
                    p_a = next(p for p in state['profiles'] if p['id'] == 'gpt-a')
                    self.assertIn('main', p_a['roles'])
                    self.assertTrue(any(r['key'] == 'selection.main' for r in p_a['usage_refs']['hard']))

                    # Remote surface redacts local endpoint and credential_ref
                    remote_state = await bridge.bridge_runtime.call(
                        'models.get_state',
                        {},
                        principal=Principal(surface='remote', owner='owner-1', client='novalink'),
                    )
                    self.assertEqual(remote_state['channels'][0]['base_url'], '')
                    self.assertEqual(remote_state['channels'][0]['credential_ref'], '')
                    self.assertEqual(remote_state['settings'], {})

                    # Rename model emits models + sessions.list events and updates selection
                    renamed = await bridge.bridge_runtime.call(
                        'models.rename_profile',
                        {'revision': state['revision'], 'id': 'gpt-a', 'new_name': 'gpt-alpha'},
                    )
                    self.assertEqual(renamed['default_profile'], 'gpt-alpha')
                    topics = [t for t, _, _ in events]
                    self.assertIn('models', topics)
                    self.assertIn('sessions.list', topics)
                    # Clean txn journal removed after successful multi-file write
                    self.assertFalse((cfg_dir / _TXN_FILENAME).exists())

                    # Stale revision returns structured models/revision_conflict
                    with self.assertRaises(NovaError) as ctx_err:
                        await bridge.bridge_runtime.call(
                            'models.update_routing',
                            {'revision': state['revision'], 'session_models': ['gpt-alpha']},
                        )
                    self.assertEqual(ctx_err.exception.code, MODELS_REVISION_CONFLICT)
                finally:
                    await bridge.close()

    async def test_models_probe_channel_streams_and_cancels_cleanly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / 'config'
            _seed_config(cfg_dir)
            args = SimpleNamespace(home=root, config_dir=cfg_dir)
            with Store(root / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    # 1. Successful streaming discovery emits connecting -> done
                    async def _fake_ok(_ch, _key, *, cancel_token=None, on_progress=None):
                        if on_progress:
                            await on_progress({'stage': 'connecting', 'page': 1, 'count': 0})
                        return (DiscoveredModel(model_id='gpt-a', name='GPT A'), DiscoveredModel(model_id='gpt-new', name='GPT New'))

                    with patch('nova.model.drivers.discover_cancellable', side_effect=_fake_ok):
                        chunks = []
                        async for ch in bridge.bridge_runtime.stream('models.probe_channel', {'channel': 'axonhub'}):
                            chunks.append(ch)
                    self.assertEqual([c['stage'] for c in chunks], ['connecting', 'done'])
                    self.assertEqual(chunks[-1]['count'], 2)
                    self.assertEqual(len(chunks[-1]['absent_models']), 1)
                    self.assertEqual(chunks[-1]['absent_models'][0]['model_id'], 'gpt-b')

                    # 2. Cancellable probe aborts immediately on CancelToken.cancel()
                    started = asyncio.Event()

                    async def _fake_hang(_ch, _key, *, cancel_token=None, on_progress=None):
                        if on_progress:
                            await on_progress({'stage': 'connecting', 'page': 1, 'count': 0})
                        started.set()
                        await cancel_token.wait()
                        cancel_token.raise_if_cancelled()

                    tok = CancelToken()
                    with patch('nova.model.drivers.discover_cancellable', side_effect=_fake_hang):
                        seen = []

                        async def _consume():
                            async for ch in bridge.bridge_runtime.stream(
                                'models.probe_channel', {'channel': 'axonhub'}, cancel_token=tok
                            ):
                                seen.append(ch['stage'])

                        task = asyncio.create_task(_consume())
                        await asyncio.wait_for(started.wait(), 1.0)
                        tok.cancel('user_aborted')
                        with self.assertRaises(NovaError) as ctx_err:
                            await asyncio.wait_for(task, 1.0)
                        self.assertEqual(ctx_err.exception.code, BRIDGE_CANCELLED)
                        self.assertEqual(seen, ['connecting'])
                finally:
                    await bridge.close()

    async def test_runtime_execution_settings_decoupled_and_emits_events(self):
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

                    rt = await bridge.bridge_runtime.call('runtime.get_options', {})
                    self.assertEqual(rt['execution_settings']['max_steps'], 180)

                    # Rejects model routing keys on execution settings endpoint
                    with self.assertRaises(NovaError) as ctx_err:
                        await bridge.bridge_runtime.call(
                            'runtime.update_execution_settings',
                            {'revision': rt['settings_revision'], 'values': {'selection': {'main': 'gpt-b'}}},
                        )
                    self.assertEqual(ctx_err.exception.code, BRIDGE_INVALID_ARGS)

                    # Updates max_steps and emits both runtime and models events
                    saved = await bridge.bridge_runtime.call(
                        'runtime.update_execution_settings',
                        {'revision': rt['settings_revision'], 'values': {'max_steps': 240, 'context_profile': 'extended'}},
                    )
                    self.assertEqual(saved['execution_settings']['max_steps'], 240)
                    self.assertEqual(saved['execution_settings']['context_profile'], 'extended')
                    self.assertIn(('runtime', 'updated'), events)
                    self.assertIn(('models', 'updated'), events)

                    # Credentials strictly desktop-only
                    with self.assertRaises(NovaError) as ctx_err:
                        await bridge.bridge_runtime.call(
                            'credentials.status',
                            {},
                            principal=Principal(surface='remote', owner='owner-1'),
                        )
                    self.assertEqual(ctx_err.exception.code, BRIDGE_ACCESS_DENIED)
                finally:
                    await bridge.close()

    def test_3toml_txn_recovery_rolls_forward_and_quarantines_manual_edits(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / 'config'
            _seed_config(cfg_dir)
            ch_raw = (cfg_dir / 'channels.toml').read_text(encoding='utf-8')
            m_base = (cfg_dir / 'models.toml').read_text(encoding='utf-8')
            s_base = (cfg_dir / 'settings.toml').read_text(encoding='utf-8')

            m_stage = m_base + '\n[models.gpt-alpha]\nchannel = "axonhub"\nmodel_id = "gpt-a"\nprotocol = "oai_responses"\nvision = true\n'
            s_final = s_base.replace('gpt-a', 'gpt-alpha')
            m_final = (
                '[defaults]\ncontext_window = 128000\n\n'
                '[models.gpt-alpha]\nchannel = "axonhub"\nmodel_id = "gpt-a"\nprotocol = "oai_responses"\nvision = true\n\n'
                '[models.gpt-b]\nchannel = "axonhub"\nmodel_id = "gpt-b"\nprotocol = "oai_chat"\nvision = false\n'
            )

            # Simulate crash right after writing staging models.toml & final settings.toml (before final models.toml)
            (cfg_dir / 'models.toml').write_text(m_stage, encoding='utf-8')
            (cfg_dir / 'settings.toml').write_text(s_final, encoding='utf-8')
            txn = {
                'version': 1,
                'write_order': ['settings.toml', 'models.toml'],
                'files': {
                    'channels.toml': {'base_sha256': _file_sha(ch_raw), 'final_sha256': _file_sha(ch_raw)},
                    'models.toml': {
                        'base_sha256': _file_sha(m_base),
                        'stage_sha256': _file_sha(m_stage),
                        'final_sha256': _file_sha(m_final),
                        'final_text': m_final,
                    },
                    'settings.toml': {
                        'base_sha256': _file_sha(s_base),
                        'final_sha256': _file_sha(s_final),
                        'final_text': s_final,
                    },
                },
            }
            txn_text = json.dumps(txn)
            # Security check: no channel secret ever appears in txn journal
            self.assertNotIn('sk-test-secret-123', txn_text)
            (cfg_dir / _TXN_FILENAME).write_text(txn_text, encoding='utf-8')

            recovered = recover_pending_config_txn(cfg_dir)
            self.assertTrue(recovered)
            self.assertFalse((cfg_dir / _TXN_FILENAME).exists())
            pub = read_config(cfg_dir)
            self.assertIn('gpt-alpha', pub['models']['models'])
            self.assertNotIn('gpt-a', pub['models']['models'])

            # Now simulate manual edit after crash -> journal must be quarantined, NOT overwrite user edits!
            (cfg_dir / _TXN_FILENAME).write_text(txn_text, encoding='utf-8')
            (cfg_dir / 'models.toml').write_text(m_final + '\n# user manual comment\n', encoding='utf-8')
            self.assertFalse(recover_pending_config_txn(cfg_dir))
            self.assertFalse((cfg_dir / _TXN_FILENAME).exists())
            self.assertTrue(any(p.name.startswith('.config_txn.corrupt.') for p in cfg_dir.iterdir()))
            self.assertIn('# user manual comment', (cfg_dir / 'models.toml').read_text(encoding='utf-8'))

    async def test_legacy_catalog_unknown_vision_coerced_to_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / 'config'
            _seed_config(cfg_dir)
            # Legacy model_catalog.json cached 'vision': 'unknown' / 'yes' / 'no' strings
            cat_dir = root / 'cache' / 'models'
            cat_dir.mkdir(parents=True, exist_ok=True)
            (cat_dir / 'model_catalog.json').write_text(
                json.dumps({
                    'version': 1,
                    'channels': {
                        'axonhub': {
                            'fingerprint': 'stale-fp',
                            'refreshed_at': '2026-11-06T12:25:05+00:00',
                            'models': [
                                {'model_id': 'gpt-a', 'name': 'GPT A', 'vision': 'unknown', 'last_status': 'seen'},
                                {'model_id': 'gpt-b', 'name': 'GPT B', 'vision': 'yes', 'last_status': 'seen'},
                                {'model_id': 'gpt-c', 'name': 'GPT C', 'vision': 'no', 'last_status': 'not_seen'},
                            ],
                        }
                    },
                }),
                encoding='utf-8',
            )
            args = SimpleNamespace(home=root, config_dir=cfg_dir)
            with Store(root / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    state = await bridge.bridge_runtime.call('models.get_state', {})
                    ch = next(c for c in state['channels'] if c['id'] == 'axonhub')
                    self.assertEqual(ch['catalog']['state'], 'stale')
                    by_id = {m['model_id']: m for m in ch['catalog']['live_models']}
                    self.assertIsNone(by_id['gpt-a']['vision'])
                    self.assertIs(by_id['gpt-b']['vision'], True)
                    self.assertIs(ch['catalog']['absent_models'][0]['vision'], False)
                finally:
                    await bridge.close()

    async def test_models_reorder_profiles_and_channels_sync_pool_and_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / 'config'
            _seed_config(cfg_dir)
            # Add a second channel + model so we can test both profile and channel reordering
            (cfg_dir / 'channels.toml').write_text(
                '[channels.axonhub]\nbase_url = "https://example.invalid/v1"\napi_key = "sk-a"\n\n'
                '[channels.openai]\nbase_url = "https://api.openai.com/v1"\napi_key = "sk-b"\n',
                encoding='utf-8',
            )
            (cfg_dir / 'models.toml').write_text(
                '[defaults]\ncontext_window = 128000\n\n'
                '[models.gpt-a]\nchannel = "axonhub"\nmodel_id = "gpt-a"\nprotocol = "oai_responses"\nvision = true\n\n'
                '[models.gpt-b]\nchannel = "axonhub"\nmodel_id = "gpt-b"\nprotocol = "oai_chat"\nvision = false\n\n'
                '[models.oai-1]\nchannel = "openai"\nmodel_id = "oai-1"\nprotocol = "oai_responses"\nvision = true\n',
                encoding='utf-8',
            )
            (cfg_dir / 'settings.toml').write_text(
                'session_models = ["gpt-a", "gpt-b", "oai-1"]\n\n[selection]\nmain = "gpt-a"\n',
                encoding='utf-8',
            )
            args = SimpleNamespace(home=root, config_dir=cfg_dir)
            with Store(root / 'state.db') as store:
                bridge = DesktopBridge(store, args, demo=True)
                try:
                    events = []
                    bridge.event_bus.subscribe(lambda ev: events.append((ev.topic, ev.event, ev.payload)))
                    state = await bridge.bridge_runtime.call('models.get_state', {})
                    self.assertEqual([p['id'] for p in state['profiles']], ['gpt-a', 'gpt-b', 'oai-1'])
                    self.assertEqual([c['id'] for c in state['channels']], ['axonhub', 'openai'])

                    # 1. Reorder profiles within axonhub
                    reordered = await bridge.bridge_runtime.call(
                        'models.reorder_profiles',
                        {'revision': state['revision'], 'order': ['gpt-b', 'gpt-a', 'oai-1']},
                    )
                    self.assertEqual([p['id'] for p in reordered['profiles']], ['gpt-b', 'gpt-a', 'oai-1'])
                    self.assertEqual(reordered['session_pool'], ['gpt-b', 'gpt-a', 'oai-1'])
                    self.assertTrue(any(t == 'models' and p.get('reason') == 'reorder_profiles' for t, _, p in events))
                    # Verify TOML table syntax preserved (super-table, not inline dict)
                    models_toml_text = (cfg_dir / 'models.toml').read_text(encoding='utf-8')
                    self.assertLess(models_toml_text.index('[models.gpt-b]'), models_toml_text.index('[models.gpt-a]'))

                    # 2. Invalid order (missing/unknown IDs) must be rejected cleanly
                    with self.assertRaises(NovaError) as cm:
                        await bridge.bridge_runtime.call(
                            'models.reorder_profiles',
                            {'revision': reordered['revision'], 'order': ['gpt-b', 'gpt-a']},
                        )
                    self.assertEqual(cm.exception.code, BRIDGE_INVALID_ARGS)

                    # 3. Reorder channels -> stably regroups models by new channel order and syncs session_pool
                    ch_reordered = await bridge.bridge_runtime.call(
                        'models.reorder_channels',
                        {'revision': reordered['revision'], 'order': ['openai', 'axonhub']},
                    )
                    self.assertEqual([c['id'] for c in ch_reordered['channels']], ['openai', 'axonhub'])
                    self.assertEqual([p['id'] for p in ch_reordered['profiles']], ['oai-1', 'gpt-b', 'gpt-a'])
                    self.assertEqual(ch_reordered['session_pool'], ['oai-1', 'gpt-b', 'gpt-a'])
                    self.assertTrue(any(t == 'models' and p.get('reason') == 'reorder_channels' for t, _, p in events))
                finally:
                    await bridge.close()


if __name__ == '__main__':
    unittest.main()
