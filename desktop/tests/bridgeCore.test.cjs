const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { SRC_ROOT, compileTsModule, createReactStub } = require('./helpers/bridgeTestHarness.cjs');

function loadBridgeModules() {
  const reactStub = createReactStub();
  const mocks = {
    react: reactStub,
    '@tauri-apps/api/core': { invoke: async () => ({}), Channel: class {} },
    '@tauri-apps/api/event': { listen: async () => () => {} },
  };
  const cache = new Map();
  const transport = compileTsModule(path.join(SRC_ROOT, 'bridge/transport.ts'), mocks, cache);
  const memory = compileTsModule(path.join(SRC_ROOT, 'bridge/memoryTransport.ts'), mocks, cache);
  const client = compileTsModule(path.join(SRC_ROOT, 'bridge/client.ts'), mocks, cache);
  const domainStore = compileTsModule(path.join(SRC_ROOT, 'bridge/domainStore.ts'), mocks, cache);
  const featureRegistry = compileTsModule(path.join(SRC_ROOT, 'bridge/featureRegistry.ts'), mocks, cache);
  return { ...transport, ...memory, ...client, ...domainStore, ...featureRegistry };
}

test('NovaClient injects contract timeoutMs and detects output schema drift', async () => {
  const { MemoryTransport, createNovaClient, isNovaBridgeError } = loadBridgeModules();
  const mt = new MemoryTransport();
  mt.onCall('bridge.describe', () => ({ plugins: ['bridge'], ops: {} }));
  const client = createNovaClient(mt);

  const desc = await client.call('bridge.describe', {});
  assert.deepEqual(desc.plugins, ['bridge']);
  assert.equal(mt.calls[0].options.timeoutMs, 30000);

  // Missing required key triggers bridge/output_drift.
  mt.onCall('bridge.describe', () => ({ plugins: ['bridge'] }));
  await assert.rejects(
    () => client.call('bridge.describe', {}),
    err => isNovaBridgeError(err) && err.code === 'bridge/output_drift',
  );
});

test('DomainStore supports single-flight microtask rerun, acceptView anti-stale-read, and anti-blank-screen', async () => {
  const { MemoryTransport, DomainStore } = loadBridgeModules();
  const mt = new MemoryTransport();
  let resolveFirst;
  let fetchCount = 0;

  const store = new DomainStore({
    topics: ['models'],
    transport: mt,
    getRevision: v => v.revision,
    fetchView: async () => {
      fetchCount += 1;
      if (fetchCount === 1) {
        return await new Promise(resolve => { resolveFirst = resolve; });
      }
      if (fetchCount === 2) {
        return { revision: 'rev-2', count: 2 };
      }
      throw new Error('transient network failure');
    },
  });

  // Start first fetch (slow).
  const p1 = store.refresh();
  // Concurrent refresh coalesces and queues rerun.
  const p2 = store.refresh();
  assert.equal(p1, p2);

  // While p1 is in-flight, a mutation folds a newer view via acceptView().
  store.acceptView({ revision: 'rev-write', count: 99 });
  assert.equal(store.getSnapshot().view.revision, 'rev-write');

  // Now p1 resolves with stale data — must NOT overwrite rev-write!
  resolveFirst({ revision: 'rev-1', count: 1 });
  await p1;
  // Wait microtask for queued rerun (fetchCount === 2 -> rev-2).
  await new Promise(r => setTimeout(r, 10));
  assert.equal(fetchCount, 2);
  assert.equal(store.getSnapshot().view.revision, 'rev-2');

  // Event with matching revision is deduplicated (no extra fetch).
  mt.emitEvent('models', 'updated', { revision: 'rev-2' });
  await new Promise(r => setTimeout(r, 10));
  assert.equal(fetchCount, 2);

  // Event with new revision triggers refresh; even when fetch fails, previous view stays visible!
  mt.emitEvent('models', 'updated', { revision: 'rev-3' });
  await new Promise(r => setTimeout(r, 10));
  assert.equal(fetchCount, 3);
  assert.equal(store.getSnapshot().status, 'ready');
  assert.equal(store.getSnapshot().view.revision, 'rev-2');
  assert.equal(store.getSnapshot().error.message, 'transient network failure');

  store.dispose();
});

