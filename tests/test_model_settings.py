"""Desktop model editing uses synthetic credentials only."""
import json
import tomllib
import pytest
from model_fixture import write_config
from nova.model.settings import read_config, save_config
from nova.model.profiles import load_model_config, ModelConfigError
from nova.model.resolve import resolve_model


def save(root, kind, values, name=None, revision=None):
    return save_config(root, dict(kind=kind, values=values, name=name,
        revision=revision or read_config(root)['revision']))


def snapshot(root):
    return {p.name: p.read_bytes() for p in root.glob('*.toml')}


@pytest.mark.parametrize('vision', [False, True])
def test_vision_boolean_save_and_resolve(tmp_path, vision):
    root = write_config(tmp_path)
    model = dict(read_config(root)['models']['models']['main'], vision=vision)
    save(root, 'model', model, 'main')
    assert read_config(root)['models']['models']['main']['vision'] is vision
    assert resolve_model(load_model_config(root)).vision is vision
    public = read_config(root)['models']
    public.setdefault('defaults', {})['vision'] = not vision
    public['models']['main'].pop('vision')
    save(root, 'models', public)
    assert resolve_model(load_model_config(root)).vision is not vision


@pytest.mark.parametrize('vision', ['yes', 'no', 'unknown', 0, 1, None])
def test_legacy_vision_save_never_writes(tmp_path, vision):
    root = write_config(tmp_path)
    model = dict(read_config(root)['models']['models']['main'], vision=vision)
    before = snapshot(root)
    with pytest.raises((ModelConfigError, ValueError, TypeError)):
        save(root, 'model', model, 'main')
    assert snapshot(root) == before


def test_channel_secret_and_conflict(tmp_path):
    root = write_config(tmp_path)
    public = read_config(root)
    assert 'synthetic-test-key' not in json.dumps(public)
    assert public['channels']['gateway']['credential_configured']
    values = dict(base_url='http://localhost:9999/v1', driver='oai_models', api_key='')
    saved = save(root, 'channel', values, 'gateway')
    assert 'synthetic-test-key' not in json.dumps(saved)
    assert tomllib.loads((root/'channels.toml').read_text())['channels']['gateway']['api_key'] == 'synthetic-test-key'
    before = snapshot(root)
    with pytest.raises(ModelConfigError, match='配置已被'):
        save(root, 'channel', values, 'gateway', public['revision'])
    assert snapshot(root) == before


def test_routing_pool_and_preserve_other_settings(tmp_path):
    root = write_config(tmp_path)
    # Use top-level insertion so an existing table cannot swallow program fields.
    path = root/'settings.toml'
    path.write_text('memory_review_enabled = false\nmemory_text_model = "note"\nmax_steps = 123\n' + path.read_text())
    save(root, 'settings', dict(selection=dict(main='main', compaction='note', text='note', image='main', approval='note'),
        context_offset=-2000, session_models=['main']))
    config = load_model_config(root)
    assert resolve_model(config, purpose='text').profile_id == 'note'
    assert resolve_model(config, purpose='image').profile_id == 'main'
    assert 'approval' not in config.selection
    assert resolve_model(config, purpose='compaction').profile_id == 'note'
    assert config.run['session_models'] == ['main']
    assert config.run['max_steps'] == 123
    assert 'memory_review_enabled' not in config.run
    assert 'memory_text_model' not in config.run
    assert config.run['context_offset'] == -2000


@pytest.mark.parametrize('kind,name,values', [
    ('delete_channel','gateway',{}), ('delete_model','main',{}),
    ('settings',None,{'session_models':['missing']}),
    ('settings',None,{'session_models':['main','main']}),
    ('settings',None,{'context_offset':1.5}),
    ('model','bad',{'channel':'missing','model_id':'x','protocol':'oai_chat','context_window':1000}),
])
def test_invalid_edit_never_writes(tmp_path, kind, name, values):
    root = write_config(tmp_path)
    before = snapshot(root)
    with pytest.raises((ModelConfigError, ValueError)):
        save(root, kind, values, name)
    assert snapshot(root) == before


