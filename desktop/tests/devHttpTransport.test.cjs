const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { SRC_ROOT, compileTsModule } = require('./helpers/bridgeTestHarness.cjs');

const { DevHttpBridgeTransport } = compileTsModule(
  path.join(SRC_ROOT, 'bridge/devHttpTransport.ts'),
  {},
);

class FakeEventSource {
  constructor(url) {
    this.url = url;
    this.closed = false;
    this.onmessage = null;
    this.onerror = null;
    FakeEventSource.instances.push(this);
  }
  emit(frame) {
    this.onmessage?.({ data: JSON.stringify(frame) });
  }
  close() {
    this.closed = true;
  }
}
FakeEventSource.instances = [];

test('DevHttpBridgeTransport unary call, error mapping, and abort cancellation', async () => {
  FakeEventSource.instances.length = 0;
  const requests = [];
  const fetchImpl = async (url, init) => {
    const body = JSON.parse(init.body);
    requests.push({ url, body });
    if (url.endsWith('/cancel')) {
      return { ok: true, status: 204, json: async () => ({}) };
    }
    if (body.op === 'sessions.list') {
      return {
        ok: true,
        status: 200,
        json: async () => ({ v: 2, kind: 'res', id: body.id, ok: true, result: { sessions: [], demo: true, features: {} } }),
      };
    }
    if (body.op === 'fail.op') {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          v: 2,
          kind: 'res',
          id: body.id,
          ok: false,
          error: { code: 'models/conflict', message: '版本已变更', retryable: false },
        }),
      };
    }
    return new Promise((_resolve, reject) => {
      init.signal?.addEventListener('abort', () => reject(new Error('aborted')));
    });
  };

  const transport = new DevHttpBridgeTransport({
    baseUrl: '/__nova_dev_bridge',
    fetchImpl,
    eventSourceCtor: FakeEventSource,
  });

  const list = await transport.call('sessions.list', {});
  assert.equal(list.demo, true);
  assert.equal(FakeEventSource.instances.length, 1);
  assert.equal(FakeEventSource.instances[0].url, '/__nova_dev_bridge/events');

  await assert.rejects(
    () => transport.call('fail.op', {}),
    err => err.isNovaBridgeError === true && err.code === 'models/conflict' && err.message === '版本已变更',
  );

  const ac = new AbortController();
  const pending = transport.call('slow.op', {}, { signal: ac.signal });
  ac.abort();
  await assert.rejects(
    () => pending,
    err => err.isNovaBridgeError === true && err.code === 'bridge/cancelled',
  );
  assert.ok(requests.some(r => r.url.endsWith('/cancel') && r.body.reason === 'user_aborted'));

  await transport.close();
  assert.equal(FakeEventSource.instances[0].closed, true);
});

test('DevHttpBridgeTransport streams SSE frames and forwards events / bridge_closed', async () => {
  FakeEventSource.instances.length = 0;
  const encoder = new TextEncoder();
  const fetchImpl = async (url, init) => {
    const body = JSON.parse(init.body);
    if (url.endsWith('/stream')) {
      const frames = [
        { v: 2, kind: 'stream_chunk', id: body.id, chunk_seq: 1, data: { stage: 'connecting' } },
        { v: 2, kind: 'stream_chunk', id: body.id, chunk_seq: 2, data: { stage: 'done', count: 3 } },
        { v: 2, kind: 'stream_end', id: body.id, ok: true },
      ];
      const payload = frames.map(f => `data: ${JSON.stringify(f)}\n\n`).join('');
      const stream = new ReadableStream({
        start(controller) {
          controller.enqueue(encoder.encode(payload));
          controller.close();
        },
      });
      return { ok: true, status: 200, body: stream };
    }
    return { ok: true, status: 204, json: async () => ({}) };
  };

  let fatalReason = '';
  const states = [];
  const events = [];
  const resyncs = [];
  const transport = new DevHttpBridgeTransport({
    fetchImpl,
    eventSourceCtor: FakeEventSource,
    onFatalClosed: reason => { fatalReason = reason; },
  });

  const unsub = transport.subscribe({
    onStateChange: s => states.push(s),
    onEvent: e => events.push(e),
    onResync: r => resyncs.push(r),
  });

  const chunks = [];
  for await (const chunk of transport.stream('models.probe_channel', { channel: 'demo' })) {
    chunks.push(chunk);
  }
  assert.deepEqual(chunks, [{ stage: 'connecting' }, { stage: 'done', count: 3 }]);

  const es = FakeEventSource.instances[0];
  es.emit({ v: 2, kind: 'hello_ack', epoch: 'ep-1', features: { projects: true } });
  es.emit({ v: 2, kind: 'event', epoch: 'ep-1', seq: 1, topic: 'models', event: 'changed', payload: { rev: 'r2' } });
  es.emit({ v: 2, kind: 'resync_required', epoch: 'ep-1', seq: 2, topics: ['*'], reason: 'queue_overflow' });
  es.emit({ v: 2, kind: 'bridge_closed', fatal: true, reason: 'python exited' });

  assert.equal(events.length, 1);
  assert.equal(events[0].topic, 'models');
  assert.equal(resyncs.length, 1);
  assert.equal(resyncs[0].reason, 'queue_overflow');
  assert.ok(states.some(s => s.kind === 'ready' && s.epoch === 'ep-1'));
  assert.ok(states.some(s => s.kind === 'closed' && s.fatal === true));
  assert.match(fatalReason, /python exited/);

  unsub();
  await transport.close();
});

