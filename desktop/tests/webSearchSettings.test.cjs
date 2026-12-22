const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');

function compileModule(apiImpl) {
  let active = null;
  const filename = path.resolve(__dirname, '../src/components/settings/WebSearchSettings.tsx');
  const mod = new Module(filename, module);
  mod.paths = Module._nodeModulePaths(path.dirname(filename));
  const original = mod.require.bind(mod);
  const mockUI = {
    Badge: ({ children }) => ({ type: 'Badge', props: { children } }),
    Button: (props) => ({ type: 'Button', props }),
    Card: ({ children }) => ({ type: 'Card', props: { children } }),
    Notice: ({ children }) => ({ type: 'Notice', props: { children } }),
  };
  mod.require = (id) => {
    if (id === 'react') {
      return {
        useState(initial) {
          const inst = active;
          const index = inst.cursor++;
          if (!(index in inst.values)) {
            inst.values[index] = typeof initial === 'function' ? initial() : initial;
          }
          return [inst.values[index], (value) => {
            inst.values[index] = typeof value === 'function' ? value(inst.values[index]) : value;
          }];
        },
        useEffect(effect, deps) {
          const inst = active;
          const index = inst.cursor++;
          const prev = inst.effectDeps[index];
          const changed = !prev || !deps || deps.length !== prev.length || deps.some((d, i) => !Object.is(d, prev[i]));
          if (changed) {
            inst.effectDeps[index] = deps;
            inst.effects.push({ index, effect });
          }
        },
      };
    }
    if (id === '../../bridge') return { getBridgeClient: () => ({ call: apiImpl }) };
    if (id === '../../bridge/stores') return { getWebSearchStore: () => ({ acceptView() {} }) };
    if (id === '../ui') return mockUI;
    return original(id);
  };
  mod._compile(
    ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
    }).outputText,
    filename,
  );

  function mount(props = {}) {
    const inst = { values: [], cursor: 0, effects: [], effectDeps: [], cleanups: [] };
    return {
      ui: mockUI,
      render() {
        active = inst;
        inst.cursor = 0;
        inst.effects = [];
        const tree = mod.exports.WebSearchSettings(props);
        const pending = inst.effects.slice();
        inst.effects = [];
        pending.forEach(({ index, effect }) => {
          if (typeof inst.cleanups[index] === 'function') inst.cleanups[index]();
          inst.cleanups[index] = effect();
        });
        return tree;
      },
      unmount() {
        inst.cleanups.forEach((fn) => { if (typeof fn === 'function') fn(); });
        inst.cleanups = [];
      },
    };
  }

  return {
    ui: mockUI,
    mount,
    reset: () => mod.exports.resetWebSearchSettingsStateForTesting(),
  };
}

function harness(apiImpl) {
  return compileModule(apiImpl).mount();
}

function walk(node, predicate) {
  if (node == null || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap((c) => walk(c, predicate));
  return [...(predicate(node) ? [node] : []), ...walk(node.props?.children, predicate)];
}

function textOfTree(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOfTree).join(' ');
  return textOfTree(node.props?.children);
}

const flush = () => new Promise((resolve) => setImmediate(resolve));

function sampleConfig(overrides = {}) {
  return {
    enabled: true,
    proxy: '',
    proxy_has_auth: false,
    revision: 'rev-1',
    search_order: ['tavily', 'tinyfish', 'firecrawl', 'ddg'],
    fetch_order: ['direct_http', 'tavily', 'tinyfish', 'firecrawl'],
    map_order: ['firecrawl', 'tavily'],
    allow_firecrawl_fallback: true,
    tavily: {
      enabled: true,
      search_depth: 'basic',
      has_key: true,
      key_masked: 'tvly...1234',
      configured_count: 2,
      active_count: 2,
      accounts: [
        { id: 'env-acc', label: '环境号', enabled: true, has_key: true, key_source: 'env', key_masked: 'env-...9999', api_base: 'https://api.tavily.com' },
        { id: 'file-acc', label: '文件号', enabled: true, has_key: true, key_source: 'file', key_masked: 'tvly...1234', api_base: 'https://proxy.example/tavily' },
      ],
    },
    tinyfish: {
      enabled: true, has_key: false, key_masked: '', configured_count: 0, active_count: 0,
      accounts: [{ id: 'default', label: '默认账号', enabled: true, has_key: false, key_source: 'none', key_masked: '', search_url: 'https://api.search.tinyfish.ai', fetch_url: 'https://api.fetch.tinyfish.ai' }],
    },
    firecrawl: {
      enabled: true, has_key: false, key_masked: '', configured_count: 0, active_count: 0,
      accounts: [{ id: 'default', label: '默认账号', enabled: true, has_key: false, key_source: 'none', key_masked: '', api_base: 'https://api.firecrawl.dev/v1' }],
    },
    ...overrides,
  };
}

