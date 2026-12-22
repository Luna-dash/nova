const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { SRC_ROOT, compileTsModule, createReactStub } = require('./helpers/bridgeTestHarness.cjs');

function loadBridgeModules() {
  const cache = new Map();
  const mocks = {
    react: createReactStub(),
    '@tauri-apps/api/core': { invoke: async () => { throw new Error('unexpected tauri invoke'); }, Channel: class {} },
    '@tauri-apps/api/event': { listen: async () => () => {} },
  };
  const transport = compileTsModule(path.join(SRC_ROOT, 'bridge/transport.ts'), mocks, cache);
  const memory = compileTsModule(path.join(SRC_ROOT, 'bridge/memoryTransport.ts'), mocks, cache);
  const index = compileTsModule(path.join(SRC_ROOT, 'bridge/index.ts'), mocks, cache);
  const stores = compileTsModule(path.join(SRC_ROOT, 'bridge/stores.ts'), mocks, cache);
  return { transport, memory, index, stores };
}

function makeModelsState(revision, defaultProfile = 'main', modelId = 'gpt-5.4') {
  return {
    revision,
    default_profile: defaultProfile,
    session_pool: [defaultProfile],
    channels: [{
      id: 'openai',
      base_url: 'https://api.openai.com/v1',
      credential_configured: true,
      credential_source: 'vault',
      credential_ref: 'credential://openai/api_key',
      profile_count: 1,
      absent_profile_count: 0,
    }],
    profiles: [{
      id: defaultProfile,
      channel: 'openai',
      model_id: modelId,
      protocol: 'oai_responses',
      vision: true,
      context_window: 200000,
      max_tokens: 16384,
      efforts: ['medium', 'high'],
      default_effort: 'medium',
      in_pool: true,
      roles: ['main'],
      catalog_status: 'live',
      usage_refs: { hard: [{ key: 'selection.main', label: '主默认模型' }], soft: [] },
      raw_extra: {},
    }],
    selection: { main: defaultProfile },
    fallbacks: {},
    tags: {},
    defaults: {},
    settings: { selection: { main: defaultProfile }, session_models: [defaultProfile] },
    synced_sessions: 1,
  };
}

test('Phase 2 stores project ModelsState to ModelSettings and auto-sync on cross-domain events without DOM broadcasts', async () => {
  const { memory, index, stores } = loadBridgeModules();
  const mem = new memory.MemoryTransport();
  let rev = 1;
  let credLocked = true;

  mem.onCall('models.get_state', async () => makeModelsState(`rev-${rev}`, rev === 1 ? 'main' : 'gpt5'));
  mem.onCall('credentials.status', async () => ({
    initialized: true,
    locked: credLocked,
    idle_seconds: 900,
    presets: ['api_key'],
    cards: [],
  }));
  mem.onCall('runtime.get_options', async () => ({
    options: { approval_mode: 'trusted', trusted_paths: [] },
    features: { workbench: true, automation: true },
    execution_settings: { context_profile: 'balanced', max_steps: 180, run_timeout: 0, tool_result_view: 'compact' },
    settings_revision: 'r1',
  }));

  index.setBridgeClientForTesting(mem);
  stores.resetDomainStoresForTesting();
  try {
    const modelsStore = stores.getModelsStore();
    const credStore = stores.getCredentialsStore();
    const runtimeStore = stores.getRuntimeStore();

    const m1 = await modelsStore.ensureLoaded();
    const c1 = await credStore.ensureLoaded();
    const r1 = await runtimeStore.ensureLoaded();
    assert.equal(m1.revision, 'rev-1');
    assert.equal(c1.locked, true);
    assert.equal(r1.execution_settings.max_steps, 180);

    const menuView = stores.modelsStateToModelSettings(m1);
    assert.equal(menuView.default_profile, 'main');
    assert.deepEqual(menuView.session_models, ['main']);
    assert.deepEqual(menuView.models[0].efforts, ['medium', 'high']);

    // Simulate backend emitting models.changed + credentials.changed after credentials.migrate_channel
    rev = 2;
    credLocked = false;
    mem.emitEvent('models', 'models.changed', { revision: 'rev-2' });
    mem.emitEvent('credentials', 'credentials.changed', { locked: false });
    await new Promise(resolve => setTimeout(resolve, 20));

    assert.equal(modelsStore.getSnapshot().view.revision, 'rev-2');
    assert.equal(modelsStore.getSnapshot().view.default_profile, 'gpt5');
    assert.equal(credStore.getSnapshot().view.locked, false);
  } finally {
    stores.resetDomainStoresForTesting();
    index.setBridgeClientForTesting(null);
  }
});

test('Phase 2 models.probe_channel supports streaming progress chunks and AbortController cancellation', async () => {
  const { transport, memory, index, stores } = loadBridgeModules();
  const mem = new memory.MemoryTransport();

  mem.onStream('models.probe_channel', async function* (_params, options) {
    yield { stage: 'connecting', message: '正在连接上游接口…', live_count: 0 };
    if (options.signal?.aborted) {
      throw new transport.NovaBridgeError({ code: 'bridge/cancelled', message: 'probe cancelled', retryable: false });
    }
    await new Promise((resolve, reject) => {
      const timer = setTimeout(resolve, 5000);
      options.signal?.addEventListener('abort', () => {
        clearTimeout(timer);
        reject(new transport.NovaBridgeError({ code: 'bridge/cancelled', message: 'probe cancelled', retryable: false }));
      });
    });
    yield { stage: 'done', message: 'done', live_count: 1, live_models: [] };
  });

  index.setBridgeClientForTesting(mem);
  stores.resetDomainStoresForTesting();
  try {
    const client = index.getBridgeClient();
    const controller = new AbortController();
    const stages = [];
    let caught = null;
    try {
      for await (const chunk of client.stream('models.probe_channel', { channel: 'openai' }, { signal: controller.signal })) {
        stages.push(chunk.stage);
        controller.abort();
      }
    } catch (err) {
      caught = err;
    }
    assert.deepEqual(stages, ['connecting']);
    assert.ok(transport.isNovaBridgeError(caught));
    assert.equal(caught.code, 'bridge/cancelled');
  } finally {
    stores.resetDomainStoresForTesting();
    index.setBridgeClientForTesting(null);
  }
});
