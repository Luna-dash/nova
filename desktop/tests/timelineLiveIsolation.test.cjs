const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

function loadWithCounters() {
  const counters = {
    artifactDocument: 0,
    artifactCards: 0,
    messageTime: 0,
    messageImages: 0,
    staticDocument: 0,
  };
  const cache = new Map();

  function load(filename) {
    if (cache.has(filename)) return cache.get(filename);
    const mod = new Module(filename, module);
    mod.paths = module.paths;
    const original = mod.require.bind(mod);
    mod.require = id => {
      if (id === '../../api' || id === '../api' || id === './api') {
        return { textOf: value => (typeof value === 'string' ? value : '') };
      }
      if (id === './Artifacts') {
        return {
          ArtifactCards: React.memo(function MockArtifactCards({ calls }) {
            counters.artifactCards += 1;
            return calls && calls.length
              ? React.createElement('section', { 'data-artifacts': '1' }, `cards:${calls.length}`)
              : null;
          }),
        };
      }
      if (id === '../sessions/ImageAttachments' || id === './ImageAttachments') {
        return {
          MessageImages: React.memo(function MockMessageImages() {
            counters.messageImages += 1;
            return null;
          }),
        };
      }
      if (id === './MessageTime') {
        return {
          MessageTime: React.memo(function MockMessageTime({ at }) {
            counters.messageTime += 1;
            return at ? React.createElement('time', { dateTime: at }, at) : null;
          }),
        };
      }
      if (id === './ArtifactDocument') {
        return {
          ArtifactDocument: React.memo(function MockArtifactDocument({ children }) {
            counters.artifactDocument += 1;
            return React.createElement('div', { 'data-artifact-doc': '1' }, children);
          }),
        };
      }
      if (id === './StaticDocument') {
        return {
          StaticDocument: function MockStaticDocument({ children }) {
            counters.staticDocument += 1;
            return React.createElement('div', { 'data-static-doc': '1' }, children);
          },
        };
      }
      if (id.startsWith('.')) {
        const base = path.resolve(path.dirname(filename), id);
        return load(fs.existsSync(base + '.tsx') ? base + '.tsx' : base + '.ts');
      }
      return original(id);
    };
    mod._compile(
      ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
        compilerOptions: {
          module: ts.ModuleKind.CommonJS,
          target: ts.ScriptTarget.ES2022,
          jsx: ts.JsxEmit.ReactJSX,
        },
      }).outputText,
      filename,
    );
    cache.set(filename, mod.exports);
    return mod.exports;
  }

  const liveMod = load(path.resolve(__dirname, '../src/sessionLiveStore.ts'));
  const syncMod = load(path.resolve(__dirname, '../src/conversationSync.ts'));
  const timelineMod = load(path.resolve(__dirname, '../src/components/timeline/Timeline.tsx'));
  return { counters, ...liveMod, ...syncMod, ...timelineMod };
}

function makeLongSnapshot(turns, { busy = true, liveText = 'streaming...', includeSubagent = false } = {}) {
  const messages = [];
  const runs = [];
  const calls = [];
  let seq = 1;
  for (let i = 0; i < turns; i++) {
    const runId = `r-${i}`;
    runs.push({ id: runId, status: 'completed' });
    messages.push({
      id: seq++,
      run: runId,
      role: 'user',
      content: `Turn ${i} request`,
      created_at: '2026-12-20T10:00:00Z',
      interrupted: false,
    });
    const stepSeq = seq++;
    messages.push({
      id: stepSeq,
      run: runId,
      role: 'assistant',
      content: `Running tool for turn ${i}`,
      created_at: '2026-12-20T10:00:05Z',
      interrupted: false,
    });
    calls.push({
      id: `c-${i}`,
      run_id: runId,
      message_seq: stepSeq,
      ordinal: 0,
      tool_name: 'file_read',
      state: 'succeeded',
      args_json: JSON.stringify({ path: `file_${i}.ts` }),
      result_json: '{"ok":true}',
    });
    messages.push({
      id: seq++,
      run: runId,
      role: 'assistant',
      content: `Final answer for turn ${i}`,
      created_at: '2026-12-20T10:00:10Z',
      interrupted: false,
    });
  }
  const activeRunId = `r-active`;
  if (busy) {
    runs.push({ id: activeRunId, status: 'running' });
    messages.push({
      id: seq++,
      run: activeRunId,
      role: 'user',
      content: 'Active question',
      created_at: '2026-12-20T12:00:00Z',
      interrupted: false,
    });
  }
  return {
    session: { id: 'sess-long', workspace: '/ws', created_at: '2026-12-20T00:00:00Z' },
    cursor: seq,
    history: { before: 1, has_more: false },
    model_selection: null,
    messages,
    runs,
    calls,
    busy,
    queued_count: 0,
    question: null,
    approval: null,
    live: busy ? { run_id: activeRunId, phase: 'model', text: liveText } : null,
    subagents: includeSubagent
      ? {
          mode: 'auto',
          selection: null,
          children: [
            {
              id: 'del-1',
              parent_run: activeRunId,
              task: 'child work',
              status: 'running',
              active: true,
              steps: 2,
              live: { run_id: 'child-r', phase: 'tool', tool: 'file_read', text: '' },
              report: null,
            },
          ],
        }
      : undefined,
  };
}

