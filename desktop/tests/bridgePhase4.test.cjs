/** Phase 4 frontend verification: NovaLinkBridgeTransport, novalinkTypes drift guard, and built workload bundle. */
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { SRC_ROOT, compileTsModule, createReactStub } = require('./helpers/bridgeTestHarness.cjs');

function loadPhase4Modules() {
  const mocks = {
    react: createReactStub(),
    '@tauri-apps/api/core': { invoke: async () => ({}), Channel: class {} },
    '@tauri-apps/api/event': { listen: async () => () => {} },
  };
  const cache = new Map();
  const transport = compileTsModule(path.join(SRC_ROOT, 'bridge/transport.ts'), mocks, cache);
  const nlTransport = compileTsModule(path.join(SRC_ROOT, 'bridge/novalinkTransport.ts'), mocks, cache);
  const client = compileTsModule(path.join(SRC_ROOT, 'bridge/client.ts'), mocks, cache);
  const domainStore = compileTsModule(path.join(SRC_ROOT, 'bridge/domainStore.ts'), mocks, cache);
  return { ...transport, ...nlTransport, ...client, ...domainStore };
}

function makeFakeContext(overrides = {}) {
  const calls = [];
  const eventHandlers = new Set();
  const resyncHandlers = new Set();
  const streams = [];

  const transport = {
    nodeId: 'aaaaaaaaaaaaaaaaaaaaaaaa',
    workloadId: 'nova',
    manifest: null,
    workload: { id: 'nova', title: 'NOVA', kind: 'react-package', capabilities: ['bridge_v2'] },
    assetUrl: p => p,
    peekCache: () => null,
    async readSnapshot(p, opts) {
      calls.push({ kind: 'readSnapshot', path: p, opts });
      if (overrides.readSnapshot) return overrides.readSnapshot(p, opts);
      return null;
    },
    invalidateCache() {},
    async request(p, opts) {
      calls.push({ kind: 'request', path: p, opts });
      return overrides.request ? overrides.request(p, opts) : { ok: true, result: {} };
    },
    async get(p, opts) {
      calls.push({ kind: 'get', path: p, opts });
      return overrides.get ? overrides.get(p, opts) : { ok: true, result: {} };
    },
    async post(p, body, opts) {
      calls.push({ kind: 'post', path: p, body, opts });
      return overrides.post ? overrides.post(p, body, opts) : { ok: true, result: {} };
    },
    async put(p, body, opts) { return { p, body, opts }; },
    async patch(p, body, opts) { return { p, body, opts }; },
    async del(p, opts) { return { p, opts }; },
    openStream(subpath, handlers) {
      let isConnected = false;
      const sent = [];
      let closedCount = 0;
      const sub = {
        subpath,
        handlers,
        sent,
        get closedCount() { return closedCount; },
        get connected() { return isConnected; },
        open() {
          if (overrides.autoConnect !== false) {
            isConnected = true;
            // Deliberately emit a non-Chinese state label to prove transport checks sub.connected, not '实时'!
            handlers.onState?.('OPEN_CUSTOM_LABEL');
          }
        },
        triggerOpen() {
          isConnected = true;
          handlers.onState?.('READY');
        },
        triggerMessage(text) {
          handlers.onMessage(text);
        },
        triggerDisconnect() {
          isConnected = false;
          handlers.onDisconnect?.();
        },
        send(text) {
          sent.push(text);
          overrides.onWsSend?.(text, sub);
        },
        sendBinary() {},
        probe() {},
        close() {
          closedCount += 1;
          isConnected = false;
        },
      };
      streams.push(sub);
      return sub;
    },
    openSSE() { return { active: false, close() {} }; },
    async uploadResumable() { return { upload_id: 'u1', name: 'a.txt', size: 1 }; },
    abortBackgroundReads() {},
  };

  const ctx = {
    nodeId: 'aaaaaaaaaaaaaaaaaaaaaaaa',
    workload: { id: 'nova', title: 'NOVA', kind: 'react-package', capabilities: ['bridge_v2'] },
    manifest: { schema: 3, host_kind: 'nova', host_version: '3.0.0', transport_features: [], workloads: [], direct_routes: [] },
    transport,
    onEvent(fn) {
      eventHandlers.add(fn);
      return () => eventHandlers.delete(fn);
    },
    onResync(fn) {
      resyncHandlers.add(fn);
      return () => resyncHandlers.delete(fn);
    },
    shell: {
      notify() {},
      async confirm() { return true; },
      navigateWorkload() {},
      getTheme: () => 'light',
      onThemeChange: () => () => {},
    },
  };

  return {
    ctx,
    calls,
    streams,
    emitEvent(evt) { for (const fn of eventHandlers) fn(evt); },
    async emitResync(info) {
      for (const fn of resyncHandlers) await fn(info);
    },
  };
}

