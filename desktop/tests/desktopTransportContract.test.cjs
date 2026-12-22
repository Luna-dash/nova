/** Frame-level contract tests for real DesktopStdioTransport against minimal Tauri API stubs. */
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { SRC_ROOT, compileTsModule } = require('./helpers/bridgeTestHarness.cjs');

class FakeTauriChannel {
  constructor() {
    this.onmessage = null;
  }
  emit(frame) {
    if (typeof this.onmessage === 'function') {
      this.onmessage(frame);
    }
  }
}

function createTransportHarness(invokeHandler) {
  const eventHandlers = new Map();
  let unlistenCalls = 0;
  const invokeCalls = [];

  const tauriCore = {
    Channel: FakeTauriChannel,
    async invoke(cmd, payload) {
      invokeCalls.push({ cmd, payload });
      if (typeof invokeHandler === 'function') {
        return await invokeHandler(cmd, payload);
      }
      throw new Error(`Unhandled Tauri invoke command: ${cmd}`);
    },
  };

  const tauriEvent = {
    async listen(eventName, handler) {
      eventHandlers.set(eventName, handler);
      return () => {
        unlistenCalls += 1;
        if (eventHandlers.get(eventName) === handler) {
          eventHandlers.delete(eventName);
        }
      };
    },
  };

  const mod = compileTsModule(path.join(SRC_ROOT, 'bridge/desktopTransport.ts'), {
    '@tauri-apps/api/core': tauriCore,
    '@tauri-apps/api/event': tauriEvent,
  });

  const prevWindow = globalThis.window;
  globalThis.window = { __TAURI_INTERNALS__: {} };

  return {
    DesktopStdioTransport: mod.DesktopStdioTransport,
    invokeCalls,
    emitBridgeEvent(frame) {
      const fn = eventHandlers.get('nova-bridge-event');
      if (fn) fn({ payload: frame });
    },
    get unlistenCalls() {
      return unlistenCalls;
    },
    restore() {
      if (prevWindow === undefined) {
        delete globalThis.window;
      } else {
        globalThis.window = prevWindow;
      }
    },
  };
}

test('DesktopStdioTransport: bridge_hello handshake, events, resync, and close cleanup', async () => {
  const h = createTransportHarness(async (cmd) => {
    if (cmd === 'bridge_hello') {
      return {
        v: 2,
        kind: 'hello_ack',
        epoch: 'ep-42',
        features: { projects: true, automation: false },
      };
    }
    throw new Error(`Unhandled Tauri invoke command: ${cmd}`);
  });

  try {
    const transport = new h.DesktopStdioTransport();
    const states = [];
    const events = [];
    const resyncs = [];
    const unsub = transport.subscribe({
      onStateChange: s => states.push(s),
      onEvent: e => events.push(e),
      onResync: r => resyncs.push(r),
    });

    await new Promise(r => setImmediate(r));
    assert.equal(h.invokeCalls[0].cmd, 'bridge_hello');
    assert.deepEqual(states[0], { kind: 'connecting' });
    assert.deepEqual(states[1], {
      kind: 'ready',
      epoch: 'ep-42',
      features: { projects: true, automation: false },
    });

    h.emitBridgeEvent({
      v: 2,
      kind: 'event',
      epoch: 'ep-42',
      seq: 7,
      topic: 'models',
      event: 'changed',
      payload: { revision: 'rev-1' },
    });
    assert.equal(events.length, 1);
    assert.equal(events[0].topic, 'models');
    assert.equal(events[0].seq, 7);

    h.emitBridgeEvent({
      v: 2,
      kind: 'resync_required',
      epoch: 'ep-42',
      seq: 8,
      topics: ['sessions.list'],
      reason: 'history_gap',
    });
    assert.equal(resyncs.length, 1);
    assert.deepEqual(resyncs[0].topics, ['sessions.list']);

    unsub();
    await transport.close();
    assert.equal(h.unlistenCalls, 1);
  } finally {
    h.restore();
  }
});

test('DesktopStdioTransport: bridge_call payload, structured NovaBridgeError, and unknown command rejection', async () => {
  const h = createTransportHarness(async (cmd, payload) => {
    if (cmd === 'bridge_hello') {
      return { v: 2, kind: 'hello_ack', epoch: 'ep-1', features: {} };
    }
    if (cmd === 'bridge_call') {
      if (payload.op === 'sessions.list') {
        return { sessions: [{ id: 's1' }], demo: false, features: {} };
      }
      if (payload.op === 'models.save_profile') {
        throw {
          code: 'models/config_conflict',
          message: '配置已过期',
          retryable: false,
          field_errors: { revision: 'stale' },
        };
      }
      throw new Error(`Unhandled op: ${payload.op}`);
    }
    throw new Error(`Unhandled Tauri invoke command: ${cmd}`);
  });

  try {
    const transport = new h.DesktopStdioTransport();
    const res = await transport.call(
      'sessions.list',
      { limit: 20 },
      { timeoutMs: 5000, idempotencyKey: 'idem-1' },
    );
    assert.equal(res.sessions.length, 1);
    const callInv = h.invokeCalls.find(c => c.cmd === 'bridge_call');
    assert.equal(callInv.payload.op, 'sessions.list');
    assert.deepEqual(callInv.payload.args, { limit: 20 });
    assert.equal(callInv.payload.timeoutMs, 5000);
    assert.equal(callInv.payload.idempotencyKey, 'idem-1');

    await assert.rejects(
      () => transport.call('models.save_profile', {}),
      err => err.code === 'models/config_conflict' && err.fieldErrors?.revision === 'stale',
    );

    await assert.rejects(
      () => transport.call('unknown.op', {}),
      err => err.message.includes('Unhandled op: unknown.op'),
    );
  } finally {
    h.restore();
  }
});

