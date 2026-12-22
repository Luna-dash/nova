const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');

function loadLogic() {
  const filename = path.resolve(__dirname, '../src/components/models/modelManagerLogic.ts');
  const mod = new Module(filename, module);
  mod.filename = filename;
  mod.paths = Module._nodeModulePaths(path.dirname(filename));
  mod._compile(
    ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    }).outputText,
    filename,
  );
  return mod.exports;
}

test('capacity parsing and formatting handle K/M shorthands and empty inheritance', () => {
  const { parseCapacity, formatCapacity } = loadLogic();
  assert.equal(parseCapacity(''), undefined);
  assert.equal(parseCapacity('   '), undefined);
  assert.equal(parseCapacity('128K'), 128000);
  assert.equal(parseCapacity('1m'), 1000000);
  assert.equal(parseCapacity('32,000'), 32000);
  assert.equal(parseCapacity('abc'), null);
  assert.equal(parseCapacity('0'), null);
  assert.equal(formatCapacity(128000), '128K');
  assert.equal(formatCapacity(1000000), '1M');
  assert.equal(formatCapacity(8192), '8192');
  assert.equal(formatCapacity(undefined), '');
});

test('smart import defaults infer protocol, vision, reasoning, and unique profile ids', () => {
  const { buildImportedModelDraft, suggestProfileId } = loadLogic();
  const gpt = buildImportedModelDraft({ model_id: 'gpt-sol' }, 'axonhub', {}, { context_window: 128000 });
  assert.equal(gpt.protocol, 'oai_responses');
  assert.equal(gpt.vision, true);
  assert.equal(gpt.reasoning.default, 'high');
  assert.equal('context_window' in gpt, false);

  const claude = buildImportedModelDraft({ model_id: 'claude-sonnet-4-6' }, 'relay', {}, {});
  assert.equal(claude.protocol, 'anthropic_messages');
  assert.equal(claude.context_window, 128000);

  const ds = buildImportedModelDraft({ model_id: 'deepseek-v4.1-flash' }, 'axonhub', {}, { context_window: 128000 });
  assert.equal(ds.protocol, 'oai_chat');
  assert.equal(ds.vision, true);

  assert.equal(suggestProfileId('gpt-sol', 'axonhub', ['other']), 'gpt-sol');
  assert.equal(suggestProfileId('gpt-sol', 'axonhub', ['gpt-sol']), 'axonhub-gpt-sol');
  assert.equal(suggestProfileId('gpt-sol', 'axonhub', ['gpt-sol', 'axonhub-gpt-sol']), 'axonhub-gpt-sol-2');
});

test('buildModelPayload and buildChannelPayload omit empty parameters and blank optionals', () => {
  const { buildModelPayload, buildChannelPayload } = loadLogic();
  const payload = buildModelPayload({
    channel: 'axonhub',
    model_id: 'gpt-sol',
    protocol: 'oai_responses',
    vision: true,
    context_window: undefined,
    max_tokens: '',
    parameters: {},
    pricing: { input_per_1m: 1.5, currency: 'USD' },
  });
  assert.equal('parameters' in payload, false);
  assert.equal('context_window' in payload, false);
  assert.equal('max_tokens' in payload, false);
  assert.deepEqual(payload.pricing, { input_per_1m: 1.5, currency: 'USD' });

  const withParams = buildModelPayload(payload, { reasoning_summary: 'auto' });
  assert.deepEqual(withParams.parameters, { reasoning_summary: 'auto' });

  const ch = buildChannelPayload({ base_url: 'https://api.example.com/v1', driver: '', connect_timeout: '', api_key: '' });
  assert.deepEqual(ch, { base_url: 'https://api.example.com/v1', api_key: '' });
});

test('findModelReferences and classifyChannelCatalog separate hard/soft refs and live vs absent models', () => {
  const { findModelReferences, classifyChannelCatalog } = loadLogic();
  const config = {
    revision: 'r1',
    channels: { axonhub: { base_url: 'https://example.com/v1', credential_configured: true } },
    models: {
      models: {
        'gpt-sol': { channel: 'axonhub', model_id: 'gpt-6.1-sol' },
        'gpt-6-luna': { channel: 'axonhub', model_id: 'gpt-6-luna' },
        'gpt-6-astra': { channel: 'axonhub', model_id: 'gpt-astra' },
      },
      tags: { fast: ['gpt-6-luna'] },
    },
    settings: {
      selection: { main: 'gpt-sol', compaction: 'gpt-6-luna', approval: 'gpt-6-astra' },
      fallback: { main: ['gpt-sol', 'gpt-6-astra'] },
      session_models: ['gpt-sol', 'gpt-6-luna', 'gpt-6-astra'],
    },
  };

  const refsSol = findModelReferences(config, 'gpt-sol');
  assert.deepEqual(refsSol.hard.map((x) => x.key), ['selection.main']);
  assert.deepEqual(refsSol.soft.map((x) => x.key), ['session_models', 'fallback.main']);

  // Legacy selection.approval must never block deletion as a hard reference.
  const refsAstra = findModelReferences(config, 'gpt-6-astra');
  assert.deepEqual(refsAstra.hard, []);
  assert.deepEqual(refsAstra.soft.map((x) => x.key), ['session_models', 'fallback.main']);

  const classified = classifyChannelCatalog(
    'axonhub',
    config.models.models,
    [
      { channel: 'axonhub', model_id: 'gpt-astra', last_status: 'seen' },
      { channel: 'axonhub', model_id: 'gpt-sol', last_status: 'seen' },
      { channel: 'axonhub', model_id: 'fastext', last_status: 'not_seen' },
    ],
    null,
  );
  assert.deepEqual(classified.liveModels.map((m) => m.model_id), ['gpt-astra', 'gpt-sol']);
  assert.deepEqual([...classified.absentProfileIds].sort(), ['gpt-6-luna', 'gpt-sol']);
});

test('moveItemInList and reorderSubsetInGlobalOrder preserve unrelated channels and guard bounds', () => {
  const { moveItemInList, reorderSubsetInGlobalOrder } = loadLogic();
  assert.deepEqual(moveItemInList(['a', 'b', 'c'], 2, 0), ['c', 'a', 'b']);
  assert.deepEqual(moveItemInList(['a', 'b', 'c'], 0, 2), ['b', 'c', 'a']);
  assert.equal(moveItemInList(['a', 'b'], 0, 0), null);
  assert.equal(moveItemInList(['a', 'b'], -1, 1), null);
  assert.equal(moveItemInList(['a', 'b'], 0, 2), null);

  // Reordering channel A's subset preserves channel B's slots exactly
  const all = ['a1', 'b1', 'a2', 'a3', 'b2'];
  assert.deepEqual(
    reorderSubsetInGlobalOrder(all, ['a1', 'a2', 'a3'], 2, 0),
    ['a3', 'b1', 'a1', 'a2', 'b2'],
  );
  assert.equal(reorderSubsetInGlobalOrder(all, ['a1', 'a2', 'a3'], 1, 1), null);
});