test('NovaLinkBridgeTransport encodes canonical GET queries, guards 320-char snapshots, and falls back to POST > 2048 chars with retry', async () => {
  const { NovaLinkBridgeTransport, canonicalStringify, buildBridgeQueryPath } = loadPhase4Modules();

  assert.equal(canonicalStringify({ b: 2, a: 1, c: undefined }), '{"a":1,"b":2}');
  assert.equal(buildBridgeQueryPath('sessions.list', {}), '/bridge/query/sessions.list');

  let postAttempts = 0;
  const fake = makeFakeContext({
    get: async () => ({ ok: true, result: { sessions: [], demo: false } }),
    readSnapshot: async () => ({ data: { ok: true, result: { sessions: [{ id: 's1' }], demo: false } }, at: 1 }),
    post: async () => {
      postAttempts += 1;
      if (postAttempts === 1) {
        const err = new Error('Bad Gateway');
        err.status = 502;
        throw err;
      }
      return { ok: true, result: { entries: [], health: null, workspace: null, warning: '' } };
    },
  });

  const tr = new NovaLinkBridgeTransport(fake.ctx);

  // Short query -> GET + snapshot allowed (<= 320 chars).
  const snapOk = await tr.readQuerySnapshot('sessions.list', {});
  assert.equal(snapOk.data.sessions[0].id, 's1');
  assert.equal(fake.calls.filter(c => c.kind === 'readSnapshot').length, 1);

  // Snapshot > 320 chars is skipped locally without calling readSnapshot.
  const snapSkipped = await tr.readQuerySnapshot('sessions.snapshot', { session: 'x'.repeat(300) });
  assert.equal(snapSkipped, null);
  assert.equal(fake.calls.filter(c => c.kind === 'readSnapshot').length, 1);

  // Query > 2048 chars automatically falls back to POST /bridge/query/<op> and retries once on 502.
  const hugeQuery = 'a'.repeat(2400);
  const res = await tr.call('sessions.snapshot', { session: hugeQuery }, { timeoutMs: 10000 });
  assert.ok(res);
  assert.equal(postAttempts, 2);
  const postCall = fake.calls.find(c => c.kind === 'post');
  assert.equal(postCall.path, '/bridge/query/sessions.snapshot');

  await tr.close();
});

test('NovaLinkBridgeTransport sends standard Idempotency-Key, unwraps errors from payload.error, and separates tab-switch cancel from timeout', async () => {
  const { NovaLinkBridgeTransport, isNovaBridgeError } = loadPhase4Modules();
  let now = 1000;
  const fake = makeFakeContext({
    post: async (p, _body, opts) => {
      if (p === '/bridge/call/sessions.create') {
        assert.equal(opts.headers['Idempotency-Key'], 'idem-abc');
        assert.equal(opts.headers['X-Idempotency-Key'], undefined);
        return { ok: true, result: { session: { id: 'created-1' } } };
      }
      if (p === '/bridge/call/sessions.rename') {
        // Simulate transport.js:244 turning error object into "[object Object]" while keeping payload!
        const err = new Error('[object Object]');
        err.status = 409;
        err.payload = { ok: false, error: { code: 'session/busy', message: '会话正忙', retryable: true } };
        throw err;
      }
      return { broken: true };
    },
    get: async (p) => {
      if (p.includes('models.get_state')) {
        // Tab-switch abort after only 200ms of a 10000ms request -> bridge/cancelled (NOT bridge/timeout)
        now += 200;
        const err = Object.assign(new Error('aborted'), { name: 'AbortError', syncRead: true });
        throw err;
      }
      // Real timeout after 10000ms -> bridge/timeout
      now += 10000;
      const err = Object.assign(new Error('aborted'), { name: 'AbortError', syncRead: true });
      throw err;
    },
  });

  const tr = new NovaLinkBridgeTransport(fake.ctx, { clock: () => now });

  // 1. Standard Idempotency-Key header
  const created = await tr.call('sessions.create', { workspace: '' }, { idempotencyKey: 'idem-abc' });
  assert.equal(created.session.id, 'created-1');

  // 2. Structured NovaError reconstructed cleanly from payload.error
  await assert.rejects(
    () => tr.call('sessions.rename', { session: 's1', title: 'x' }),
    err => isNovaBridgeError(err) && err.code === 'session/busy' && err.message === '会话正忙' && err.retryable === true,
  );

  // 3. Malformed wrapper -> bridge/output_drift
  await assert.rejects(
    () => tr.call('sessions.delete', { session: 's1' }),
    err => isNovaBridgeError(err) && err.code === 'bridge/output_drift',
  );

  // 4. Background tab-switch abort -> bridge/cancelled
  await assert.rejects(
    () => tr.call('models.get_state', {}, { timeoutMs: 10000, background: true }),
    err => isNovaBridgeError(err) && err.code === 'bridge/cancelled',
  );

  // 5. Real timeout -> bridge/timeout
  await assert.rejects(
    () => tr.call('sessions.list', {}, { timeoutMs: 10000, background: true }),
    err => isNovaBridgeError(err) && err.code === 'bridge/timeout' && err.retryable === true,
  );

  await tr.close();
});