test('DesktopStdioTransport: bridge_stream yields chunks, returns final result, and propagates stream errors', async () => {
  const h = createTransportHarness(async (cmd, payload) => {
    if (cmd === 'bridge_hello') {
      return { v: 2, kind: 'hello_ack', epoch: 'ep-1', features: {} };
    }
    if (cmd === 'bridge_stream') {
      const ch = payload.onFrame;
      queueMicrotask(() => {
        if (payload.op === 'models.probe_channel') {
          ch.emit({ v: 2, kind: 'stream_chunk', id: payload.id, chunk_seq: 1, data: { stage: 'connecting' } });
          ch.emit({ v: 2, kind: 'stream_chunk', id: payload.id, chunk_seq: 2, data: { stage: 'done', count: 3 } });
          ch.emit({ v: 2, kind: 'stream_end', id: payload.id, ok: true, result: { total: 3 } });
        } else {
          ch.emit({
            v: 2,
            kind: 'stream_end',
            id: payload.id,
            ok: false,
            error: { code: 'models/probe_unreachable', message: '无法连接', retryable: true },
          });
        }
      });
      return payload.id;
    }
    throw new Error(`Unhandled Tauri invoke command: ${cmd}`);
  });

  try {
    const transport = new h.DesktopStdioTransport();
    const iter = transport.stream('models.probe_channel', { channel: 'openai' })[Symbol.asyncIterator]();
    const chunks = [];
    let finalVal;
    while (true) {
      const step = await iter.next();
      if (step.done) {
        finalVal = step.value;
        break;
      }
      chunks.push(step.value);
    }
    assert.deepEqual(chunks, [{ stage: 'connecting' }, { stage: 'done', count: 3 }]);
    assert.deepEqual(finalVal, { total: 3 });

    const errIter = transport.stream('models.probe_fail', {})[Symbol.asyncIterator]();
    await assert.rejects(
      () => errIter.next(),
      err => err.code === 'models/probe_unreachable' && err.retryable === true,
    );
  } finally {
    h.restore();
  }
});

test('DesktopStdioTransport: AbortSignal and early consumer break send bridge_cancel', async () => {
  let rejectPendingCall;
  const h = createTransportHarness(async (cmd, payload) => {
    if (cmd === 'bridge_hello') {
      return { v: 2, kind: 'hello_ack', epoch: 'ep-1', features: {} };
    }
    if (cmd === 'bridge_call') {
      return await new Promise((_resolve, reject) => {
        rejectPendingCall = reject;
      });
    }
    if (cmd === 'bridge_stream') {
      const ch = payload.onFrame;
      queueMicrotask(() => {
        ch.emit({ v: 2, kind: 'stream_chunk', id: payload.id, chunk_seq: 1, data: { n: 1 } });
      });
      return payload.id;
    }
    if (cmd === 'bridge_cancel') {
      return null;
    }
    throw new Error(`Unhandled Tauri invoke command: ${cmd}`);
  });

  try {
    const transport = new h.DesktopStdioTransport();

    // 1. Unary call cancellation via AbortSignal
    const callAc = new AbortController();
    const pending = transport.call('sessions.compact', { session: 's1' }, { signal: callAc.signal });
    callAc.abort();
    rejectPendingCall({ code: 'bridge/cancelled', message: '操作已取消', retryable: false });
    await assert.rejects(() => pending, err => err.code === 'bridge/cancelled');
    const callCancel = h.invokeCalls.find(c => c.cmd === 'bridge_cancel' && c.payload.reason === 'user_aborted');
    assert.ok(callCancel, 'Expected bridge_cancel for aborted unary call');

    // 2. Stream cancellation via AbortSignal
    const streamAc = new AbortController();
    const sIter = transport.stream('models.probe_channel', {}, { signal: streamAc.signal })[Symbol.asyncIterator]();
    const first = await sIter.next();
    assert.deepEqual(first, { done: false, value: { n: 1 } });
    const nextPromise = sIter.next();
    streamAc.abort();
    await assert.rejects(() => nextPromise, err => err.code === 'bridge/cancelled');
    const streamCancels = h.invokeCalls.filter(c => c.cmd === 'bridge_cancel');
    assert.equal(streamCancels.length, 2);

    // 3. Stream early consumer break (return()) sends consumer_closed
    const sIter2 = transport.stream('models.probe_channel', {})[Symbol.asyncIterator]();
    await sIter2.next();
    await sIter2.return();
    const consumerCancel = h.invokeCalls.find(c => c.cmd === 'bridge_cancel' && c.payload.reason === 'consumer_closed');
    assert.ok(consumerCancel, 'Expected bridge_cancel with consumer_closed on early break');
  } finally {
    h.restore();
  }
});

