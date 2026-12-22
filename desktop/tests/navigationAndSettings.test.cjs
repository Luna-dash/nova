const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { compileTsModule } = require('./helpers/bridgeTestHarness.cjs');

function transpileTs(relPath, mocks = {}) {
  return compileTsModule(path.resolve(__dirname, relPath), mocks, new Map());
}

function walk(node, predicate) {
  if (node == null || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap((c) => walk(c, predicate));
  return [...(predicate(node) ? [node] : []), ...walk(node.props?.children, predicate)];
}

test('computeSidebarLayoutState hides session management bar whenever a non-session view is active', () => {
  const { computeSidebarLayoutState } = transpileTs('../src/navigationModel.ts');

  const dualChat = computeSidebarLayoutState({ dualRail: true, sidebarOpen: true, sidebarWidth: 264, settingsOpen: false, toolPage: null });
  assert.equal(dualChat.nonSessionView, false);
  assert.equal(dualChat.sessionDrawerVisible, true);
  assert.equal(dualChat.showSessionList, true);
  assert.equal(dualChat.showSidebarToggle, true);
  assert.equal(dualChat.sidebarWidthPx, 316);

  for (const patch of [{ settingsOpen: true, toolPage: null }, { settingsOpen: false, toolPage: 'memories' }]) {
    const dualNon = computeSidebarLayoutState({ dualRail: true, sidebarOpen: true, sidebarWidth: 264, ...patch });
    assert.equal(dualNon.nonSessionView, true);
    assert.equal(dualNon.sessionDrawerVisible, false);
    assert.equal(dualNon.showSessionList, false);
    assert.equal(dualNon.showSidebarToggle, false);
    assert.equal(dualNon.showCollapsedNewButton, true);
    assert.equal(dualNon.sidebarWidthPx, 56);

    const floatingNon = computeSidebarLayoutState({ dualRail: false, sidebarOpen: true, sidebarWidth: 264, ...patch });
    assert.equal(floatingNon.nonSessionView, true);
    assert.equal(floatingNon.showSessionList, false);
    assert.equal(floatingNon.showSidebarTools, true);
    assert.equal(floatingNon.sidebarWidthPx, 264);
  }
});

test('IconDock and SidebarTools expose navigation and hide session toggle on non-session views', () => {
  const iconStub = () => ({ type: 'Icon' });
  const mockUi = {
    getToolIcon: () => iconStub,
    ICON_STROKE_WIDTH: 1.75,
    MessageSquare: iconStub,
    PanelLeftClose: iconStub,
    PanelLeftOpen: iconStub,
    Plus: iconStub,
    Settings: iconStub,
    ChevronDown: iconStub,
    ChevronRight: iconStub,
  };

  const reactBase = {
    Component: class Component { constructor(props) { this.props = props; } },
    createElement: (type, props, ...children) => ({ type, props: { ...(props || {}), children } }),
  };

  const { IconDock } = transpileTs('../src/components/layout/IconDock.tsx', { react: reactBase, '../ui': mockUi });
  const dockChat = IconDock({
    activeTool: null, features: { automation: true }, settingsOpen: false, sidebarOpen: true, nonSessionView: false,
    heroActive: true, onChatHome() {}, onNewSession() {}, onOpenTool() {}, onOpenSettings() {}, onToggleSidebar() {},
    settingsButtonRef: { current: null },
  });
  assert.equal(walk(dockChat, (n) => n.props?.['data-sidebar-toggle']).length, 1);
  assert.equal(walk(dockChat, (n) => n.props?.['data-new-session']).length, 0);

  const dockSettings = IconDock({
    activeTool: null, features: { automation: true }, settingsOpen: true, sidebarOpen: true, nonSessionView: true,
    heroActive: false, onChatHome() {}, onNewSession() {}, onOpenTool() {}, onOpenSettings() {}, onToggleSidebar() {},
    settingsButtonRef: { current: null },
  });
  assert.equal(walk(dockSettings, (n) => n.props?.['data-sidebar-toggle']).length, 0);
  assert.equal(walk(dockSettings, (n) => n.props?.['data-new-session']).length, 1);

  globalThis.localStorage = { getItem: () => null, setItem() {} };
  const { SidebarTools } = transpileTs('../src/components/tools/SidebarTools.tsx', {
    react: { ...reactBase, useState: (init) => [typeof init === 'function' ? init() : init, () => {}] },
    '../ui': mockUi,
  });
  const collapsedTools = SidebarTools({ current: null, onOpen() {}, features: { automation: true }, forceExpanded: false });
  assert.equal(walk(collapsedTools, (n) => n.props?.['data-nav-tool']).length, 0);
  assert.equal(walk(collapsedTools, (n) => n.props?.['data-sidebar-secondary-toggle']).length, 1);

  const nonSessionTools = SidebarTools({ current: null, onOpen() {}, features: { automation: true }, forceExpanded: true });
  assert.ok(walk(nonSessionTools, (n) => n.props?.['data-nav-tool']).length >= 6);
  assert.equal(walk(nonSessionTools, (n) => n.props?.['data-sidebar-secondary-toggle']).length, 0);
});

test('SettingsPage organizes panels into categorized GA-Hub-style tabs and switches cleanly', () => {
  let stateVal;
  let tabBtnRefs = [];
  const noop = () => {};
  const passthrough = (name) => ({ children, ...props }) => ({ type: name, props: { ...props, children } });
  const stubIcon = () => ({ type: 'Icon' });
  const mockUi = new Proxy({
    ICON_STROKE_WIDTH: 1.75,
    IconButton: (props) => ({ type: 'IconButton', props }),
    Badge: passthrough('Badge'),
    Button: passthrough('Button'),
    Notice: passthrough('Notice'),
    SegmentedControl: (props) => ({ type: 'SegmentedControl', props }),
    AgentAvatar: (props) => ({ type: 'AgentAvatar', props }),
  }, {
    get(target, prop) { return prop in target ? target[prop] : stubIcon; },
  });

  let cursor = 0;
  const states = [];
  const reactMock = {
    Component: class Component { constructor(props) { this.props = props; } },
    createElement: (type, props, ...children) => ({ type, props: { ...(props || {}), children } }),
    useState(init) {
      const idx = cursor++;
      if (!(idx in states)) states[idx] = typeof init === 'function' ? init() : init;
      return [states[idx], (v) => { states[idx] = typeof v === 'function' ? v(states[idx]) : v; stateVal = states[idx]; }];
    },
    useRef: (init) => ({ current: init }),
    useEffect: noop,
  };

  const NovaLinkMock = () => ({ type: 'NovaLinkSettings' });
  const RuntimeMock = () => ({ type: 'RuntimeSettings' });
  const StorageMock = () => ({ type: 'StorageSettings' });
  const WebSearchMock = () => ({ type: 'WebSearchSettings' });
  const ModelSyncMock = () => ({ type: 'ModelSyncSettings' });

  const { SettingsPage, SETTINGS_TABS } = transpileTs('../src/components/settings/SettingsPage.tsx', {
    react: reactMock,
    '../ui': mockUi,
    '../../theme': {
      APPEARANCE_COMBOS: [],
      useAppearance: () => [{ layout: 'floating', palette: 'porcelain', darkTone: 'espresso', surface: 'frosted', material: 'frosted', buttonStyle: 'ink', ambient: 'soft', avatarStyle: 'companion' }, noop],
    },
    '../../readingPreferences': {
      useReadingPreferences: () => ({
        prefs: { fontSize: 14, fontWeight: 400, density: 100, sansFont: 'plus-jakarta-sans', cjkFont: 'system-cjk', serifFont: 'newsreader', monoFont: 'jetbrains-mono', proseStyle: 'sans' },
        update: noop, setDensity: noop, reset: noop,
      }),
    },
    '../../fontManager': { useFontCatalog: () => ({ fonts: [], cacheBytes: 0, busyId: null, error: '', download: async () => true, remove: async () => true }) },
    './AppearancePreview': { AppearancePreview: () => ({ type: 'AppearancePreview' }) },
    './DensityControls': { DensityControls: () => ({ type: 'DensityControls' }) },
    '../models/ModelSyncSettings': { ModelSyncSettings: ModelSyncMock },
    './NovaLinkSettings': { NovaLinkSettings: NovaLinkMock },
    './RuntimeSettings': { RuntimeSettings: RuntimeMock },
    './StorageSettings': { StorageSettings: StorageMock },
    './WebSearchSettings': { WebSearchSettings: WebSearchMock },
  });

  assert.deepEqual(SETTINGS_TABS.map((t) => t.id), ['appearance', 'typography', 'runtime', 'storage', 'web-search', 'model-sync', 'remote']);

  const renderPage = (extra = {}) => {
    cursor = 0;
    return SettingsPage({ theme: 'system', onThemeChange: noop, onBack: noop, openNavigation: noop, narrow: false, navigationButton: { current: null }, ...extra });
  };

  const tree0 = renderPage();
  const navAside = walk(tree0, (n) => n.props?.['data-settings-nav'])[0];
  const scrollMain = walk(tree0, (n) => 'data-settings-scroll' in (n.props || {}))[0];
  assert.ok(navAside, 'Settings renders dedicated docked left navigation aside');
  assert.ok(scrollMain, 'Settings renders separate scrollable content main');
  assert.equal(walk(scrollMain, (n) => n.props?.role === 'tablist').length, 0, 'Navigation rail stays fixed outside scroll pane');
  const tabs = walk(navAside, (n) => n.props?.role === 'tab');
  assert.equal(tabs.length, 7);
  assert.ok(tabs[0].props.className.includes('bg-accent') && tabs[0].props.className.includes('text-on-accent'));
  assert.equal(walk(tree0, (n) => n.props?.['data-settings-card'] === 'st-card-appearance').length, 1);
  assert.equal(walk(scrollMain, (n) => n.type === 'h2').length, 0, 'Content pane omits duplicate tab heading');
  assert.deepEqual(
    walk(tree0, (n) => n.props?.['data-settings-subtopic']).map((n) => n.props['data-settings-subtopic']),
    ['preview', 'layout', 'palette', 'surface', 'avatar'],
  );
  assert.equal(walk(tree0, (n) => n.type === RuntimeMock).length, 0);
  assert.equal(walk(tree0, (n) => n.type === NovaLinkMock).length, 0);

  // Keyboard ArrowDown moves to typography, Home/End jump cleanly
  let focused = -1;
  tabBtnRefs = tabs.map((_, i) => ({ focus() { focused = i; } }));
  tabs[0].props.onKeyDown({
    key: 'ArrowDown',
    preventDefault: noop,
    currentTarget: { parentElement: { querySelectorAll: () => tabBtnRefs } },
  });
  assert.equal(stateVal, 'typography');
  assert.equal(focused, 1);

  const treeTypo = renderPage();
  assert.equal(walk(treeTypo, (n) => n.props?.['data-settings-card'] === 'st-card-typography').length, 1);
  assert.equal(walk(treeTypo, (n) => n.props?.['data-settings-card'] === 'st-card-appearance').length, 0);
  assert.deepEqual(
    walk(treeTypo, (n) => n.props?.['data-settings-subtopic']).map((n) => n.props['data-settings-subtopic']),
    ['typo-preview', 'typo-density', 'font-catalog'],
  );

  // Switch via click to remote tab -> mounts NovaLinkSettings only
  const remoteTab = walk(treeTypo, (n) => n.props?.['data-settings-tab'] === 'remote')[0];
  remoteTab.props.onClick();
  const treeRemote = renderPage();
  assert.equal(walk(treeRemote, (n) => n.type === NovaLinkMock).length, 1);
  assert.equal(walk(treeRemote, (n) => n.type === RuntimeMock).length, 0);
  assert.equal(walk(treeRemote, (n) => n.type === StorageMock).length, 0);
  assert.equal(walk(treeRemote, (n) => n.type === WebSearchMock).length, 0);

  // Switch to storage tab -> mounts StorageSettings only
  const storageTab = walk(treeRemote, (n) => n.props?.['data-settings-tab'] === 'storage')[0];
  storageTab.props.onClick();
  const treeStorage = renderPage();
  assert.equal(walk(treeStorage, (n) => n.type === StorageMock).length, 1);
  assert.equal(walk(treeStorage, (n) => n.type === NovaLinkMock).length, 0);
});