test('NovaLinkBridgeTransport streams over /bridge-rpc?share=0 with sub.connected readiness, cancel, disconnect teardown, and hidden fast-fail', async () => {
  const { NovaLinkBridgeTransport, isNovaBridgeError } = loadPhase4Modules();

  // 1. document.hidden fast-fails immediately without opening a socket.
  const hiddenFake = makeFakeContext();
  const hiddenTr = new NovaLinkBridgeTransport(hiddenFake.ctx, { documentRef: { hidden: true } });
  await assert.rejects(async () => {
    for await (const _chunk of hiddenTr.stream('models.probe_channel', {})) {
      // unreachable
    }
  }, err => isNovaBridgeError(err) && err.code === 'bridge/cancelled');
  assert.equal(hiddenFake.streams.length, 0);

  // 2. Normal ordered chunks + AbortSignal cancel + disconnect closes socket cleanly.
  const fake = makeFakeContext({
    onWsSend(raw, sub) {
      const frame = JSON.parse(raw);
      if (frame.kind === 'stream_open' && frame.args.mode === 'ok') {
        queueMicrotask(() => {
          sub.triggerMessage(JSON.stringify({ v: 2, kind: 'stream_chunk', id: frame.id, chunk_seq: 1, data: { n: 1 } }));
          sub.triggerMessage(JSON.stringify({ v: 2, kind: 'stream_chunk', id: frame.id, chunk_seq: 2, data: { n: 2 } }));
          sub.triggerMessage(JSON.stringify({ v: 2, kind: 'stream_end', id: frame.id, ok: true, result: null }));
        });
      }
    },
  });
  const tr = new NovaLinkBridgeTransport(fake.ctx);

  const chunks = [];
  for await (const ch of tr.stream('models.probe_channel', { mode: 'ok' })) {
    chunks.push(ch.n);
  }
  assert.deepEqual(chunks, [1, 2]);
  assert.equal(fake.streams[0].subpath, '/bridge-rpc');
  assert.equal(fake.streams[0].handlers.share, false);

  // Oversized upstream frame (> 60,000 chars) rejected before sending.
  await assert.rejects(async () => {
    for await (const _ch of tr.stream('models.probe_channel', { blob: 'z'.repeat(65000) })) {
      // unreachable
    }
  }, err => isNovaBridgeError(err) && err.code === 'bridge/invalid_args');

  // Disconnect rejects active stream synchronously AND calls sub.close() to stop futile reconnects.
  const pendingIter = tr.stream('models.probe_channel', { mode: 'hang' })[Symbol.asyncIterator]();
  const nextPromise = pendingIter.next();
  await new Promise(r => setImmediate(r));
  fake.streams[0].triggerDisconnect();
  await assert.rejects(() => nextPromise, err => isNovaBridgeError(err) && err.code === 'bridge/transport_closed');
  assert.ok(fake.streams[0].closedCount >= 1);

  await tr.close();
});