test('WebSearchSettings renders proxy/depth/env-badge, gates tests when dirty, and stages clear_key locally', async () => {
  const calls = [];
  let current = sampleConfig();
  const h = harness(async (op, payload) => {
    calls.push({ op, payload });
    if (op === 'web_search.get_config') return current;
    if (op === 'web_search.save_config') {
      current = { ...current, proxy: payload.config.proxy, tavily: { ...current.tavily, search_depth: payload.config.tavily.search_depth } };
      return current;
    }
    return { ok: true, provider: payload.provider, mode: payload.mode || 'search', elapsed_ms: 12, count: 1 };
  });

  h.render();
  await flush();
  let tree = h.render();

  const text = textOfTree(tree);
  assert.match(text, /环境变量/);

  // Only file-backed account gets a "清 Key" button; env-backed account does not.
  const clearButtons = walk(tree, (n) => n.type === h.ui.Button && textOfTree(n).trim() === '清 Key');
  assert.equal(clearButtons.length, 1);

  // Clicking "清 Key" stages pending clear without immediately calling save_web_search_config.
  clearButtons[0].props.onClick();
  tree = h.render();
  assert.equal(calls.filter((c) => c.op === 'web_search.save_config').length, 0);
  assert.match(textOfTree(tree), /待清除 Key/);

  // Dirty state disables provider test buttons until saved.
  const testBtns = walk(tree, (n) => n.type === h.ui.Button && textOfTree(n).includes('测试搜索'));
  assert.ok(testBtns.length > 0);
  assert.equal(testBtns[0].props.disabled, true);

  // Update proxy and tavily search_depth, then click save.
  const proxyInput = walk(tree, (n) => n.type === 'input' && n.props['aria-label'] === '联网搜索代理')[0];
  proxyInput.props.onChange({ target: { value: 'direct' } });
  tree = h.render();
  const depthSelect = walk(tree, (n) => n.type === 'select' && n.props['aria-label'] === 'Tavily 搜索深度')[0];
  depthSelect.props.onChange({ target: { value: 'advanced' } });
  tree = h.render();

  const saveBtn = walk(tree, (n) => n.type === h.ui.Button && textOfTree(n).trim() === '保存搜索配置')[0];
  await saveBtn.props.onClick();
  await flush();

  const saveCall = calls.find((c) => c.op === 'web_search.save_config');
  assert.ok(saveCall);
  assert.equal(saveCall.payload.revision, 'rev-1');
  assert.equal(saveCall.payload.config.proxy, 'direct');
  assert.equal(saveCall.payload.config.tavily.search_depth, 'advanced');
  const fileAccSent = saveCall.payload.config.tavily.accounts.find((a) => a.id === 'file-acc');
  assert.equal(fileAccSent.clear_key, true);
});

