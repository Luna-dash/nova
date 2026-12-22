/** Phase 3 frontend verification: FeaturePluginRegistry shell, PluginErrorBoundary, push stores, and zero-legacy invariants. */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { SRC_ROOT, compileTsModule, createReactStub } = require('./helpers/bridgeTestHarness.cjs');

function walkFiles(dir, exts, out = []) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      walkFiles(full, exts, out);
    } else if (exts.some(ext => entry.name.endsWith(ext))) {
      out.push(full);
    }
  }
  return out;
}

function loadPhase3Modules() {
  const reactStub = {
    ...createReactStub(),
    createElement: (type, props, ...children) => ({ type, props: { ...(props || {}), children } }),
  };
  const mocks = {
    react: reactStub,
    '@tauri-apps/api/core': { invoke: async () => ({}), Channel: class {} },
    '@tauri-apps/api/event': { listen: async () => () => {} },
    '@tauri-apps/api/webview': { getCurrentWebview: () => ({ onDragDropEvent: async () => () => {} }) },
  };
  const cache = new Map();
  const bridge = compileTsModule(path.join(SRC_ROOT, 'bridge/index.ts'), mocks, cache);
  const stores = compileTsModule(path.join(SRC_ROOT, 'bridge/stores.ts'), mocks, cache);
  const registry = compileTsModule(path.join(SRC_ROOT, 'bridge/featureRegistry.ts'), mocks, cache);
  const catalog = compileTsModule(path.join(SRC_ROOT, 'plugins/catalog.ts'), mocks, cache);
  const slash = compileTsModule(path.join(SRC_ROOT, 'slashCommands.ts'), mocks, cache);
  return { ...bridge, ...stores, ...registry, ...catalog, ...slash };
}

test('Builtin FeaturePluginRegistry drives nav entries, settings tabs, surface gating, and slash commands', () => {
  const { getBuiltinFeatureRegistry, resolveCommands } = loadPhase3Modules();
  const reg = getBuiltinFeatureRegistry();

  const defaultDesktopNav = reg.navEntries({ surface: 'desktop', features: {} }).map(p => p.id);
  assert.deepEqual(defaultDesktopNav, ['memories', 'personas', 'usage', 'capabilities', 'credentials', 'discover']);

  const fullDesktopNav = reg.navEntries({ surface: 'desktop', features: { workbench: true, automation: true } }).map(p => p.id);
  assert.deepEqual(fullDesktopNav, ['workbench', 'cron', 'memories', 'personas', 'usage', 'capabilities', 'credentials', 'discover']);

  const remoteNav = reg.navEntries({ surface: 'remote', features: { workbench: true, automation: true } }).map(p => p.id);
  assert.deepEqual(remoteNav, ['workbench', 'memories', 'personas', 'usage']);

  const desktopTabs = reg.settingsTabs({ surface: 'desktop' }).map(p => p.settingsTab.id);
  assert.deepEqual(desktopTabs, ['appearance', 'typography', 'runtime', 'storage', 'web-search', 'model-sync', 'remote']);

  const remoteTabs = reg.settingsTabs({ surface: 'remote' }).map(p => p.settingsTab.id);
  assert.deepEqual(remoteTabs, ['appearance', 'typography']);

  const pluginSlashNames = reg.slashCommands({ surface: 'desktop' }).map(c => c.name);
  assert.deepEqual(pluginSlashNames, ['memories', 'memory-tidy', 'usage']);

  const allCommands = resolveCommands([
    ...reg.slashCommands({ surface: 'desktop' }),
    { name: 'custom-plugin-cmd', title: '自定义插件', description: '由插件注入', keywords: ['plugin'] },
  ]).map(c => c.name);
  for (const name of ['new', 'compact', 'stop', 'memories', 'memory-tidy', 'usage', 'rename', 'custom-plugin-cmd']) {
    assert.ok(allCommands.includes(name), `missing slash command ${name}`);
  }
});

test('PluginErrorBoundary isolates plugin failures inline and supports retry reset', () => {
  const { PluginErrorBoundary } = loadPhase3Modules();
  const child = { type: 'div', props: { children: 'healthy plugin' } };
  const boundary = new PluginErrorBoundary({ pluginId: 'cron', children: child });
  assert.equal(boundary.render(), child);

  const errState = PluginErrorBoundary.getDerivedStateFromError(new Error('panel exploded'));
  assert.equal(errState.error.message, 'panel exploded');

  boundary.state = errState;
  let resetTo = null;
  boundary.setState = next => { resetTo = next; boundary.state = { ...boundary.state, ...next }; };
  const fallback = boundary.render();
  assert.equal(fallback.props['data-plugin-error'], 'cron');
  assert.equal(fallback.props.role, 'alert');

  const retryBtn = fallback.props.children.find(n => n && n.type === 'button');
  assert.ok(retryBtn, 'fallback must expose an inline retry button');
  retryBtn.props.onClick();
  assert.deepEqual(resetTo, { error: null });
  assert.equal(boundary.render(), child);
});