test('NovaLinkBridgeTransport subscribe normalizes events and aggregates onResync with Promise.allSettled', async () => {
  const { NovaLinkBridgeTransport } = loadPhase4Modules();
  const fake = makeFakeContext();
  const tr = new NovaLinkBridgeTransport(fake.ctx);

  const seen = [];
  let resync1 = 0;
  let resync2 = 0;

  tr.subscribe({
    onEvent: ev => seen.push(`${ev.topic}:${ev.event}`),
    onResync: async () => { resync1 += 1; throw new Error('store-1 failed'); },
  });
  tr.subscribe({
    onResync: async () => { resync2 += 1; },
  });

  // Foreign workload event is ignored.
  fake.emitEvent({ workload: 'agy', topic: 'rooms', event: 'room.updated', data: {} });
  // Session and domain events normalize cleanly.
  fake.emitEvent({ workload: 'nova', topic: 'session', event: 'session.runtime', data: { session_id: 's-42' } });
  fake.emitEvent({ workload: 'nova', topic: 'sessions', event: 'session.changed', data: { session_id: 's-42' } });
  fake.emitEvent({ workload: 'nova', topic: 'models', event: 'models.updated', data: { revision: 'r2' } });

  assert.deepEqual(seen, [
    'sessions.list:session.runtime',
    'session.s-42:session.runtime',
    'sessions.list:session.changed',
    'session.s-42:session.changed',
    'models:models.updated',
  ]);

  // onResync runs ALL subscribers via Promise.allSettled, then rethrows the first error.
  await assert.rejects(
    () => fake.emitResync({ reason: 'history_gap', current_epoch: 'ep-2', current_seq: 9 }),
    /store-1 failed/,
  );
  assert.equal(resync1, 1);
  assert.equal(resync2, 1);

  await tr.close();
});

test('novalinkTypes.ts stays in sync with adjacent NovaLink @novalink/client types.d.ts', () => {
  const upstreamPath = path.resolve(SRC_ROOT, '../../../NovaLink/packages/novalink-client/src/types.d.ts');
  if (!fs.existsSync(upstreamPath)) {
    return; // Skip cleanly in standalone environments without adjacent NovaLink repo.
  }
  const upstream = fs.readFileSync(upstreamPath, 'utf8');
  const local = fs.readFileSync(path.join(SRC_ROOT, 'bridge/novalinkTypes.ts'), 'utf8');
  const ifaceNames = src => [...src.matchAll(/export interface ([A-Za-z0-9_]+)/g)].map(m => m[1]);
  for (const name of ifaceNames(upstream)) {
    assert.ok(local.includes(`export interface ${name}`), `novalinkTypes.ts drifted: missing interface ${name}`);
  }
});

test('Built src/nova/novalink_web/nova-workload.js exports WorkloadPlugin with scoped CSS and zero @tauri-apps/* leaks', async () => {
  const bundlePath = path.resolve(SRC_ROOT, '../../src/nova/novalink_web/nova-workload.js');
  const agyPath = path.resolve(SRC_ROOT, '../../src/nova/novalink_web/nova-agy-workload.js');
  assert.ok(fs.existsSync(bundlePath), `Missing built workload bundle: ${bundlePath}`);
  assert.ok(fs.existsSync(agyPath), 'build:workload must preserve sibling nova-agy-workload.js');

  const source = fs.readFileSync(bundlePath, 'utf8');
  assert.equal(source.includes('@tauri-apps/'), false, 'Remote workload bundle must never contain @tauri-apps/*');
  assert.match(source, /\.nl-workload-mount\[data-workload-id=["']?nova["']?\]/, 'CSS must be scoped to NOVA workload root');
  assert.equal(/(?:^|[}\s])html\s*,\s*body\s*\{/.test(source), false, 'Remote workload CSS must not reset Shell html/body');
  assert.match(source, /加载更早历史消息/);
  assert.match(source, /\/upload\/chunked/);
  assert.match(source, /\/projects/);
  assert.match(source, /重命名会话/);

  const mod = await import(pathToFileURL(bundlePath).href);
  assert.equal(typeof mod.mount, 'function');
  assert.equal(typeof mod.default?.mount, 'function');
});
