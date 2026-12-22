const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { SRC_ROOT, compileTsModule } = require('./helpers/bridgeTestHarness.cjs');

const types = compileTsModule(path.join(SRC_ROOT, 'components/models/types.ts'), {});
const transitions = compileTsModule(path.join(SRC_ROOT, 'components/models/editorTransitions.ts'), {});

function makeModelsState({
  revision = 'r1',
  main = 'A',
  compaction = '',
  cooldown = 300,
  sessionModels = ['A', 'B', 'C'],
  channels = [
    {
      id: 'openai',
      base_url: 'https://api.openai.com/v1',
      credential_configured: true,
      credential_source: 'plaintext',
      credential_ref: '',
    },
  ],
  profiles = [
    { id: 'A', channel: 'openai', model_id: 'gpt-a', protocol: 'oai_chat', vision: false },
    { id: 'B', channel: 'openai', model_id: 'gpt-b', protocol: 'oai_chat', vision: false },
    { id: 'C', channel: 'openai', model_id: 'gpt-c', protocol: 'oai_chat', vision: false },
  ],
  defaults = { context_window: 128000, max_tokens: 8192 },
  tags = {},
} = {}) {
  const selection = { main };
  if (compaction) selection.compaction = compaction;
  return {
    revision,
    default_profile: main,
    channels,
    profiles: profiles.map((p) => ({
      efforts: [],
      default_effort: null,
      catalog_status: 'unknown',
      in_session_pool: sessionModels.includes(p.id),
      roles: [],
      usage_refs: { hard: [], soft: [] },
      ...p,
    })),
    selection,
    fallbacks: { main: [], compaction: [] },
    session_pool: sessionModels,
    defaults,
    tags,
    settings: {
      selection,
      fallback: { main: [], compaction: [], cooldown },
      compaction: {},
      context_profile: 'balanced',
      context_offset: 0,
      session_models: [...sessionModels],
    },
    synced_sessions: 0,
  };
}

/** Minimal stateful React hook runner so tests drive real `useModelEditorState` across renders. */
function createModelEditorHarness(initialState, callHandler) {
  const originalWindow = globalThis.window;
  globalThis.window = {
    addEventListener: () => {},
    removeEventListener: () => {},
    confirm: () => true,
  };

  let hookStates = [];
  let hookEffects = [];
  let cursor = 0;
  let dirtyRender = false;
  let currentResult = null;

  const reactStub = {
    useState(init) {
      const idx = cursor++;
      if (!(idx in hookStates)) {
        hookStates[idx] = typeof init === 'function' ? init() : init;
      }
      const setter = (next) => {
        const val = typeof next === 'function' ? next(hookStates[idx]) : next;
        if (!Object.is(hookStates[idx], val)) {
          hookStates[idx] = val;
          dirtyRender = true;
        }
      };
      return [hookStates[idx], setter];
    },
    useRef(init) {
      const idx = cursor++;
      if (!(idx in hookStates)) {
        hookStates[idx] = { current: init };
      }
      return hookStates[idx];
    },
    useMemo(fn, deps) {
      const idx = cursor++;
      const prev = hookStates[idx];
      if (!prev || !deps || !prev.deps || deps.length !== prev.deps.length || deps.some((d, i) => !Object.is(d, prev.deps[i]))) {
        const value = fn();
        hookStates[idx] = { value, deps };
        return value;
      }
      return prev.value;
    },
    useCallback(fn) {
      return fn;
    },
    useEffect(fn, deps) {
      const idx = cursor++;
      const prev = hookEffects[idx];
      const changed =
        !prev || !deps || !prev.deps || deps.length !== prev.deps.length || deps.some((d, i) => !Object.is(d, prev.deps[i]));
      if (changed) {
        hookEffects[idx] = { fn, deps, pending: true };
      }
    },
  };

  function makeStore(initialView) {
    let view = initialView;
    return {
      getSnapshot: () => ({ view, error: null, loading: false }),
      acceptView(next) {
        view = next;
        dirtyRender = true;
      },
      refresh: async () => view,
    };
  }

  const modelsStore = makeStore(initialState);
  const credStore = makeStore(null);
  const syncStore = makeStore(null);
  const calls = [];

  const client = {
    call: async (op, args) => {
      calls.push({ op, args });
      return callHandler(op, args, modelsStore);
    },
  };

  const mod = compileTsModule(
    path.join(SRC_ROOT, 'components/models/useModelEditorState.ts'),
    {
      react: reactStub,
      '../../bridge': {
        getBridgeClient: () => client,
        useDomainStore: (store) => store.getSnapshot(),
      },
      '../../bridge/stores': {
        getModelsStore: () => modelsStore,
        getCredentialsStore: () => credStore,
        getModelSyncStore: () => syncStore,
      },
      './useChannelProbe': {
        useChannelProbe: () => ({
          liveByChannel: {},
          catalogOverrides: {},
          fetchState: { status: 'idle', message: '' },
          setFetchState: () => {},
          fetchChannelModels: async () => {},
          abortActiveProbe: () => {},
          resetProbeState: () => {},
          clearCatalogOverrides: () => {},
        }),
      },
    },
  );

  function render() {
    for (let pass = 0; pass < 8; pass += 1) {
      cursor = 0;
      dirtyRender = false;
      currentResult = mod.useModelEditorState();
      for (const eff of hookEffects) {
        if (eff && eff.pending) {
          eff.pending = false;
          eff.cleanup?.();
          eff.cleanup = eff.fn() || undefined;
        }
      }
      if (!dirtyRender) break;
    }
    return currentResult;
  }

  render();

  return {
    get state() {
      return render();
    },
    calls,
    modelsStore,
    render,
    cleanup() {
      for (const eff of hookEffects) {
        eff?.cleanup?.();
      }
      globalThis.window = originalWindow;
    },
  };
}

