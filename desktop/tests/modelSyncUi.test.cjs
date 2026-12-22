const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { SRC_ROOT, compileTsModule, createReactStub } = require('./helpers/bridgeTestHarness.cjs');

function loadSyncUi() {
  const cache = new Map();
  const mocks = {
    react: createReactStub(),
    '@tauri-apps/api/core': { invoke: async () => {}, Channel: class {} },
    '@tauri-apps/api/event': { listen: async () => () => {} },
  };
  const transport = compileTsModule(path.join(SRC_ROOT, 'bridge/transport.ts'), mocks, cache);
  const memory = compileTsModule(path.join(SRC_ROOT, 'bridge/memoryTransport.ts'), mocks, cache);
  const index = compileTsModule(path.join(SRC_ROOT, 'bridge/index.ts'), mocks, cache);
  const stores = compileTsModule(path.join(SRC_ROOT, 'bridge/stores.ts'), mocks, cache);
  const ui = compileTsModule(path.join(SRC_ROOT, 'components/models/modelSyncUi.ts'), mocks, cache);
  return { transport, memory, index, stores, ui };
}

test('modelSyncUi formats sync states, overview, structured diffs, and failure diagnostics', () => {
  const { transport, ui } = loadSyncUi();

  assert.equal(ui.formatSyncStateLabel({ state: 'in_sync' }), '已与云端同步');
  assert.equal(ui.formatSyncStateLabel({ state: 'remote_newer' }), '云端有新版本');
  assert.equal(ui.formatSyncStateLabel({ state: 'diverged' }), '云端与本机存在差异');
  assert.equal(ui.formatSyncKeySourceLabel('wincred'), 'Windows 凭据管理器');
  assert.equal(ui.formatSyncKeySourceLabel('env'), '环境变量覆盖');

  const overview = ui.formatSyncOverview({
    state: 'remote_newer',
    in_sync: false,
    local_exists: true,
    remote_exists: true,
    can_upload: true,
    latency_ms: 88,
    origin: 'sv',
    remote_meta: { version: 5, device: 'studio-pc', ts: '2026-12-13T10:00:00Z' },
  });
  assert.match(overview, /云端有新版本/);
  assert.match(overview, /v5/);
  assert.match(overview, /studio-pc/);
  assert.match(overview, /88 ms/);

  const diffText = ui.formatSyncBundleDiff({
    channels_added: [{ id: 'openai', detail: 'https://api.openai.com/v1' }],
    channels_removed: [],
    channels_modified: [{ id: 'axonhub', changed_fields: ['api_key'] }],
    models_added: [{ id: 'gpt-5', channel: 'openai', model_id: 'gpt-5-preview' }],
    models_removed: [{ id: 'legacy', channel: 'axonhub', model_id: 'legacy' }],
    models_modified: [{ id: 'gpt-sol', channel: 'axonhub', model_id: 'gpt-sol', changed_fields: ['vision'] }],
    unchanged_models: 3,
    order_changed: true,
    routing_changed: ['默认用途分配 (selection)'],
  });
  assert.match(diffText, /\+ 新增渠道：openai/);
  assert.match(diffText, /~ 修改渠道：axonhub：改了 api_key/);
  assert.match(diffText, /\+ 新增模型：gpt-5 \[gpt-5-preview\]/);
  assert.match(diffText, /~ 修改模型：gpt-sol：改了 vision/);
  assert.match(diffText, /- 移除模型：legacy/);
  assert.match(diffText, /调整了模型或渠道排列顺序/);
  assert.match(diffText, /默认用途分配/);
  assert.match(diffText, /另有 3 个模型配置未变化/);

  const conflict = ui.describeSyncFailure(
    'upload',
    new transport.NovaBridgeError({
      code: 'model_sync/sync_conflict',
      message: 'conflict 412',
      retryable: false,
      details: { sync_error: 'sync_conflict', request_id: 'req-9988' },
    }),
  );
  assert.equal(conflict.title, '云端配置已被其他设备更新');
  assert.match(conflict.detail, /req-9988/);

  const readonly = ui.describeSyncFailure(
    'upload',
    new transport.NovaBridgeError({
      code: 'model_sync/sync_write_key_not_configured',
      message: 'readonly',
      retryable: false,
      details: { sync_error: 'sync_write_key_not_configured' },
    }),
  );
  assert.equal(readonly.title, '当前设备为只读模式');
  assert.equal(readonly.needsSetup, true);
});

test('getModelSyncStore auto-refreshes when model_sync events arrive on transport', async () => {
  const { memory, index, stores } = loadSyncUi();
  const mem = new memory.MemoryTransport();
  let autoResult = 'never';

  mem.onCall('model_sync.get_config', async () => ({
    sync_url: 'https://sync.example.com',
    effective_url: 'https://sync.example.com',
    env_url_override: false,
    credential_storage_supported: true,
    key_configured: true,
    key_source: 'wincred',
    key_preview: 'abcd***9999',
    write_key_configured: false,
    write_key_source: 'none',
    write_key_preview: '',
    can_upload: false,
    configured: true,
    auto_sync: {
      enabled: true,
      mode: 'notify',
      running: false,
      schedule: '每天 12:00（本机时间）',
      result: autoResult,
      message: autoResult === 'update_available' ? '发现云端新版本' : '尚未检查',
    },
  }));

  index.setBridgeClientForTesting(mem);
  stores.resetDomainStoresForTesting();
  try {
    const store = stores.getModelSyncStore();
    const initial = await store.ensureLoaded();
    assert.equal(initial.auto_sync.result, 'never');

    autoResult = 'update_available';
    mem.emitEvent('model_sync', 'auto_tick', { reason: 'auto_sync', auto_result: 'update_available' });
    await new Promise((r) => setTimeout(r, 20));
    assert.equal(store.getSnapshot().view.auto_sync.result, 'update_available');
  } finally {
    stores.resetDomainStoresForTesting();
    index.setBridgeClientForTesting(null);
  }
});