test('DomainStore seedFromCache never overwrites live data (early, pre-load, or late) and discarded refresh clears refreshing', async () => {
  const { MemoryTransport, DomainStore } = loadBridgeModules();

  // Case 1: Cache arrives BEFORE live query finishes -> live query still wins!
  {
    const mt = new MemoryTransport();
    let resolveLive;
    const store = new DomainStore({
      topics: ['sessions.list'],
      transport: mt,
      fetchView: () => new Promise(r => { resolveLive = r; }),
    });
    const loadPromise = store.ensureLoaded();
    assert.equal(store.getSnapshot().status, 'loading');
    assert.equal(store.getSnapshot().refreshing, true);

    // Cache hydrates mid-flight: UI shows temporary cache, generation stays 0.
    assert.equal(store.seedFromCache({ sessions: [{ id: 'OLD' }] }), true);
    assert.equal(store.getSnapshot().view.sessions[0].id, 'OLD');
    assert.equal(store.getSnapshot().fromCache, true);
    assert.equal(store.getSnapshot().refreshing, true);
    assert.equal(store.getSnapshot().generation, 0);

    // Live query resolves later -> MUST overwrite temporary cache!
    resolveLive({ sessions: [{ id: 'A' }, { id: 'B' }] });
    await loadPromise;
    assert.deepEqual(store.getSnapshot().view.sessions.map(s => s.id), ['A', 'B']);
    assert.equal(store.getSnapshot().fromCache, false);
    assert.equal(store.getSnapshot().refreshing, false);
    store.dispose();
  }

  // Case 2: Cache arrives BEFORE ensureLoaded() -> ensureLoaded() STILL runs live fetch!
  {
    const mt = new MemoryTransport();
    let fetches = 0;
    const store = new DomainStore({
      topics: ['sessions.list'],
      transport: mt,
      fetchView: async () => {
        fetches += 1;
        return { sessions: [{ id: 'LIVE' }] };
      },
    });
    assert.equal(store.seedFromCache({ sessions: [{ id: 'OLD' }] }), true);
    assert.equal(store.getSnapshot().fromCache, true);

    await store.ensureLoaded();
    assert.equal(fetches, 1);
    assert.deepEqual(store.getSnapshot().view.sessions.map(s => s.id), ['LIVE']);
    assert.equal(store.getSnapshot().fromCache, false);
    store.dispose();
  }

  // Case 3: Cache arrives LATE (after live query already resolved) -> ignored!
  {
    const mt = new MemoryTransport();
    const store = new DomainStore({
      topics: ['sessions.list'],
      transport: mt,
      fetchView: async () => ({ sessions: [{ id: 'A' }, { id: 'B' }] }),
    });
    await store.ensureLoaded();
    assert.equal(store.seedFromCache({ sessions: [{ id: 'OLD' }] }), false);
    assert.deepEqual(store.getSnapshot().view.sessions.map(s => s.id), ['A', 'B']);
    assert.equal(store.getSnapshot().fromCache, false);
    store.dispose();
  }

  // Case 4: In-flight refresh discarded by acceptView MUST still clear refreshing=false!
  {
    const mt = new MemoryTransport();
    let resolveSlow;
    const store = new DomainStore({
      topics: ['models'],
      transport: mt,
      fetchView: () => new Promise(r => { resolveSlow = r; }),
    });
    const p = store.refresh();
    assert.equal(store.getSnapshot().refreshing, true);
    store.acceptView({ revision: 'mut-1' });
    resolveSlow({ revision: 'stale-0' });
    await p;
    assert.equal(store.getSnapshot().view.revision, 'mut-1');
    assert.equal(store.getSnapshot().refreshing, false);
    store.dispose();
  }
});

test('FeaturePluginRegistry filters by surface and requiredFeature and sorts by order', () => {
  const { FeaturePluginRegistry } = loadBridgeModules();
  const reg = new FeaturePluginRegistry();
  reg.register({
    id: 'workbench',
    requiredFeature: 'workbench',
    surfaces: ['desktop', 'remote'],
    navEntry: { icon: 'layers', label: '工作台', order: 20 },
  });
  reg.register({
    id: 'models',
    surfaces: ['desktop'],
    navEntry: { icon: 'cpu', label: '模型', order: 10 },
  });

  assert.deepEqual(
    reg.navEntries({ surface: 'desktop', features: { workbench: false } }).map(p => p.id),
    ['models'],
  );
  assert.deepEqual(
    reg.navEntries({ surface: 'desktop', features: { workbench: true } }).map(p => p.id),
    ['models', 'workbench'],
  );
  assert.deepEqual(
    reg.navEntries({ surface: 'remote', features: { workbench: true } }).map(p => p.id),
    ['workbench'],
  );
});