test('DesktopStdioTransport: fatal bridge_closed latches closed state and blocks subsequent calls', async () => {
  const h = createTransportHarness(async (cmd) => {
    if (cmd === 'bridge_hello') {
      return { v: 2, kind: 'hello_ack', epoch: 'ep-1', features: {} };
    }
    throw new Error(`Unhandled Tauri invoke command: ${cmd}`);
  });

  try {
    const fatalReasons = [];
    const states = [];
    const transport = new h.DesktopStdioTransport({
      onFatalClosed: reason => fatalReasons.push(reason),
    });
    transport.subscribe({ onStateChange: s => states.push(s) });
    await new Promise(r => setImmediate(r));

    h.emitBridgeEvent({ v: 2, kind: 'bridge_closed', fatal: true, reason: 'Python EOF' });
    h.emitBridgeEvent({ v: 2, kind: 'bridge_closed', fatal: true, reason: 'duplicate' });
    assert.equal(fatalReasons.length, 1);
    assert.match(fatalReasons[0], /bridge_closed: Python EOF/);
    assert.equal(states[states.length - 1].kind, 'closed');

    const beforeCount = h.invokeCalls.length;
    await assert.rejects(
      () => transport.call('sessions.list', {}),
      err => err.code === 'bridge/transport_closed',
    );
    const closedStream = transport.stream('models.probe_channel', {})[Symbol.asyncIterator]();
    await assert.rejects(
      () => closedStream.next(),
      err => err.code === 'bridge/transport_closed',
    );
    assert.equal(h.invokeCalls.length, beforeCount, 'Closed transport must not invoke Rust again');
  } finally {
    h.restore();
  }
});

test('DesktopStdioTransport: 6C-04 host stream_end timeout rejects without closing transport, and pre-resolve abort re-sends cancel', async () => {
  let resolveSlowStream;
  const h = createTransportHarness(async (cmd, payload) => {
    if (cmd === 'bridge_hello') {
      return { v: 2, kind: 'hello_ack', epoch: 'ep-1', features: {} };
    }
    if (cmd === 'bridge_stream') {
      if (payload.op === 'models.probe_channel') {
        const ch = payload.onFrame;
        queueMicrotask(() => {
          ch.emit({
            v: 2,
            kind: 'stream_end',
            id: payload.id,
            ok: false,
            error: { code: 'bridge/timeout', message: 'Python 流式请求超时或连接中断。', retryable: true },
          });
        });
        return payload.id;
      }
      return await new Promise(resolve => {
        resolveSlowStream = () => resolve(payload.id);
      });
    }
    if (cmd === 'bridge_cancel') {
      return null;
    }
    throw new Error(`Unhandled Tauri invoke command: ${cmd}`);
  });

  try {
    const fatalReasons = [];
    const transport = new h.DesktopStdioTransport({
      onFatalClosed: reason => fatalReasons.push(reason),
    });

    // 1) Host-side stream timeout delivers bridge/timeout error and does not latch transport closed.
    const timedIter = transport.stream('models.probe_channel', {}, { timeoutMs: 1000 })[Symbol.asyncIterator]();
    await assert.rejects(
      () => timedIter.next(),
      err => err.code === 'bridge/timeout' && err.retryable === true,
    );
    assert.equal(fatalReasons.length, 0);

    // 2) Aborting while invoke('bridge_stream') is still pending re-issues bridge_cancel once invoke resolves.
    const ac = new AbortController();
    const pendingIter = transport.stream('slow.stream', {}, { signal: ac.signal })[Symbol.asyncIterator]();
    const nextPromise = pendingIter.next();
    ac.abort();
    await assert.rejects(() => nextPromise, err => err.code === 'bridge/cancelled');
    const cancelsBeforeResolve = h.invokeCalls.filter(c => c.cmd === 'bridge_cancel').length;
    assert.equal(cancelsBeforeResolve, 1);

    resolveSlowStream();
    await new Promise(r => setImmediate(r));
    const cancelsAfterResolve = h.invokeCalls.filter(c => c.cmd === 'bridge_cancel').length;
    assert.equal(cancelsAfterResolve, 2);
  } finally {
    h.restore();
  }
});