test('resolveEditorBaseline tracks live server state when clean and pins baseline with external-update flag when dirty', () => {
  const rev1 = { revision: 'rev-1', channels: [], profiles: [] };
  const rev2 = { revision: 'rev-2', channels: [], profiles: [] };

  const clean = types.resolveEditorBaseline(rev2, rev1, false);
  assert.equal(clean.activeView, rev2);
  assert.equal(clean.baseRevision, 'rev-2');
  assert.equal(clean.externalUpdatePending, false);

  const dirtySame = types.resolveEditorBaseline(rev1, rev1, true);
  assert.equal(dirtySame.activeView, rev1);
  assert.equal(dirtySame.baseRevision, 'rev-1');
  assert.equal(dirtySame.externalUpdatePending, false);

  const dirtyDiverged = types.resolveEditorBaseline(rev2, rev1, true);
  assert.equal(dirtyDiverged.activeView, rev1);
  assert.equal(dirtyDiverged.baseRevision, 'rev-1');
  assert.equal(dirtyDiverged.externalUpdatePending, true);

  const dirtyUnpinned = types.resolveEditorBaseline(rev2, null, true);
  assert.equal(dirtyUnpinned.activeView, rev2);
  assert.equal(dirtyUnpinned.baseRevision, 'rev-2');
  assert.equal(dirtyUnpinned.externalUpdatePending, false);
});

test('withCatalogOverrides merges fresh probe summaries without mutating base config', () => {
  const base = {
    revision: 'rev-1',
    channels: {},
    models: { models: {} },
    settings: {},
    catalog: { a: { state: 'cached', live_models: [] } },
  };
  assert.equal(types.withCatalogOverrides(base, {}), base);

  const override = { state: 'live', live_models: [{ model_id: 'gpt-x' }] };
  const merged = types.withCatalogOverrides(base, { b: override });
  assert.notEqual(merged, base);
  assert.equal(merged.catalog.a.state, 'cached');
  assert.equal(merged.catalog.b.state, 'live');
  assert.equal(base.catalog.b, undefined);
});