test('Phase 3 domain stores (automation, novalink) update reactively on push events with zero polling', async () => {
  const {
    MemoryTransport,
    setBridgeClientForTesting,
    resetDomainStoresForTesting,
    getAutomationStore,
    getNovaLinkStore,
  } = loadPhase3Modules();

  const mt = new MemoryTransport();
  let autoCount = 0;
  let nlState = 'disconnected';

  mt.onCall('automation.list', () => {
    autoCount += 1;
    return { tasks: [], instances: [], error: `v${autoCount}` };
  });
  mt.onCall('novalink.command', () => ({
    enabled: true,
    state: nlState,
    portal: null,
    code: null,
    device: null,
    paired: false,
    workloads: [],
    capabilities: [],
    auto_connect: false,
    error: null,
  }));

  setBridgeClientForTesting(mt);
  resetDomainStoresForTesting();

  try {
    const autoStore = getAutomationStore();
    const nlStore = getNovaLinkStore();

    await autoStore.refresh();
    await nlStore.refresh();
    assert.equal(autoStore.getSnapshot().view.error, 'v1');
    assert.equal(nlStore.getSnapshot().view.state, 'disconnected');

    // Push events trigger automatic refresh without timers.
    nlState = 'connected';
    mt.emitEvent('automation', 'updated', { reason: 'tick' });
    mt.emitEvent('novalink', 'status_changed', { state: 'connected' });
    await new Promise(r => setTimeout(r, 20));

    assert.equal(autoStore.getSnapshot().view.error, 'v2');
    assert.equal(nlStore.getSnapshot().view.state, 'connected');
  } finally {
    resetDomainStoresForTesting();
    setBridgeClientForTesting(null);
  }
});

test('Phase 3 source-level invariants: zero legacy api(), zero nova-events, zero Rust bridge shim, zero business polling', () => {
  const tsFiles = walkFiles(SRC_ROOT, ['.ts', '.tsx']);
  const rustRoot = path.resolve(SRC_ROOT, '../src-tauri/src');
  const rsFiles = walkFiles(rustRoot, ['.rs']);

  const apiCallRe = /\bapi\s*(?:<[^>]+>)?\s*\(/;
  const legacyEventRe = /nova-events/;
  const legacyInvokeRe = /invoke\s*(?:<[^>]+>)?\s*\(\s*['"]bridge['"]/;
  const setIntervalRe = /\bsetInterval\s*\(/;

  for (const file of tsFiles) {
    const rel = path.relative(SRC_ROOT, file).replace(/\\/g, '/');
    const src = fs.readFileSync(file, 'utf8');
    assert.equal(apiCallRe.test(src), false, `Forbidden legacy api() call in ${rel}`);
    assert.equal(legacyEventRe.test(src), false, `Forbidden legacy nova-events listener in ${rel}`);
    assert.equal(legacyInvokeRe.test(src), false, `Forbidden legacy invoke('bridge') in ${rel}`);
    if (setIntervalRe.test(src)) {
      assert.equal(
        rel,
        'components/timeline/MessageTime.tsx',
        `Business setInterval polling forbidden outside MessageTime clock tick (found in ${rel})`,
      );
    }
  }

  for (const file of rsFiles) {
    const rel = path.relative(rustRoot, file).replace(/\\/g, '/');
    const src = fs.readFileSync(file, 'utf8');
    assert.equal(legacyEventRe.test(src), false, `Forbidden legacy nova-events dual-emit in Rust ${rel}`);
    assert.equal(/\basync fn bridge\s*\(/.test(src), false, `Forbidden legacy bridge command in Rust ${rel}`);
  }
});

test('Transport contract: every TS invoke() command matches Rust tauri::generate_handler! and devBridgePlugin stays aligned', () => {
  const tsFiles = walkFiles(SRC_ROOT, ['.ts', '.tsx']);
  const invokeCmdRe = /\binvoke\s*(?:<[^>]+>)?\s*\(\s*['"]([a-zA-Z0-9_:-]+)['"]/g;
  const tsCommands = new Set();
  for (const file of tsFiles) {
    const src = fs.readFileSync(file, 'utf8');
    for (const match of src.matchAll(invokeCmdRe)) {
      tsCommands.add(match[1]);
    }
  }

  const mainRs = fs.readFileSync(path.resolve(SRC_ROOT, '../src-tauri/src/main.rs'), 'utf8');
  const handlerBlock = mainRs.match(/tauri::generate_handler!\s*\[([\s\S]*?)\]/);
  assert.ok(handlerBlock, 'Expected tauri::generate_handler![...] in main.rs');
  const rustCommands = new Set(
    handlerBlock[1]
      .split(',')
      .map(s => s.replace(/\/\/.*$/gm, '').trim())
      .filter(Boolean)
      .map(s => s.split('::').pop()),
  );

  assert.deepEqual(
    [...tsCommands].sort(),
    [...rustCommands].sort(),
    'TS invoke() commands and Rust tauri::generate_handler! commands drifted out of sync',
  );

  // Verify devBridgePlugin routes and nova-bridge-2 wire frame kinds stay aligned with DevHttpBridgeTransport.
  const devPluginSrc = fs.readFileSync(path.resolve(SRC_ROOT, '../devBridgePlugin.ts'), 'utf8');
  for (const route of ['/hello', '/events', '/call', '/stream', '/cancel']) {
    assert.ok(devPluginSrc.includes(`'${route}'`), `devBridgePlugin.ts missing route ${route}`);
  }
  assert.equal(
    /kind:\s*['"]stream['"]/.test(devPluginSrc),
    false,
    'nova-bridge-2 streaming ops must send kind: "req" (matching main.rs and bridge/protocol.py)',
  );
});
