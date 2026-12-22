const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { SRC_ROOT, compileTsModule } = require('./helpers/bridgeTestHarness.cjs');

const flush = () => new Promise(resolve => setImmediate(resolve));

function walk(node, predicate) {
  if (!node || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap(child => walk(child, predicate));
  return [...(predicate(node) ? [node] : []), ...walk(node.props?.children, predicate)];
}

function harness(vision, defaults = {}) {
  const calls = [];
  const resolvedVision = (vision !== undefined ? vision : defaults.vision ?? false) === true;
  const modelsState = {
    revision: 'test-revision',
    default_profile: 'main',
    session_pool: ['main'],
    channels: [{
      id: 'test',
      base_url: 'http://localhost:8000/v1',
      credential_configured: true,
      credential_source: 'inline',
      credential_ref: '',
      profile_count: 1,
      absent_profile_count: 0,
    }],
    profiles: [{
      id: 'main',
      channel: 'test',
      model_id: 'test-model',
      protocol: 'oai_chat',
      vision: resolvedVision,
      context_window: 128000,
      max_tokens: null,
      efforts: [],
      default_effort: null,
      in_pool: true,
      roles: ['main'],
      catalog_status: 'unknown',
      usage_refs: { hard: [], soft: [] },
      raw_extra: {},
    }],
    routing: {
      selection: { main: 'main' },
      fallback: {},
      compaction: {},
      context_profile: 'balanced',
      context_offset: 0,
    },
    tags: {},
    defaults,
    settings: { selection: { main: 'main' }, session_models: ['main'] },
    synced_sessions: 0,
  };
  let currentView = modelsState;

  const fakeModelsStore = {
    acceptView(next) { currentView = next; },
    refresh: async () => currentView,
  };
  const fakeCredStore = {
    acceptView() {},
    refresh: async () => null,
  };
  const fakeSyncStore = {
    acceptView() {},
    refresh: async () => null,
  };
  const fakeClient = {
    call: async (op, args) => {
      calls.push({ op, args });
      return currentView;
    },
    stream: async function* () {},
  };

  // Per-component-instance hook store keyed by render tree path
  const hookStore = new Map();
  let activeSlot = null;
  const effects = [];

  const reactStub = {
    useState(initial) {
      const slot = activeSlot;
      const i = slot.stateCursor++;
      if (!(i in slot.states)) slot.states[i] = typeof initial === 'function' ? initial() : initial;
      return [slot.states[i], value => { slot.states[i] = typeof value === 'function' ? value(slot.states[i]) : value; }];
    },
    useEffect(fn) {
      effects.push(fn);
    },
    useMemo(fn) {
      return fn();
    },
    useRef(initial) {
      const slot = activeSlot;
      const i = slot.refCursor++;
      if (!(i in slot.refs)) slot.refs[i] = { current: initial };
      return slot.refs[i];
    },
  };

  const uiProxy = new Proxy({ ICON_STROKE_WIDTH: 1.75 }, {
    get(target, prop) {
      if (prop in target) return target[prop];
      return (props) => ({ type: String(prop), props });
    },
  });

  const mocks = {
    react: reactStub,
    '../../bridge': {
      getBridgeClient: () => fakeClient,
      isNovaBridgeError: () => false,
      useDomainStore: (store) => ({
        status: store === fakeModelsStore ? 'ready' : 'idle',
        view: store === fakeModelsStore ? currentView : null,
        error: null,
        refreshing: false,
        generation: 1,
        refresh: async () => (store === fakeModelsStore ? currentView : null),
      }),
    },
    '../../bridge/stores': {
      getModelsStore: () => fakeModelsStore,
      getCredentialsStore: () => fakeCredStore,
      getModelSyncStore: () => fakeSyncStore,
    },
    '../ui': uiProxy,
    '../layout/SearchableSelect': { SearchableSelect: (props) => ({ type: 'SearchableSelect', props }) },
    './ModelManager.css': {},
  };

  const exports = compileTsModule(path.join(SRC_ROOT, 'components/models/ModelManager.tsx'), mocks);

  function expand(node, nodePath = 'root') {
    if (!node || typeof node !== 'object') return node;
    if (Array.isArray(node)) return node.map((child, idx) => expand(child, `${nodePath}[${idx}]`));
    if (typeof node.type === 'function') {
      const key = `${nodePath}:${node.type.name || 'anon'}:${node.key ?? ''}`;
      let slot = hookStore.get(key);
      if (!slot) {
        slot = { states: [], refs: [], stateCursor: 0, refCursor: 0 };
        hookStore.set(key, slot);
      }
      slot.stateCursor = 0;
      slot.refCursor = 0;
      const prevSlot = activeSlot;
      activeSlot = slot;
      let rendered;
      try {
        rendered = node.type(node.props ?? {});
      } finally {
        activeSlot = prevSlot;
      }
      return expand(rendered, key);
    }
    if (node.props && 'children' in node.props) {
      return {
        ...node,
        props: {
          ...node.props,
          children: expand(node.props.children, `${nodePath}.c`),
        },
      };
    }
    return node;
  }

  return {
    calls,
    render() {
      effects.length = 0;
      return expand({ type: exports.ModelManager, props: {} }, 'ModelManager');
    },
    mount() {
      for (const fn of effects.slice()) fn();
    },
  };
}

for (const [initial, defaults, expected] of [
  [undefined, {}, false], [false, {}, false], [true, {}, true],
  [undefined, { vision: true }, true], [false, { vision: true }, false],
  [true, { vision: false }, true],
]) {
  test(`direct image input checkbox saves booleans (initial ${initial}, defaults ${JSON.stringify(defaults)})`, async () => {
    const previous = global.window;
    global.window = { confirm: () => true, dispatchEvent() {}, addEventListener() {}, removeEventListener() {} };
    try {
      const h = harness(initial, defaults);
      h.render();
      h.mount();
      await flush();
      walk(h.render(), n => n.type === 'button' && n.props.className?.includes('model-tree-model'))[0].props.onClick();
      const checkbox = () => walk(h.render(), n => n.type === 'input' && n.props['aria-label'] === '直接图片输入')[0];
      assert.equal(checkbox().props.type, 'checkbox');
      assert.equal(checkbox().props.checked, expected);
      for (const value of [true, false]) {
        if (!checkbox()) {
          walk(h.render(), n => n.type === 'button' && n.props.className?.includes('model-tree-model'))[0].props.onClick();
        }
        checkbox().props.onChange({ target: { checked: value } });
        assert.equal(checkbox().props.checked, value);
        walk(h.render(), n => n.type === 'form')[0].props.onSubmit({ preventDefault() {} });
        await flush();
        const saved = h.calls.filter(c => c.op === 'models.save_profile').at(-1);
        assert.equal(saved.args.id, 'main');
        assert.equal(saved.args.model.vision, value);
        assert.equal(typeof saved.args.model.vision, 'boolean');
      }
    } finally {
      global.window = previous;
    }
  });
}