test('createSessionLiveStore coalesces burst live_only patches and keeps session isolation', async () => {
  const { createSessionLiveStore, mergeSubagentsWithLive } = loadWithCounters();
  const store = createSessionLiveStore();
  let notifications = 0;
  const unsub = store.subscribe(() => {
    notifications += 1;
  });

  store.reset('s1');
  assert.equal(notifications, 1);

  // Burst 20 live token patches -> coalesced into a single scheduled notification!
  for (let i = 1; i <= 20; i++) {
    store.patchLive('s1', { live: { run_id: 'r1', phase: 'model', text: `chunk-${i}` } });
  }
  assert.equal(notifications, 1);
  store.flush();
  assert.equal(notifications, 2);
  assert.equal(store.getSnapshot().live.text, 'chunk-20');

  // Identical patch is a strict no-op (zero extra renders)
  store.patchLive('s1', { live: { run_id: 'r1', phase: 'model', text: 'chunk-20' } });
  store.flush();
  assert.equal(notifications, 2);

  // Subagent live patch merges cleanly without mutating unrelated children
  store.patchLive('s1', {
    subagent_live: { c1: { run_id: 'cr1', phase: 'tool', tool: 'code_run', text: '' } },
  });
  store.flush();
  const baseSub = {
    mode: 'auto',
    selection: null,
    children: [
      { id: 'c1', parent_run: 'r1', task: 't1', status: 'running', active: true, live: null, report: null },
      { id: 'c2', parent_run: 'r1', task: 't2', status: 'completed', active: false, live: null, report: 'ok' },
    ],
  };
  const merged = mergeSubagentsWithLive(baseSub, store.getSnapshot().subagentLive);
  assert.equal(merged.children[0].live.tool, 'code_run');
  assert.strictEqual(merged.children[1], baseSub.children[1]);

  // Switching session resets live immediately
  store.reset('s2');
  assert.equal(store.getSnapshot().sessionId, 's2');
  assert.equal(store.getSnapshot().live, null);
  unsub();
});

test('Timeline reads streaming live preview from SessionLiveProvider without unmounting historical ArtifactCards', () => {
  const { createSessionLiveStore, SessionLiveProvider, Timeline } = loadWithCounters();
  const store = createSessionLiveStore();
  const snap = makeLongSnapshot(5, { busy: true, liveText: 'initial' });
  store.syncFromSnapshot(snap);
  // Push updated live text through the external live store without changing snapshot object!
  store.patchLive(snap.session.id, { live: { run_id: 'r-active', phase: 'model', text: 'streamed-delta-99' } });
  store.flush();

  const html = renderToStaticMarkup(
    React.createElement(
      SessionLiveProvider,
      { value: store },
      React.createElement(Timeline, { snapshot: snap }),
    ),
  );
  // Tail displays the external live store text
  assert.match(html, /streamed-delta-99/);
  assert.doesNotMatch(html, /initial/);
  // Historical turns keep their ArtifactCards mounted even while the active tail is streaming!
  const cardMatches = html.match(/data-artifacts="1"/g) || [];
  assert.equal(cardMatches.length, 5);
});

