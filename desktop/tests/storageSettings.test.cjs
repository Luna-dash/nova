const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { compileTsModule } = require('./helpers/bridgeTestHarness.cjs');

function loadStorageSettings(mocks = {}) {
  return compileTsModule(path.resolve(__dirname, '../src/components/settings/StorageSettings.tsx'), mocks, new Map());
}

test('formatStorageBytes and computeStorageSegments scale accurately', () => {
  const reactStub = {
    createElement: (type, props, ...children) => ({ type, props: { ...(props || {}), children } }),
    useState: (init) => [typeof init === 'function' ? init() : init, () => {}],
    useEffect: () => {},
  };
  const uiStub = new Proxy({ ICON_STROKE_WIDTH: 1.75 }, {
    get(target, prop) { return prop in target ? target[prop] : () => ({ type: String(prop) }); },
  });
  const { formatStorageBytes, computeStorageSegments } = loadStorageSettings({
    react: reactStub,
    '../../bridge': { getBridgeClient: () => ({ call: async () => ({}) }), useDomainStore: () => ({ view: null, error: null }) },
    '../../bridge/stores': { getStorageStore: () => ({ refresh: async () => ({}) }) },
    '../ui': uiStub,
  });

  assert.equal(formatStorageBytes(0), '0 B');
  assert.equal(formatStorageBytes(512), '512 B');
  assert.equal(formatStorageBytes(2048), '2.0 KB');
  assert.equal(formatStorageBytes(5 * 1024 * 1024), '5.00 MB');
  assert.equal(formatStorageBytes(2 * 1024 * 1024 * 1024), '2.00 GB');

  const segs = computeStorageSegments({
    db_bytes: 600,
    wal_bytes: 100,
    free_page_bytes: 0,
    auto_vacuum_mode: 2,
    l4_bytes: 200,
    blob_bytes: 50,
    checkpoint_bytes: 100,
    attachment_bytes: 0,
    tasks_bytes: 0,
    managed_state_bytes: 1000,
    active_sessions_count: 1,
    warm_sessions_count: 0,
    pinned_sessions_count: 0,
    trash_sessions_count: 0,
    trash_estimated_bytes: 0,
    cold_archives_count: 0,
    cold_archives_bytes: 0,
    usage_rollups_count: 0,
    evals_runs_count: 0,
    evals_bytes: 0,
  });
  assert.equal(segs.length, 4);
  assert.equal(segs[0].bytes, 700);
  assert.equal(Math.round(segs[0].percent), 70);
  assert.equal(segs[3].percent, 0);
});
