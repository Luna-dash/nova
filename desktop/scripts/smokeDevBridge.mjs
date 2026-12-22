/**
 * Lightweight live smoke check for the Vite dev-only browser preview bridge.
 *
 * Verifies in one fast run (~4s):
 *   1. Real Vite dev server serves index.html and transforms /src/main.tsx without errors.
 *   2. /__nova_dev_bridge/hello boots real `python -m nova.desktop --desktop-demo` (isolated temp dir).
 *   3. Unary calls `sessions.list`, `models.get_state`, `sessions.create`, and `sessions.send` succeed.
 *   4. SSE stream `/__nova_dev_bridge/events` delivers initial `hello_ack` over text/event-stream.
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';

const desktopDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

function listDevBridgeTempDirs() {
  return new Set(
    fs.readdirSync(os.tmpdir()).filter(name => name.startsWith('nova-dev-bridge-')),
  );
}

async function postJson(baseUrl, route, body) {
  const res = await fetch(`${baseUrl}${route}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const payload = await res.json();
  return { status: res.status, payload };
}

async function main() {
  const tempDirsBefore = listDevBridgeTempDirs();
  const server = await createServer({
    root: desktopDir,
    configFile: path.join(desktopDir, 'vite.config.ts'),
    server: { host: '127.0.0.1', port: 0, strictPort: false },
    optimizeDeps: { noDiscovery: true },
    logLevel: 'error',
  });

  try {
    await server.listen();
    const addr = server.httpServer?.address();
    assert.ok(addr && typeof addr === 'object', 'Expected bound HTTP server address');
    const baseUrl = `http://127.0.0.1:${addr.port}`;

    // 1. HTML entry & TSX transform of real frontend entrypoint
    const htmlRes = await fetch(`${baseUrl}/`);
    assert.equal(htmlRes.status, 200);
    const html = await htmlRes.text();
    assert.match(html, /id="root"/);

    const entryRes = await fetch(`${baseUrl}/src/main.tsx`);
    assert.equal(entryRes.status, 200);
    const entryJs = await entryRes.text();
    assert.match(entryJs, /createRoot/);

    for (const uiPath of ['/src/components/settings/StorageSettings.tsx', '/src/components/sessions/TrashDialog.tsx']) {
      const uiRes = await fetch(`${baseUrl}${uiPath}`);
      assert.equal(uiRes.status, 200, `Expected Vite transform 200 for ${uiPath}`);
    }

    // 2. Real Python nova-bridge-2 handshake
    const helloRes = await fetch(`${baseUrl}/__nova_dev_bridge/hello`);
    assert.equal(helloRes.status, 200);
    const hello = await helloRes.json();
    assert.equal(hello.kind, 'hello_ack');
    assert.ok(typeof hello.epoch === 'string' && hello.epoch.length > 0, 'Expected non-empty epoch');

    // 3. Seeded models + demo session round-trip
    const listCall = await postJson(baseUrl, '/__nova_dev_bridge/call', {
      id: 'smoke-list-1',
      op: 'sessions.list',
      args: {},
    });
    assert.equal(listCall.status, 200);
    assert.equal(listCall.payload.ok, true);
    assert.equal(listCall.payload.result.demo, true);
    assert.ok(Array.isArray(listCall.payload.result.sessions));

    const modelsCall = await postJson(baseUrl, '/__nova_dev_bridge/call', {
      id: 'smoke-models-1',
      op: 'models.get_state',
      args: {},
    });
    assert.equal(modelsCall.status, 200);
    assert.equal(modelsCall.payload.ok, true);
    assert.ok(modelsCall.payload.result.profiles.length >= 1, 'Expected seeded demo model profiles');

    const createCall = await postJson(baseUrl, '/__nova_dev_bridge/call', {
      id: 'smoke-create-1',
      op: 'sessions.create',
      args: { workspace: '' },
      idempotencyKey: 'smoke-idem-create-1',
    });
    assert.equal(createCall.status, 200);
    assert.equal(createCall.payload.ok, true);
    const sid = createCall.payload.result.session.id;
    assert.ok(typeof sid === 'string' && sid.length > 0);

    const sendCall = await postJson(baseUrl, '/__nova_dev_bridge/call', {
      id: 'smoke-send-1',
      op: 'sessions.send',
      args: { session: sid, text: 'smoke hello', mode: 'send', attachments: [] },
      idempotencyKey: 'smoke-idem-send-1',
    });
    assert.equal(sendCall.status, 200);
    assert.equal(sendCall.payload.ok, true);
    assert.equal(sendCall.payload.result.accepted, true);

    // 3b. Storage governance & recycle-bin round-trip on an idle session
    const storageState = await postJson(baseUrl, '/__nova_dev_bridge/call', {
      id: 'smoke-storage-1',
      op: 'storage.get_state',
      args: {},
    });
    assert.equal(storageState.status, 200);
    assert.equal(storageState.payload.ok, true);
    assert.equal(storageState.payload.result.policy.warm_after_days, 30);

    const previewMaint = await postJson(baseUrl, '/__nova_dev_bridge/call', {
      id: 'smoke-storage-preview-1',
      op: 'storage.preview_maintain',
      args: {},
    });
    assert.equal(previewMaint.status, 200);
    assert.equal(previewMaint.payload.ok, true);
    assert.equal(previewMaint.payload.result.report.applied, false);

    const createIdle = await postJson(baseUrl, '/__nova_dev_bridge/call', {
      id: 'smoke-create-idle',
      op: 'sessions.create',
      args: { workspace: '' },
      idempotencyKey: 'smoke-idem-create-idle',
    });
    assert.equal(createIdle.status, 200);
    assert.equal(createIdle.payload.ok, true);
    const idleSid = createIdle.payload.result.session.id;

    const pinCall = await postJson(baseUrl, '/__nova_dev_bridge/call', {
      id: 'smoke-pin-1',
      op: 'sessions.pin',
      args: { session: idleSid, pinned: true },
    });
    assert.equal(pinCall.status, 200);
    assert.equal(pinCall.payload.ok, true);
    assert.ok(pinCall.payload.result.session.pinned_at, 'Expected pinned_at to be set');

    const trashCall = await postJson(baseUrl, '/__nova_dev_bridge/call', {
      id: 'smoke-trash-1',
      op: 'sessions.delete',
      args: { session: idleSid, permanent: false },
    });
    assert.equal(trashCall.status, 200);
    assert.equal(trashCall.payload.ok, true);
    assert.equal(trashCall.payload.result.permanent, false);

    const deletedList = await postJson(baseUrl, '/__nova_dev_bridge/call', {
      id: 'smoke-trash-list',
      op: 'sessions.list_deleted',
      args: {},
    });
    assert.equal(deletedList.status, 200);
    assert.equal(deletedList.payload.ok, true);
    assert.ok(deletedList.payload.result.deleted.some(item => item.id === idleSid));

    const restoreCall = await postJson(baseUrl, '/__nova_dev_bridge/call', {
      id: 'smoke-restore-1',
      op: 'sessions.restore',
      args: { session: idleSid },
    });
    assert.equal(restoreCall.status, 200);
    assert.equal(restoreCall.payload.ok, true);
    assert.equal(restoreCall.payload.result.restored, true);

    await postJson(baseUrl, '/__nova_dev_bridge/call', {
      id: 'smoke-trash-2',
      op: 'sessions.delete',
      args: { session: idleSid, permanent: false },
    });
    const purgeCall = await postJson(baseUrl, '/__nova_dev_bridge/call', {
      id: 'smoke-purge-1',
      op: 'sessions.purge',
      args: { sessions: [idleSid], all_deleted: false },
    });
    assert.equal(purgeCall.status, 200);
    assert.equal(purgeCall.payload.ok, true);
    assert.equal(purgeCall.payload.result.purged_roots, 1);

    // 4. SSE event bus handshake
    const sseController = new AbortController();
    const sseRes = await fetch(`${baseUrl}/__nova_dev_bridge/events`, { signal: sseController.signal });
    assert.equal(sseRes.status, 200);
    assert.match(sseRes.headers.get('content-type') || '', /text\/event-stream/i);
    const reader = sseRes.body.getReader();
    const firstChunk = await reader.read();
    const sseText = new TextDecoder().decode(firstChunk.value || new Uint8Array());
    assert.match(sseText, /"kind":"hello_ack"/);
    sseController.abort();

    console.log(
      `[smoke:dev] PASS — epoch=${hello.epoch}, profiles=${modelsCall.payload.result.profiles.length}, session=${sid}`,
    );
  } finally {
    await server.close();
  }

  const leakedTempDirs = [...listDevBridgeTempDirs()].filter(name => !tempDirsBefore.has(name));
  assert.deepEqual(
    leakedTempDirs,
    [],
    `Expected dev bridge temp dir to be removed on shutdown, found: ${leakedTempDirs.join(', ')}`,
  );
}

main().catch(err => {
  console.error('[smoke:dev] FAIL:', err);
  process.exitCode = 1;
});