test('ConversationShell avoids ancestor descendant :has() selectors that invalidate long timelines', () => {
  const styleCss = fs.readFileSync(path.resolve(__dirname, '../src/style.css'), 'utf8');
  const newSessionCss = fs.readFileSync(path.resolve(__dirname, '../src/styles/new-session.css'), 'utf8');
  const combined = styleCss + '\n' + newSessionCss;
  // No ancestor of .conversation-body/.nova-timeline-tail may carry descendant :has(...) rules
  assert.doesNotMatch(combined, /html(?::not\()?:has\(/);
  assert.doesNotMatch(combined, /\.conversation-shell[^,{]*:has\(/);
  assert.doesNotMatch(combined, /\.conversation-row[^,{]*:has\(/);
  assert.doesNotMatch(combined, /\.conversation-middle[^,{]*:has\(/);
  // Direct data attributes replace the removed :has() selectors
  assert.match(styleCss, /\.conversation-middle\[data-has-jump\]/);
  assert.match(newSessionCss, /\.conversation-shell\[data-phase='hero'\]\[data-has-hero-starters\]/);
});

test('older() history pagination preserves fresh live_only main and subagent previews while refresh() remains authoritative', async () => {
  const { ConversationSync, createSessionLiveStore, SessionLiveProvider, Timeline } = loadWithCounters();
  const liveStore = createSessionLiveStore();
  let currentSnapshot = null;

  const base = makeLongSnapshot(3, { busy: true, liveText: '', includeSubagent: true });
  base.live = null;
  base.subagents.children[0].live = null;
  base.history = { before: 100, has_more: true };
  // Shift initial message IDs upward so older pages prepend cleanly below 100
  base.messages = base.messages.map((m, idx) => ({ ...m, id: 100 + idx }));
  base.calls = base.calls.map((c, idx) => ({ ...c, message_seq: 101 + idx * 3 }));
  base.cursor = 200;

  let olderCalls = 0;
  const lane = new ConversationSync(
    {
      snapshot: async () => base,
      sync: async cursor => ({
        ...base,
        messages: [],
        runs: [],
        calls: [],
        busy: false,
        live: null,
        subagents: {
          ...base.subagents,
          children: [{ ...base.subagents.children[0], status: 'completed', active: false, live: null }],
        },
        reset: false,
        from_cursor: cursor,
        next_cursor: cursor + 1,
        has_more: false,
      }),
      history: async before => {
        olderCalls += 1;
        const startId = before - 2;
        return {
          messages: [
            { id: startId, run: `r-old-${olderCalls}`, role: 'user', content: `Older prompt ${olderCalls}`, created_at: '2026-12-20T09:00:00Z', interrupted: false },
            { id: startId + 1, run: `r-old-${olderCalls}`, role: 'assistant', content: `Older answer ${olderCalls}`, created_at: '2026-12-20T09:00:05Z', interrupted: false },
          ],
          runs: [{ id: `r-old-${olderCalls}`, status: 'completed' }],
          calls: [],
          history: { before: startId, has_more: olderCalls < 3 },
        };
      },
    },
    (data, meta) => {
      if (meta.kind === 'refresh') {
        liveStore.syncFromSnapshot(data);
      }
      currentSnapshot = data;
    },
  );

  // 1. Initial authoritative snapshot has live: null
  await lane.refresh();
  assert.equal(liveStore.getSnapshot().live, null);

  // 2. Streaming live_only events push fresh main + subagent previews
  liveStore.patchLive(base.session.id, {
    live: { run_id: 'r-active', phase: 'model', text: '执行过程 FRESH1' },
    subagent_live: { 'del-1': { run_id: 'child-r', phase: 'tool', tool: 'code_run', text: 'child live' } },
  });
  liveStore.flush();
  assert.equal(liveStore.getSnapshot().live.text, '执行过程 FRESH1');
  assert.equal(liveStore.getSnapshot().subagentLive['del-1'].tool, 'code_run');

  // 3. Repeated older() history loads must NOT overwrite liveStore with stale snapshot.live=null
  for (let p = 1; p <= 3; p++) {
    await lane.older();
    assert.equal(liveStore.getSnapshot().live.text, '执行过程 FRESH1');
    assert.equal(liveStore.getSnapshot().subagentLive['del-1'].tool, 'code_run');
    const html = renderToStaticMarkup(
      React.createElement(
        SessionLiveProvider,
        { value: liveStore },
        React.createElement(Timeline, { snapshot: currentSnapshot }),
      ),
    );
    assert.match(html, new RegExp(`Older answer ${p}`));
    assert.match(html, /执行过程 FRESH1/);
  }

  // 4. Authoritative refresh() when run finishes MUST still clear live preview
  await lane.refresh();
  assert.equal(currentSnapshot.busy, false);
  assert.equal(liveStore.getSnapshot().live, null);
  assert.equal(liveStore.getSnapshot().subagentLive['del-1'], null);
});