def test_crud_advanced_roundtrip_and_reference_delete(tmp_path):
    root = write_config(tmp_path)
    save(root,'channel',{'base_url':'http://localhost:9000/v1','api_key':'new-test-key'},'extra')
    model = dict(channel='extra',model_id='text-model',protocol='oai_chat',context_window=64000,
                 max_tokens=1024,parameters={'stream_usage':False})
    save(root,'model',model,'text')
    public = read_config(root)
    save(root,'models',public['models'])
    assert read_config(root)['models']['models']['text'] == model
    save(root,'settings',{'selection':{'main':'main','text':'text'},'session_models':['main']})
    before = snapshot(root)
    with pytest.raises(ModelConfigError):
        save(root,'delete_model',{},'text')
    assert snapshot(root) == before
    save(root,'settings',{'selection':{'main':'main'}})
    save(root,'delete_model',{},'text')
    save(root,'delete_channel',{},'extra')
    assert 'extra' not in read_config(root)['channels']


def test_channel_vault_ref_resolution_and_migration(tmp_path):
    from nova.core.errors import ModelError
    from nova.credential_vault import CredentialVault, VaultError
    from nova.model.credentials import read_credential
    from nova.model.settings import migrate_channel_credential_to_vault

    config_dir = write_config(tmp_path / 'config')
    state_dir = tmp_path / 'state'
    vault = CredentialVault(state_dir / 'credentials.vault')
    vault.unlock('synthetic-master-pass-1234', create=True)
    try:
        public = read_config(config_dir)
        assert public['channels']['gateway']['credential_source'] == 'plaintext'
        assert public['channels']['gateway']['credential_ref'] == ''

        # Locked vault blocks migration without modifying channels.toml.
        vault.lock()
        before = snapshot(config_dir)
        with pytest.raises(VaultError) as locked_err:
            migrate_channel_credential_to_vault(config_dir, 'gateway', vault)
        assert locked_err.value.code == 'vault_locked'
        assert snapshot(config_dir) == before

        # Unlock and migrate plaintext api_key into vault.
        vault.unlock('synthetic-master-pass-1234')
        migrated = migrate_channel_credential_to_vault(config_dir, 'gateway', vault)
        ref = migrated['reference']
        assert ref == 'credential://channel_gateway/api_key'
        assert 'synthetic-test-key' not in (config_dir / 'channels.toml').read_text(encoding='utf-8')
        assert tomllib.loads((config_dir / 'channels.toml').read_text(encoding='utf-8'))['channels']['gateway']['api_key'] == ref
        assert migrated['config']['channels']['gateway']['credential_source'] == 'vault'
        assert migrated['config']['channels']['gateway']['credential_ref'] == ref
        assert 'synthetic-test-key' not in json.dumps(migrated)

        # Model config loads and resolves secret via the unlocked vault (via active vault path lookup).
        cfg = load_model_config(config_dir)
        resolved_spec = resolve_model(cfg)
        assert read_credential(resolved_spec) == 'synthetic-test-key'
        audit = vault.audit_log(limit=20)
        assert any(e['action'] == 'model_channel' and e['outcome'] == 'ok' for e in audit)
        assert any(e['action'] == 'channel_migrate' and e['outcome'] == 'ok' for e in audit)

        # Invalid credential:// syntax is rejected on save without writing.
        before_invalid = snapshot(config_dir)
        with pytest.raises(ModelConfigError):
            save(config_dir, 'channel', {'base_url': 'http://localhost:9999/v1', 'api_key': 'credential://BAD/!'}, 'gateway')
        assert snapshot(config_dir) == before_invalid

        # Locking the vault prevents model channel credential resolution with redacted authentication error.
        vault.lock()
        with pytest.raises(ModelError) as auth_err:
            read_credential(resolved_spec)
        assert auth_err.value.category == 'authentication'
        assert 'synthetic-test-key' not in str(auth_err.value)
    finally:
        vault.lock()