test('WebSearchSettings freezes all editable inputs and ignores edits while save is in flight (P2-1)', async () => {
  let resolveSave;
  const current = sampleConfig();
  const h = harness((op, payload) => {
    if (op === 'web_search.get_config') return Promise.resolve(current);
    if (op === 'web_search.save_config') {
      return new Promise((resolve) => {
        resolveSave = () => resolve({ ...current, proxy: payload.config.proxy, revision: 'rev-2' });
      });
    }
    return Promise.resolve({});
  });

  h.render();
  await flush();
  let tree = h.render();

  const proxyInput = walk(tree, (n) => n.type === 'input' && n.props['aria-label'] === '联网搜索代理')[0];
  proxyInput.props.onChange({ target: { value: 'http://127.0.0.1:17003' } });
  tree = h.render();

  const saveBtn = walk(tree, (n) => n.type === h.ui.Button && textOfTree(n).trim() === '保存搜索配置')[0];
  const savePromise = saveBtn.props.onClick();
  tree = h.render();

  // Every input, select, reorder button, and save button must be disabled during save.
  const inputs = walk(tree, (n) => n.type === 'input');
  assert.ok(inputs.length > 0);
  assert.ok(inputs.every((n) => n.props.disabled === true));
  const selects = walk(tree, (n) => n.type === 'select');
  assert.ok(selects.length > 0 && selects.every((n) => n.props.disabled === true));
  const reorderButtons = walk(tree, (n) => n.type === 'button' && /前移|后移/.test(n.props['aria-label'] || ''));
  assert.ok(reorderButtons.length > 0 && reorderButtons.every((n) => n.props.disabled === true));
  const saveBtnDuring = walk(tree, (n) => n.type === h.ui.Button && textOfTree(n).trim() === '保存搜索配置')[0];
  assert.equal(saveBtnDuring.props.disabled, true);

  // Even a synthetic programmatic onChange while saving must be ignored.
  const proxyDuring = walk(tree, (n) => n.type === 'input' && n.props['aria-label'] === '联网搜索代理')[0];
  proxyDuring.props.onChange({ target: { value: 'http://127.0.0.1:17004' } });
  tree = h.render();
  assert.equal(
    walk(tree, (n) => n.type === 'input' && n.props['aria-label'] === '联网搜索代理')[0].props.value,
    'http://127.0.0.1:17003',
  );

  resolveSave();
  await savePromise;
  await flush();
  tree = h.render();
  const proxyAfter = walk(tree, (n) => n.type === 'input' && n.props['aria-label'] === '联网搜索代理')[0];
  assert.equal(proxyAfter.props.disabled, false);
  assert.equal(proxyAfter.props.value, 'http://127.0.0.1:17003');
});

test('WebSearchSettings remounting while save is in flight waits for save and preserves proxy on follow-up edit (P2-2)', async () => {
  const calls = [];
  let serverCfg = sampleConfig({ proxy: '', enabled: true, revision: 'rev-1' });
  let resolveFirstSave;
  const compiled = compileModule((op, payload) => {
    calls.push({ op, payload });
    if (op === 'web_search.get_config') {
      return Promise.resolve({ ...serverCfg });
    }
    if (op === 'web_search.save_config') {
      if (calls.filter((c) => c.op === 'web_search.save_config').length === 1) {
        return new Promise((resolve) => {
          resolveFirstSave = () => {
            serverCfg = { ...serverCfg, ...payload.config, revision: 'rev-2' };
            resolve({ ...serverCfg });
          };
        });
      }
      serverCfg = { ...serverCfg, ...payload.config, revision: 'rev-3' };
      return Promise.resolve({ ...serverCfg });
    }
    return Promise.resolve({});
  });

  // 1) First mount: set proxy to 18001 and trigger save (kept pending).
  const first = compiled.mount({ embedded: true });
  first.render();
  await flush();
  let tree1 = first.render();
  const proxy1 = walk(tree1, (n) => n.type === 'input' && n.props['aria-label'] === '联网搜索代理')[0];
  proxy1.props.onChange({ target: { value: 'http://127.0.0.1:18001' } });
  tree1 = first.render();
  const save1Btn = walk(tree1, (n) => n.type === compiled.ui.Button && textOfTree(n).trim() === '保存搜索配置')[0];
  const save1Promise = save1Btn.props.onClick();

  // 2) Switch away (unmount first) and switch back (mount second) BEFORE first save resolves.
  first.unmount();
  const second = compiled.mount({ embedded: true });
  let tree2 = second.render();
  // Must NOT fire a premature stale web_search.get_config while save #1 is still in flight.
  assert.equal(calls.filter((c) => c.op === 'web_search.get_config').length, 1);
  assert.match(textOfTree(tree2), /正在保存联网搜索配置/);

  // 3) Complete save #1; second mount adopts saved proxy=18001 and revision=rev-2.
  resolveFirstSave();
  await save1Promise;
  await flush();
  tree2 = second.render();
  const proxy2 = walk(tree2, (n) => n.type === 'input' && n.props['aria-label'] === '联网搜索代理')[0];
  assert.equal(proxy2.props.value, 'http://127.0.0.1:18001');
  assert.equal(proxy2.props.disabled, false);

  // 4) Toggle enabled only and save again -> proxy=18001 and revision=rev-2 must be preserved.
  const enabledToggle = walk(tree2, (n) => n.type === 'input' && n.props.type === 'checkbox')[0];
  enabledToggle.props.onChange({ target: { checked: false } });
  tree2 = second.render();
  const save2Btn = walk(tree2, (n) => n.type === compiled.ui.Button && textOfTree(n).trim() === '保存搜索配置')[0];
  await save2Btn.props.onClick();
  await flush();

  const saveCalls = calls.filter((c) => c.op === 'web_search.save_config');
  assert.equal(saveCalls.length, 2);
  assert.equal(saveCalls[1].payload.revision, 'rev-2');
  assert.equal(saveCalls[1].payload.config.proxy, 'http://127.0.0.1:18001');
  assert.equal(saveCalls[1].payload.config.enabled, false);
  second.unmount();
  compiled.reset();
});