test('validateModelDraft, validateRoutingDraft, and parseAdvancedModelsJson enforce input rules', () => {
  const draft = types.createModelDraft('main', {
    channel: 'openai',
    model_id: 'gpt-5',
    protocol: 'oai_responses',
    vision: true,
    context_window: 128000,
  });
  const okModel = types.validateModelDraft({
    ...draft,
    profileId: 'main-v2',
    contextText: '200K',
    maxTokensText: '16K',
    contextTriggerText: '160K',
  });
  assert.equal(okModel.ok, true);
  assert.equal(okModel.value.renamed, true);
  assert.equal(okModel.value.payload.context_window, 200000);
  assert.equal(okModel.value.payload.max_tokens, 16000);
  assert.equal(okModel.value.payload.context_trigger, 160000);

  assert.equal(types.validateModelDraft({ ...draft, contextText: 'not-a-number' }).ok, false);
  assert.equal(types.validateModelDraft({ ...draft, contextTriggerText: '2000' }).ok, false);
  assert.equal(types.validateModelDraft({ ...draft, contextText: '128K', contextTriggerText: '160K' }).ok, false);
  assert.equal(types.validateModelDraft({ ...draft, parametersJson: '[1,2,3]' }).ok, false);

  const routing = types.buildRoutingDraft({
    revision: 'r1',
    channels: {},
    models: { models: { main: {} } },
    settings: { selection: { main: 'main' }, fallback: { main: [], compaction: [], cooldown: 300 } },
  });
  assert.equal(types.validateRoutingDraft(routing).ok, true);
  assert.equal(types.validateRoutingDraft({ ...routing, context_trigger: '120K' }).ok, true);
  assert.equal(types.validateRoutingDraft({ ...routing, context_trigger: '1000' }).ok, false);
  assert.equal(types.validateRoutingDraft({ ...routing, context_trigger: 'bad' }).ok, false);
  assert.equal(types.validateRoutingDraft({ ...routing, compactionMaxTokens: '-10' }).ok, false);

  assert.equal(types.parseAdvancedModelsJson('{"models":{"a":{}}}').ok, true);
  assert.equal(types.parseAdvancedModelsJson('[]').ok, false);
  assert.equal(types.parseAdvancedModelsJson('{bad').ok, false);
});

test('sequence: dirty routing cooldown -> change global default -> save routing preserves new default model', async () => {
  const r1 = makeModelsState({ revision: 'r1', main: 'A', cooldown: 300 });
  const r2 = makeModelsState({ revision: 'r2', main: 'B', cooldown: 300 });
  const r3 = makeModelsState({ revision: 'r3', main: 'B', cooldown: 420 });

  const h = createModelEditorHarness(r1, async (op, args) => {
    if (op === 'models.update_routing' && args.revision === 'r1') return r2;
    if (op === 'models.update_routing' && args.revision === 'r2') return r3;
    throw new Error(`unexpected call ${op} ${JSON.stringify(args)}`);
  });

  try {
    // 1. Edit fallback cooldown without saving
    const initialDraft = h.state.routingDraft;
    h.state.updateRoutingDraft({ ...initialDraft, fallbackCooldown: '420' });
    assert.equal(h.state.routingDirty, true);

    // 2. Change default model from A to B via top bar
    await h.state.setGlobalDefault('B');
    h.render();
    assert.equal(h.state.defaultMainId, 'B');
    assert.equal(h.state.routingDraft.selection.main, 'B');
    assert.equal(h.state.routingDraft.fallbackCooldown, '420');
    assert.equal(h.state.routingDirty, true);
    assert.equal(h.state.draftConflictMessage, '');

    // 3. Save routing draft -> must send revision r2 with main=B and cooldown=420
    await h.state.saveRouting();
    h.render();
    assert.equal(h.calls.length, 2);
    assert.equal(h.calls[0].args.revision, 'r1');
    assert.equal(h.calls[0].args.selection.main, 'B');
    assert.equal(h.calls[1].args.revision, 'r2');
    assert.equal(h.calls[1].args.selection.main, 'B');
    assert.equal(h.calls[1].args.fallback.cooldown, 420);
    assert.equal(h.state.routingDirty, false);
  } finally {
    h.cleanup();
  }
});