def test_batch_add_rename_and_cascade_delete_models(tmp_path):
    root = write_config(tmp_path)
    # Seed explicit session_models, fallback, tags, and legacy selection.approval.
    save(root, 'settings', {
        'selection': {'main': 'main', 'compaction': 'note', 'approval': 'note'},
        'fallback': {'main': ['main', 'note'], 'compaction': ['note'], 'cooldown': 300},
        'session_models': ['main', 'note'],
    })

    # 1. Batch add appends new models and automatically adds them to session_models without overwriting existing.
    saved = save(root, 'batch_add_models', {
        'models': {
            'main': {'channel': 'gateway', 'model_id': 'should-not-overwrite', 'protocol': 'oai_chat', 'context_window': 64000},
            'fresh-a': {'channel': 'gateway', 'model_id': 'fresh-a', 'protocol': 'oai_responses', 'context_window': 128000, 'vision': True},
            'fresh-b': {'channel': 'gateway', 'model_id': 'fresh-b', 'protocol': 'oai_chat', 'context_window': 128000},
        },
        'add_to_pool': True,
        'skip_existing': True,
    })
    assert saved['models']['models']['main']['model_id'] != 'should-not-overwrite'
    assert 'fresh-a' in saved['models']['models']
    assert 'fresh-b' in saved['models']['models']
    assert 'fresh-a' in saved['settings']['session_models']
    assert 'fresh-b' in saved['settings']['session_models']

    # 2. Atomic rename rewrites selection, fallback, session_models, and updates upstream model_id.
    renamed = save(root, 'rename_model', {
        'new_name': 'note-v2',
        'model': {'channel': 'gateway', 'model_id': 'note-v2-upstream', 'protocol': 'oai_chat', 'context_window': 128000},
    }, name='note')
    assert 'note' not in renamed['models']['models']
    assert renamed['models']['models']['note-v2']['model_id'] == 'note-v2-upstream'
    assert renamed['settings']['selection']['compaction'] == 'note-v2'
    assert 'approval' not in renamed['settings']['selection']
    assert renamed['settings']['fallback']['main'] == ['main', 'note-v2']
    assert 'note-v2' in renamed['settings']['session_models']
    assert 'note' not in renamed['settings']['session_models']

    # 3. Cascade delete cleans soft references and clears optional selection.compaction cleanly.
    after_del_opt = save(root, 'delete_model', {'cascade': True, 'clear_optional': True}, name='note-v2')
    assert 'note-v2' not in after_del_opt['models']['models']
    assert 'compaction' not in after_del_opt['settings']['selection']
    assert 'note-v2' not in after_del_opt['settings']['session_models']
    assert 'note-v2' not in after_del_opt['settings']['fallback']['main']

    # 4. Cascade delete refuses deleting selection.main without replace_with (leaving disk untouched).
    before = snapshot(root)
    with pytest.raises(ModelConfigError, match='默认会话模型'):
        save(root, 'delete_model', {'cascade': True}, name='main')
    assert snapshot(root) == before

    # 5. Cascade delete with replace_with atomically rebinds selection.main and deletes old main.
    after_replace = save(root, 'delete_model', {'cascade': True, 'replace_with': 'fresh-a'}, name='main')
    assert 'main' not in after_replace['models']['models']
    assert after_replace['settings']['selection']['main'] == 'fresh-a'
    assert 'fresh-a' in after_replace['settings']['session_models']


