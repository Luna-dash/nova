const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { compileTsModule } = require('./helpers/bridgeTestHarness.cjs');

function walk(node, predicate) {
  if (node == null || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap((c) => walk(c, predicate));
  return [...(predicate(node) ? [node] : []), ...walk(node.props?.children, predicate)];
}

function textOfNode(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOfNode).join('');
  if (typeof node === 'object') return textOfNode(node.props?.children);
  return '';
}

function loadExtensionsSection(storeView) {
  const noop = () => {};
  const passthrough = (name) => ({ children, ...props }) => ({ type: name, props: { ...props, children } });
  const stubIcon = () => ({ type: 'Icon' });
  const mockUi = new Proxy({
    ICON_STROKE_WIDTH: 1.75,
    Badge: passthrough('Badge'),
    Button: passthrough('Button'),
    Input: (props) => ({ type: 'Input', props }),
    Notice: passthrough('Notice'),
  }, {
    get(target, prop) { return prop in target ? target[prop] : stubIcon; },
  });

  const reactMock = {
    Component: class Component { constructor(props) { this.props = props; } },
    createElement: (type, props, ...children) => ({ type, props: { ...(props || {}), children } }),
    useState: (init) => [typeof init === 'function' ? init() : init, noop],
  };

  return compileTsModule(
    path.resolve(__dirname, '../src/components/settings/ExtensionsSection.tsx'),
    {
      react: reactMock,
      '../ui': mockUi,
      '../../bridge': {
        getBridgeClient: () => ({ call: async () => ({}), subscribe: () => noop }),
        useDomainStore: () => ({ view: storeView, status: 'ready', refreshing: false, error: null }),
      },
      '../../bridge/stores': {
        getExtensionsStore: () => ({ refresh: async () => {} }),
      },
    },
    new Map(),
  );
}

test('ExtensionsSection pure helpers format size, source badges, action mode, and rollback eligibility', () => {
  const {
    formatExtensionBytes,
    extensionSourceBadge,
    extensionActionMode,
    canRollbackExtension,
  } = loadExtensionsSection(null);

  assert.equal(formatExtensionBytes(0), '0 B');
  assert.equal(formatExtensionBytes(512), '512 B');
  assert.equal(formatExtensionBytes(2048), '2 KB');
  assert.equal(formatExtensionBytes(55 * 1024 * 1024), '55.0 MB');

  assert.deepEqual(
    extensionSourceBadge({ source: 'none', version: null, compatible: false }),
    { label: '未安装', tone: 'neutral' },
  );
  assert.deepEqual(
    extensionSourceBadge({ source: 'managed', version: '1.6.7', compatible: true }),
    { label: '托管版 v1.6.7', tone: 'success' },
  );
  assert.deepEqual(
    extensionSourceBadge({ source: 'system', version: '1.5.0', compatible: false }),
    { label: '系统 PATH v1.5.0（不兼容）', tone: 'warning' },
  );

  assert.equal(extensionActionMode({ managed_installed: false }, null), 'install');
  assert.equal(
    extensionActionMode(
      { managed_installed: true },
      { update_available: true, asset_available: true, latest_compatible_version: '1.6.7' },
    ),
    'update',
  );
  assert.equal(
    extensionActionMode(
      { managed_installed: true },
      { update_available: false, asset_available: true, latest_compatible_version: '1.6.7' },
    ),
    'up_to_date',
  );

  assert.equal(canRollbackExtension({ managed_installed: true, version: '1.6.7', rollback_version: '1.6.3' }), true);
  assert.equal(canRollbackExtension({ managed_installed: true, version: '1.6.7', rollback_version: '1.6.7' }), false);
  assert.equal(canRollbackExtension({ managed_installed: false, version: null, rollback_version: '1.6.3' }), false);
});

test('ExtensionsSection renders multiple registered extensions generically as a shared public service', () => {
  const view = {
    platform: 'win32-x64',
    total_managed_bytes: 58 * 1024 * 1024,
    extensions: [
      {
        id: 'codegraph',
        name: 'CodeGraph 代码图引擎',
        description: '离线代码图写入器',
        homepage_url: 'https://github.com/colbymchenry/codegraph',
        runtime_flag: 'enable_codegraph_plugin',
        platform: 'win32-x64',
        platform_supported: true,
        installed: true,
        managed_installed: true,
        source: 'managed',
        install_origin: 'release',
        version: '1.6.7',
        protocol_label: 'Schema v16',
        compatible: true,
        installed_at: '2026-12-16T00:00:00Z',
        managed_bytes: 58 * 1024 * 1024,
        rollback_version: '1.6.3',
        system_version: null,
        system_compatible: false,
        busy: false,
        busy_action: null,
        error: null,
      },
      {
        id: 'future-tool',
        name: 'Future Open-Source Tool',
        description: '另一个未来接入的开源扩展',
        homepage_url: 'https://github.com/example/future-tool',
        runtime_flag: null,
        platform: 'win32-x64',
        platform_supported: true,
        installed: false,
        managed_installed: false,
        source: 'none',
        install_origin: null,
        version: null,
        protocol_label: 'API v1',
        compatible: false,
        installed_at: null,
        managed_bytes: 0,
        rollback_version: null,
        system_version: null,
        system_compatible: false,
        busy: false,
        busy_action: null,
        error: null,
      },
    ],
  };

  const { ExtensionsSection } = loadExtensionsSection(view);
  const tree = ExtensionsSection({ embedded: true, runtime: { enable_codegraph_plugin: true } });
  const cards = walk(tree, (n) => Boolean(n.props?.['data-extension-card']));
  assert.deepEqual(cards.map((c) => c.props['data-extension-card']), ['codegraph', 'future-tool']);

  // CodeGraph card exposes rollback & uninstall; uninstalled future-tool card exposes install button.
  const cgText = textOfNode(cards[0]);
  assert.ok(cgText.includes('托管版 v1.6.7'));
  assert.ok(cgText.includes('回滚至 v1.6.3'));
  assert.ok(cgText.includes('卸载'));
  assert.ok(cgText.includes('导入本地包'));

  const futureText = textOfNode(cards[1]);
  assert.ok(futureText.includes('未安装'));
  assert.ok(futureText.includes('一键安装'));
  assert.ok(!futureText.includes('回滚至'));
});