test('sequence: conflicting routing selection.main -> change default model flags conflict and keeps old revision r1', async () => {
  const r1 = makeModelsState({ revision: 'r1', main: 'A', cooldown: 300 });
  const r2 = makeModelsState({ revision: 'r2', main: 'B', cooldown: 300 });

  const h = createModelEditorHarness(r1, async (op, args) => {
    if (op === 'models.update_routing' && args.revision === 'r1' && args.selection?.main === 'B') {
      return r2;
    }
    throw new Error(`models/conflict: stale revision ${args.revision}`);
  });

  try {
    // User modifies selection.main -> C in routing tab (unsaved)
    h.state.updateRoutingDraft({
      ...h.state.routingDraft,
      selection: { ...h.state.routingDraft.selection, main: 'C' },
    });
    assert.equal(h.state.routingDirty, true);

    // User also changes default model to B via top bar
    await h.state.setGlobalDefault('B');
    h.render();

    // Conflict must be flagged; user draft C is preserved; saving must send stale r1 (never r2!)
    assert.equal(h.state.routingDraft.selection.main, 'C');
    assert.match(h.state.draftConflictMessage, /用途路由与备用链/);

    await h.state.saveRouting();
    h.render();
    assert.equal(h.calls.length, 2);
    assert.equal(h.calls[1].args.revision, 'r1');
    assert.match(h.state.error, /models\/conflict/);
    assert.equal(h.state.routingDraft.selection.main, 'C');
    assert.equal(h.state.routingDirty, true);
  } finally {
    h.cleanup();
  }
});

test('sequence: dirty routing cooldown -> toggle session pool merges pool cleanly without clobbering', async () => {
  const r1 = makeModelsState({ revision: 'r1', main: 'A', cooldown: 300, sessionModels: ['A', 'B', 'C'] });
  const r2 = makeModelsState({ revision: 'r2', main: 'A', cooldown: 300, sessionModels: ['A', 'C'] });
  const r3 = makeModelsState({ revision: 'r3', main: 'A', cooldown: 480, sessionModels: ['A', 'C'] });

  const h = createModelEditorHarness(r1, async (op, args) => {
    if (op === 'models.update_routing' && args.revision === 'r1') return r2;
    if (op === 'models.update_routing' && args.revision === 'r2') return r3;
    throw new Error(`unexpected ${op}`);
  });

  try {
    h.state.updateRoutingDraft({ ...h.state.routingDraft, fallbackCooldown: '480' });
    await h.state.toggleModelInPool('B', false);
    h.render();

    assert.deepEqual(h.state.routingDraft.session_models, ['A', 'C']);
    assert.equal(h.state.routingDraft.fallbackCooldown, '480');
    assert.equal(h.state.draftConflictMessage, '');

    await h.state.saveRouting();
    h.render();
    assert.equal(h.calls[1].args.revision, 'r2');
    assert.deepEqual(h.calls[1].args.session_models, ['A', 'C']);
    assert.equal(h.calls[1].args.fallback.cooldown, 480);
  } finally {
    h.cleanup();
  }
});

test('sequence: dirty advanced JSON -> model mutation triggers conflict lock and prevents silent overwrite with r2', async () => {
  const r1 = makeModelsState({ revision: 'r1', main: 'A' });
  const r2WithNewModel = makeModelsState({
    revision: 'r2',
    main: 'A',
    profiles: [
      { id: 'A', channel: 'openai', model_id: 'gpt-a', protocol: 'oai_chat', vision: false },
      { id: 'B', channel: 'openai', model_id: 'gpt-b', protocol: 'oai_chat', vision: false },
      { id: 'C', channel: 'openai', model_id: 'gpt-c', protocol: 'oai_chat', vision: false },
      { id: 'D', channel: 'openai', model_id: 'gpt-d', protocol: 'oai_chat', vision: false },
    ],
  });

  const h = createModelEditorHarness(r1, async (op, args) => {
    if (op === 'models.batch_add_profiles') return r2WithNewModel;
    throw new Error(`models/conflict: stale revision ${args.revision}`);
  });

  try {
    h.state.updateAdvancedJson('{"models":{"A":{"channel":"openai","model_id":"gpt-a-edited","protocol":"oai_chat"}}}');
    assert.equal(h.state.advancedDirty, true);

    await h.state.confirmAddModels(['gpt-d']);
    h.render();

    // Advanced JSON must keep user text, flag conflict, and refuse to adopt r2
    assert.match(h.state.advancedJson, /gpt-a-edited/);
    assert.match(h.state.draftConflictMessage, /高级 JSON 配置/);

    await h.state.saveAdvanced();
    h.render();
    assert.equal(h.calls[1].op, 'models.replace_advanced_document');
    assert.equal(h.calls[1].args.revision, 'r1');
    assert.match(h.state.error, /models\/conflict/);
  } finally {
    h.cleanup();
  }
});