def test_cascade_delete_channel_and_idle_session_sync(tmp_path):
    import asyncio
    from types import SimpleNamespace
    from nova.desktop import DesktopBridge
    from nova.store.sqlite import Store

    config_dir = write_config(tmp_path / 'config')
    # Add a second channel + model so we can cascade-delete gateway cleanly.
    save(config_dir, 'channel', {'base_url': 'http://localhost:9100/v1', 'api_key': 'synthetic-k2'}, 'alt')
    save(config_dir, 'model', {'channel': 'alt', 'model_id': 'alt-m1', 'protocol': 'oai_chat', 'context_window': 128000}, 'alt-m1')
    save(config_dir, 'settings', {
        'selection': {'main': 'main', 'compaction': 'note'},
        'fallback': {'main': ['main', 'alt-m1'], 'compaction': [], 'cooldown': 300},
        'session_models': ['main', 'note', 'alt-m1'],
    })

    home = tmp_path / 'home'
    home.mkdir()
    store = Store(home / 'state.db')
    args = SimpleNamespace(home=home, config_dir=config_dir, approval_mode='trusted', cli_options=frozenset())
    bridge = DesktopBridge(store, args, demo=False)
    try:
        ws = tmp_path / 'ws'
        ws.mkdir()
        created = asyncio.run(bridge.handle({'op': 'create', 'workspace': str(ws), 'profile': 'main'}))
        sid = created['session']['id']

        # Edit main's upstream model_id through desktop bridge -> idle session main_model_json syncs!
        pub = read_config(config_dir)
        updated_main = dict(pub['models']['models']['main'], model_id='updated-upstream-id')
        saved = asyncio.run(bridge.handle({
            'op': 'save_model_config',
            'revision': pub['revision'],
            'kind': 'model',
            'name': 'main',
            'values': updated_main,
        }))
        assert saved['synced_sessions'] == 1
        row = json.loads(store.session_info(sid)['main_model_json'])
        assert row['spec']['model_id'] == 'updated-upstream-id'

        # Cascade-delete channel gateway while rebinding selection.main and idle session to alt-m1.
        saved2 = asyncio.run(bridge.handle({
            'op': 'save_model_config',
            'revision': saved['revision'],
            'kind': 'delete_channel',
            'name': 'gateway',
            'values': {'cascade': True, 'remove_models': True, 'replace_with': 'alt-m1'},
        }))
        assert 'gateway' not in saved2['channels']
        assert saved2['settings']['selection']['main'] == 'alt-m1'
        row2 = json.loads(store.session_info(sid)['main_model_json'])
        assert row2['profile_id'] == 'alt-m1'
        assert row2['spec']['model_id'] == 'alt-m1'
    finally:
        store.db.close()


def test_refresh_model_channel_separates_live_absent_and_supports_draft_probe(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from nova.desktop import DesktopBridge
    from nova.model.admin import catalog_for
    from nova.model.drivers import DiscoveredModel
    from nova.store.sqlite import Store

    config_dir = write_config(tmp_path / 'config')
    home = tmp_path / 'home'
    home.mkdir()
    store = Store(home / 'state.db')
    bridge = DesktopBridge(
        store,
        SimpleNamespace(home=home, config_dir=config_dir, approval_mode='trusted', cli_options=frozenset()),
        demo=False,
    )
    try:
        # Seed historical catalog with an old configured model ('main-model') and an old unconfigured ghost ('ghost-old').
        cfg = load_model_config(config_dir)
        cat = catalog_for(bridge.args)
        cat.publish('gateway', cfg.channels['gateway'], [
            DiscoveredModel(model_id='main-model', name='main-model'),
            DiscoveredModel(model_id='ghost-old', name='ghost-old'),
        ])

        # Now upstream only returns 'fresh-live' (main-model and ghost-old are gone).
        async def fake_discover_async(ch, secret, **kwargs):
            return (DiscoveredModel(model_id='fresh-live', name='fresh-live'),)

        monkeypatch.setattr('nova.model.drivers.discover_cancellable', fake_discover_async)
        res = asyncio.run(bridge.handle({
            'op': 'refresh_model_channel',
            'channel': 'gateway',
        }))
        assert res['count'] == 1
        assert [m['model_id'] for m in res['live_models']] == ['fresh-live']
        assert [m['model_id'] for m in res['discovered']] == ['fresh-live']
        # Configured models on gateway not seen upstream appear in absent_models (ghost-old is omitted).
        assert sorted(m['model_id'] for m in res['absent_models']) == ['main-model', 'note-model']

        # Draft probe works on an unsaved base_url + api_key without touching channels.toml or model_catalog.json.
        probed_urls = []

        async def fake_draft_discover(ch, secret, **kwargs):
            probed_urls.append((ch.base_url, secret))
            return (DiscoveredModel(model_id='draft-model-1', name='draft-model-1'),)

        monkeypatch.setattr('nova.model.drivers.discover_cancellable', fake_draft_discover)
        res_draft = asyncio.run(bridge.handle({
            'op': 'refresh_model_channel',
            'base_url': 'https://draft.example.com/v1',
            'api_key': 'sk-draft-test',
        }))
        assert res_draft['status'] == 'probed'
        assert probed_urls == [('https://draft.example.com/v1', 'sk-draft-test')]
        assert [m['model_id'] for m in res_draft['live_models']] == ['draft-model-1']
    finally:
        store.db.close()