test('DevHttpBridgeTransport rejects truncated stream EOF without stream_end without fatally closing transport', async () => {
  FakeEventSource.instances.length = 0;
  const encoder = new TextEncoder();
  let fatalCount = 0;
  const fetchImpl = async (url, init) => {
    const body = JSON.parse(init.body);
    if (url.endsWith('/stream')) {
      const payload = `data: ${JSON.stringify({ v: 2, kind: 'stream_chunk', id: body.id, chunk_seq: 1, data: { stage: 'connecting' } })}\n\n`;
      const stream = new ReadableStream({
        start(controller) {
          controller.enqueue(encoder.encode(payload));
          controller.close();
        },
      });
      return { ok: true, status: 200, body: stream };
    }
    if (url.endsWith('/call')) {
      return {
        ok: true,
        status: 200,
        json: async () => ({ v: 2, kind: 'res', id: body.id, ok: true, result: { ok: true } }),
      };
    }
    return { ok: true, status: 204, json: async () => ({}) };
  };

  const transport = new DevHttpBridgeTransport({
    fetchImpl,
    eventSourceCtor: FakeEventSource,
    onFatalClosed: () => { fatalCount += 1; },
  });

  const chunks = [];
  await assert.rejects(
    async () => {
      for await (const chunk of transport.stream('models.probe_channel', { channel: 'demo' })) {
        chunks.push(chunk);
      }
    },
    err => err.isNovaBridgeError === true && err.code === 'bridge/transport_closed' && err.retryable === true,
  );
  assert.deepEqual(chunks, [{ stage: 'connecting' }]);
  assert.equal(fatalCount, 0);

  // Subsequent normal calls continue working because a single truncated stream is non-fatal.
  const followUp = await transport.call('sessions.list', {});
  assert.deepEqual(followUp, { ok: true });
  await transport.close();
});

test('DevHttpBridgeTransport reports malformed SSE frames, supports trailing stream_end without newline, and keeps cancel semantics', async () => {
  FakeEventSource.instances.length = 0;
  const encoder = new TextEncoder();
  const cancels = [];
  let mode = 'malformed';

  const fetchImpl = async (url, init) => {
    const body = JSON.parse(init.body);
    if (url.endsWith('/cancel')) {
      cancels.push(body);
      return { ok: true, status: 204, json: async () => ({}) };
    }
    if (mode === 'malformed') {
      const payload = `data: {"v":2,"kind":"stream_chunk","id":"${body.id}","data":{"stage":"a"}}\n\ndata: {broken-json\n\n`;
      return {
        ok: true,
        status: 200,
        body: new ReadableStream({
          start(controller) {
            controller.enqueue(encoder.encode(payload));
            controller.close();
          },
        }),
      };
    }
    if (mode === 'no_trailing_newline') {
      const payload =
        `data: ${JSON.stringify({ v: 2, kind: 'stream_chunk', id: body.id, data: { stage: 'ok' } })}\n` +
        `data: ${JSON.stringify({ v: 2, kind: 'stream_end', id: body.id, ok: true, result: { total: 1 } })}`;
      return {
        ok: true,
        status: 200,
        body: new ReadableStream({
          start(controller) {
            controller.enqueue(encoder.encode(payload));
            controller.close();
          },
        }),
      };
    }
    // Hang open until cancelled
    return {
      ok: true,
      status: 200,
      body: new ReadableStream({
        start(controller) {
          controller.enqueue(
            encoder.encode(`data: ${JSON.stringify({ v: 2, kind: 'stream_chunk', id: body.id, data: { stage: 'first' } })}\n\n`),
          );
          init.signal?.addEventListener('abort', () => {
            try { controller.close(); } catch {}
          });
        },
      }),
    };
  };

  const transport = new DevHttpBridgeTransport({
    fetchImpl,
    eventSourceCtor: FakeEventSource,
  });

  // 1. Malformed SSE frame fails explicitly instead of silently completing
  await assert.rejects(
    async () => {
      for await (const _chunk of transport.stream('models.probe_channel', {})) {
        // drain
      }
    },
    err => err.isNovaBridgeError === true && err.code === 'bridge/internal',
  );

  // 2. stream_end at EOF without trailing newline still resolves final result cleanly
  mode = 'no_trailing_newline';
  const it = transport.stream('models.probe_channel', {})[Symbol.asyncIterator]();
  const first = await it.next();
  assert.deepEqual(first, { done: false, value: { stage: 'ok' } });
  const end = await it.next();
  assert.deepEqual(end, { done: true, value: { total: 1 } });

  // 3. AbortSignal reports bridge/cancelled (not transport_closed)
  mode = 'hang';
  const ac = new AbortController();
  const abortIter = transport.stream('models.probe_channel', {}, { signal: ac.signal })[Symbol.asyncIterator]();
  assert.deepEqual(await abortIter.next(), { done: false, value: { stage: 'first' } });
  ac.abort();
  await assert.rejects(
    () => abortIter.next(),
    err => err.isNovaBridgeError === true && err.code === 'bridge/cancelled',
  );
  assert.ok(cancels.some(c => c.reason === 'user_aborted'));

  // 4. Consumer early return() closes cleanly without throwing transport_closed
  const earlyIter = transport.stream('models.probe_channel', {})[Symbol.asyncIterator]();
  assert.deepEqual(await earlyIter.next(), { done: false, value: { stage: 'first' } });
  const ret = await earlyIter.return();
  assert.deepEqual(ret, { done: true, value: undefined });
  assert.ok(cancels.some(c => c.reason === 'consumer_closed'));

  await transport.close();
});