test('sequence: edits typed while saveAdvanced is in-flight are preserved and stay dirty after save resolves', async () => {
  const r1 = makeModelsState({ revision: 'r1', main: 'A' });
  const r2 = makeModelsState({
    revision: 'r2',
    main: 'A',
    profiles: [
      { id: 'A', channel: 'openai', model_id: 'A1', protocol: 'oai_chat', vision: false },
      { id: 'B', channel: 'openai', model_id: 'gpt-b', protocol: 'oai_chat', vision: false },
      { id: 'C', channel: 'openai', model_id: 'gpt-c', protocol: 'oai_chat', vision: false },
    ],
  });
  const r3 = makeModelsState({
    revision: 'r3',
    main: 'A',
    profiles: [
      { id: 'A', channel: 'openai', model_id: 'A2', protocol: 'oai_chat', vision: false },
      { id: 'B', channel: 'openai', model_id: 'gpt-b', protocol: 'oai_chat', vision: false },
      { id: 'C', channel: 'openai', model_id: 'gpt-c', protocol: 'oai_chat', vision: false },
    ],
  });

  let releaseFirstSave;
  const h = createModelEditorHarness(r1, async (op, args) => {
    if (op === 'models.replace_advanced_document' && args.revision === 'r1') {
      return new Promise((resolve) => {
        releaseFirstSave = () => resolve(r2);
      });
    }
    if (op === 'models.replace_advanced_document' && args.revision === 'r2') {
      return r3;
    }
    throw new Error(`unexpected ${op} ${JSON.stringify(args)}`);
  });

  try {
    const jsonA1 = '{"models":{"A":{"channel":"openai","model_id":"A1","protocol":"oai_chat"}}}';
    const jsonA2 = '{"models":{"A":{"channel":"openai","model_id":"A2","protocol":"oai_chat"}}}';

    // 1. Edit to A1 and start saving
    h.state.updateAdvancedJson(jsonA1);
    const savePromise = h.state.saveAdvanced();
    h.render();
    assert.equal(h.state.busy, true);

    // 2. Continue editing to A2 while first save is still in-flight
    h.state.updateAdvancedJson(jsonA2);
    h.render();
    assert.equal(h.state.advancedDirty, true);
    assert.match(h.state.advancedJson, /A2/);

    // 3. First save returns r2 (A1) -> A2 must NOT be wiped, dirty stays true
    releaseFirstSave();
    await savePromise;
    h.render();
    assert.equal(h.state.busy, false);
    assert.equal(h.state.advancedDirty, true);
    assert.match(h.state.advancedJson, /A2/);
    assert.match(h.state.notice, /保留了保存期间的新修改/);

    // 4. Subsequent save sends revision r2 with A2 and cleanly clears dirty
    await h.state.saveAdvanced();
    h.render();
    assert.equal(h.calls[1].args.revision, 'r2');
    assert.equal(h.calls[1].args.models.A.model_id, 'A2');
    assert.equal(h.state.advancedDirty, false);
  } finally {
    h.cleanup();
  }
});

test('sequence: external server update never advances dirty draft baseRevision', async () => {
  const r1 = makeModelsState({ revision: 'r1', main: 'A', cooldown: 300 });
  const r2External = makeModelsState({ revision: 'r2', main: 'C', cooldown: 600 });

  const h = createModelEditorHarness(r1, async (_op, args) => {
    throw new Error(`models/conflict: expected r2 got ${args.revision}`);
  });

  try {
    h.state.updateRoutingDraft({ ...h.state.routingDraft, fallbackCooldown: '420' });
    // Simulate external TOML file edit arriving via DomainStore
    h.modelsStore.acceptView(r2External);
    h.render();

    assert.equal(h.state.externalUpdatePending, true);
    await h.state.saveRouting();
    h.render();
    // Must submit r1, never silently adopt external r2
    assert.equal(h.calls[0].args.revision, 'r1');
    assert.match(h.state.error, /models\/conflict/);
  } finally {
    h.cleanup();
  }
});

