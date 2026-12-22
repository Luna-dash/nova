const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { SRC_ROOT, compileTsModule } = require('./helpers/bridgeTestHarness.cjs');

function loadTransportAndApi(invoke) {
  const cache = new Map();
  const mocks = {
    '@tauri-apps/api/core': { invoke, Channel: class Channel {} },
    '@tauri-apps/api/event': { listen: async () => () => {} },
    '@tauri-apps/api/webview': { getCurrentWebview: () => ({ onDragDropEvent: async () => () => {} }) },
  };
  const api = compileTsModule(path.join(SRC_ROOT, 'api.ts'), mocks, cache);
  const { DesktopStdioTransport } = compileTsModule(path.join(SRC_ROOT, 'bridge/desktopTransport.ts'), mocks, cache);
  const transport = new DesktopStdioTransport({ onFatalClosed: reason => api.markBridgeClosed(reason) });
  return { api, transport };
}

test('ordinary failures and uncertain timeouts do not close the bridge', async () => {
  let calls = 0;
  const { api, transport } = loadTransportAndApi(async () => {
    if (++calls === 1) {
      throw { code: 'bridge/timeout', message: 'Python 请求超时或连接中断；操作可能已接纳', retryable: true };
    }
    return { sessions: [] };
  });
  let notices = 0;
  api.onBridgeClosed(() => notices++);
  await assert.rejects(transport.call('sessions.list', {}), err => err.code === 'bridge/timeout');
  assert.equal(api.bridgeClosed(), false);
  assert.deepEqual(await transport.call('sessions.list', {}), { sessions: [] });
  assert.equal(notices, 0);
});

test('terminal failure notifies, latches and blocks every later request without replay', async () => {
  let calls = 0;
  const { api, transport } = loadTransportAndApi(async () => {
    calls++;
    throw { code: 'bridge/transport_closed', message: 'bridge_closed: Python exited', retryable: false };
  });
  let notices = 0;
  api.onBridgeClosed(() => notices++);
  await assert.rejects(
    transport.call('sessions.send', { session: 's', text: 'one' }),
    err => err.code === 'bridge/transport_closed',
  );
  assert.equal(api.bridgeClosed(), true);
  assert.equal(notices, 1);
  let late = '';
  const unsubscribe = api.onBridgeClosed(message => { late = message; });
  unsubscribe();
  assert.match(late, /^bridge_closed:/);
  for (const op of [
    'sessions.send', 'sessions.approve', 'sessions.answer', 'sessions.stop',
    'sessions.continue', 'sessions.resume_queue', 'sessions.list', 'bridge.receipt',
  ]) {
    await assert.rejects(transport.call(op, { session: 's' }), err => err.code === 'bridge/transport_closed');
  }
  assert.equal(calls, 1);
  assert.equal(notices, 1);
});

test('startup notices allow only exact error codes and preserve the runtime fallback', () => {
  const { api } = loadTransportAndApi(async () => {});
  for (const [code, clue] of Object.entries({ root: 'NOVA_ROOT', data: 'NOVA_DATA_DIR', python: 'NOVA_PYTHON', home_locked: '锁定', backend: 'desktop-stderr.log' })) {
    assert.ok(api.startupFailureNotice(`bridge_closed: startup/${code}`).includes(clue));
  }
  for (const reason of ['Python 服务已退出', 'startup/home_locked: private', 'startup/unknown']) {
    assert.equal(api.startupFailureNotice(`bridge_closed: ${reason}`), '');
  }
});