test('WebSearchSettings handles revision conflict without discarding draft and allows reloading latest config', async () => {
  let getCount = 0;
  let saveCount = 0;
  let rejectReload;
  const compiled = compileModule(async (op) => {
    if (op === 'web_search.get_config') {
      getCount += 1;
      if (getCount === 1) return sampleConfig({ proxy: '', revision: 'rev-1' });
      if (getCount === 2) return new Promise((_, reject) => { rejectReload = reject; });
      return sampleConfig({ proxy: 'http://127.0.0.1:18001', revision: 'rev-2' });
    }
    if (op === 'web_search.save_config') {
      saveCount += 1;
      const err = new Error('联网搜索配置已被其他操作更新，请刷新最新配置后再保存。');
      err.code = 'web_search/revision_conflict';
      throw err;
    }
    return {};
  });

  const view = compiled.mount();
  view.render();
  await flush();
  let tree = view.render();

  const proxyInput = walk(tree, (n) => n.type === 'input' && n.props['aria-label'] === '联网搜索代理')[0];
  proxyInput.props.onChange({ target: { value: 'http://127.0.0.1:19999' } });
  tree = view.render();

  const saveBtn = walk(tree, (n) => n.type === compiled.ui.Button && textOfTree(n).trim() === '保存搜索配置')[0];
  await saveBtn.props.onClick();
  await flush();
  tree = view.render();

  // Draft must still be preserved after conflict, with explicit reload action shown.
  assert.equal(
    walk(tree, (n) => n.type === 'input' && n.props['aria-label'] === '联网搜索代理')[0].props.value,
    'http://127.0.0.1:19999',
  );
  const button = (label) => walk(tree, (n) => n.type === compiled.ui.Button && textOfTree(n).trim() === label)[0];
  const proxy = () => walk(tree, (n) => n.type === 'input' && n.props['aria-label'] === '联网搜索代理')[0];
  const reload = () => button('重新加载最新配置');
  assert.ok(reload(), 'conflict notice must offer reload action');
  reload().props.onClick();
  tree = view.render();
  assert.equal(getCount, 2);
  assert.equal(proxy().props.disabled, true);
  assert.equal(button('保存搜索配置').props.disabled, true);
  assert.equal(reload().props.disabled, true);
  assert.ok(walk(tree, (n) => ['input', 'select', 'button'].includes(n.type) || n.type === compiled.ui.Button)
    .every((n) => n.props.disabled === true));

  // Guard the handlers as well as the rendered controls while the read is pending.
  proxy().props.onChange({ target: { value: 'http://127.0.0.1:18002' } });
  button('保存搜索配置').props.onClick();
  reload().props.onClick();
  assert.equal(getCount, 2);
  assert.equal(saveCount, 1);
  rejectReload(new Error('读取最新配置失败'));
  await flush();
  tree = view.render();
  assert.match(textOfTree(tree), /读取最新配置失败/);
  assert.equal(proxy().props.value, 'http://127.0.0.1:19999');
  assert.equal(proxy().props.disabled, false);
  assert.equal(button('保存搜索配置').props.disabled, false);
  assert.equal(reload().props.disabled, false);

  reload().props.onClick();
  await flush();
  tree = view.render();
  assert.equal(getCount, 3);
  assert.equal(proxy().props.value, 'http://127.0.0.1:18001');
  assert.equal(proxy().props.disabled, false);
  assert.equal(reload(), undefined);
  assert.doesNotMatch(textOfTree(tree), /读取最新配置失败/);
  view.unmount();
  compiled.reset();
});