test('pure transitions: dirty channel survives unrelated save, conflicts on channel change, and rename in-flight edit updates originalId', () => {
  const c1 = types.modelsStateToLegacyConfig(makeModelsState({ revision: 'r1', main: 'A' }));
  const c2Default = types.modelsStateToLegacyConfig(makeModelsState({ revision: 'r2', main: 'B' }));
  const c2ChannelChanged = types.modelsStateToLegacyConfig(
    makeModelsState({
      revision: 'r2',
      main: 'A',
      channels: [
        {
          id: 'openai',
          base_url: 'https://changed.example/v1',
          credential_configured: true,
          credential_source: 'plaintext',
          credential_ref: '',
        },
      ],
    }),
  );

  // Dirty channel + unrelated default model change -> channel draft preserved & rebased to r2
  let d = transitions.syncCleanDraftsFromConfig(transitions.createInitialModelEditorDrafts(), c1);
  d = transitions.editChannelDraft(d, (old) => ({ ...old, base_url: 'https://my-draft.example/v1' }), c1);
  const ortho = transitions.reconcileDraftsAfterMutation(d, c1, c2Default, { kind: 'immediate_mutation' });
  assert.equal(ortho.drafts.channel.dirty, true);
  assert.equal(ortho.drafts.channel.conflict, false);
  assert.equal(ortho.drafts.channel.baseRevision, 'r2');
  assert.equal(ortho.drafts.channel.draft.base_url, 'https://my-draft.example/v1');

  // Dirty channel + same channel changed externally -> conflict flagged & keeps r1
  const collided = transitions.reconcileDraftsAfterMutation(d, c1, c2ChannelChanged, { kind: 'immediate_mutation' });
  assert.equal(collided.drafts.channel.conflict, true);
  assert.equal(collided.drafts.channel.baseRevision, 'r1');

  // Routing draft referencing deleted model -> dangling reference conflict & keeps r1
  let dDel = transitions.syncCleanDraftsFromConfig(transitions.createInitialModelEditorDrafts(), c1);
  dDel = transitions.editRoutingDraft(
    dDel,
    { ...dDel.routing.draft, selection: { ...dDel.routing.draft.selection, compaction: 'C' } },
    c1,
  );
  const c2DeletedC = types.modelsStateToLegacyConfig(
    makeModelsState({
      revision: 'r2',
      main: 'A',
      sessionModels: ['A', 'B'],
      profiles: [
        { id: 'A', channel: 'openai', model_id: 'gpt-a', protocol: 'oai_chat', vision: false },
        { id: 'B', channel: 'openai', model_id: 'gpt-b', protocol: 'oai_chat', vision: false },
      ],
    }),
  );
  const dangling = transitions.reconcileDraftsAfterMutation(dDel, c1, c2DeletedC, {
    kind: 'delete_model',
    deletedId: 'C',
  });
  assert.equal(dangling.drafts.routing.conflict, true);
  assert.equal(dangling.drafts.routing.baseRevision, 'r1');

  // In-flight edit during model rename keeps new edit and updates originalId to renamedTo
  let dModel = transitions.syncCleanDraftsFromConfig(transitions.createInitialModelEditorDrafts(), c1);
  const opened = types.createModelDraft('A', c1.models.models.A, c1.models.defaults);
  dModel = transitions.setModelDraft(dModel, { ...opened, profileId: 'A-renamed' }, c1);
  const saveVersion = dModel.model.version;
  // User continues editing contextText before save resolves
  dModel = transitions.setModelDraft(dModel, (old) => ({ ...old, contextText: '256K' }), c1);
  const c2Renamed = types.modelsStateToLegacyConfig(
    makeModelsState({
      revision: 'r2',
      main: 'A-renamed',
      sessionModels: ['A-renamed', 'B', 'C'],
      profiles: [
        { id: 'A-renamed', channel: 'openai', model_id: 'gpt-a', protocol: 'oai_chat', vision: false },
        { id: 'B', channel: 'openai', model_id: 'gpt-b', protocol: 'oai_chat', vision: false },
        { id: 'C', channel: 'openai', model_id: 'gpt-c', protocol: 'oai_chat', vision: false },
      ],
    }),
  );
  const afterRename = transitions.reconcileDraftsAfterMutation(dModel, c1, c2Renamed, {
    kind: 'save_model',
    preferChannel: 'openai',
    saveVersion,
    renamedFrom: 'A',
    renamedTo: 'A-renamed',
  });
  assert.equal(afterRename.keptInFlightEdits, true);
  assert.equal(afterRename.drafts.model.draft.originalId, 'A-renamed');
  assert.equal(afterRename.drafts.model.draft.contextText, '256K');
  assert.equal(afterRename.drafts.model.baseRevision, 'r2');
});
