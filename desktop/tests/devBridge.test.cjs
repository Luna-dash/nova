const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { compileTsModule } = require('./helpers/bridgeTestHarness.cjs');

// Exercise the Vite /hello launch path, stopping at spawn before any Python process starts.
async function launch(overrides) {
  const saved = process.env;
  process.env = { NOVA_DEV_DATA_DIR: 'test-data', ...overrides };
  let command;
  let handle;
  const server = { middlewares: { use(fn) { handle = fn; } }, async close() {} };
  try {
    const { novaDevBridgePlugin } = compileTsModule(path.resolve(__dirname, '../devBridgePlugin.ts'), {
      'node:path': { default: path },
      'node:child_process': {
        spawn(_python, args, options) {
          command = { args, ...options };
          throw new Error('stop after capturing command');
        },
      },
    });
    novaDevBridgePlugin(__dirname).configureServer(server);
    const req = { method: 'GET', url: '/__nova_dev_bridge/hello', socket: { remoteAddress: '127.0.0.1' } };
    await new Promise(resolve => handle(req, { setHeader() {}, end: resolve }, resolve));
    assert.ok(command);
    return command;
  } finally {
    process.env = saved;
    await server.close();
  }
}

for (const [name, env, expected] of [
  ['generic', { NOVA_CONFIG_DIR: 'config' }, 'config'],
  ['dev', { NOVA_DEV_CONFIG_DIR: '开发 配置' }, '开发 配置'],
  ['dev wins', { NOVA_CONFIG_DIR: 'config', NOVA_DEV_CONFIG_DIR: 'dev', NOVA_DEV_LIVE: '1' }, 'dev'],
  ['unspecified', {}, undefined],
]) {
  test(`dev bridge config directory: ${name}`, async () => {
    const command = await launch(env);
    assert.equal(command.env.NOVA_CONFIG_DIR, expected);
    const args = ['-m', 'nova.desktop'];
    if (expected) args.push('--config-dir', expected);
    if (!env.NOVA_DEV_LIVE) args.push('--desktop-demo');
    assert.deepEqual(command.args, args);
  });
}
