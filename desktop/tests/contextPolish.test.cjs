const { test } = require('node:test');
const assert = require('node:assert/strict');
const ts = require('typescript');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
const React = require('react');
const { renderToStaticMarkup } = require('react-dom/server');

function load(filename) {
  const mod = new Module(filename, module);
  mod.paths = module.paths;
  const original = mod.require.bind(mod);
  mod.require = id => {
    if (id === '../../api' || id === '../api' || id === './api') {
      return {
        api: async () => ({}),
        pickDirectory: async () => null,
        textOf: value => (typeof value === 'string' ? value : ''),
      };
    }
    if (id === '../timeline/Artifacts' || id === './Artifacts') return { useArtifactSelection: () => () => {} };
    if (id === './ModelChip') return { ModelChip: () => null };
    if (id === '../projects/ProjectCodeGraph' || id === './ProjectCodeGraph') return { ProjectCodeGraph: () => null };
    if (id === '../projects/ProjectPanel' || id === './ProjectPanel') return { ProjectPanel: () => null };
    if (id === './RecoveryPanel') return { RecoveryPanel: () => null };
    if (id === './SessionUsage') return { SessionUsage: () => null };
    if (id === './Subagents') return { Subagents: () => null };
    if (id.startsWith('.')) {
      const base = path.resolve(path.dirname(filename), id);
      if (fs.existsSync(base + '.tsx')) return load(base + '.tsx');
      if (fs.existsSync(base + '.ts')) return load(base + '.ts');
      if (fs.existsSync(path.join(base, 'index.ts'))) return load(path.join(base, 'index.ts'));
      if (fs.existsSync(path.join(base, 'index.tsx'))) return load(path.join(base, 'index.tsx'));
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
  return mod.exports;
}

const { SessionConsole } = load(path.resolve(__dirname, '../src/components/sessions/SessionConsole.tsx'));

test('SessionConsole renders live context watermark bar and profile badge when diagnostic is available', () => {
  const snapshot = {
    session: { id: 's1', workspace: '/work', created_at: '2026-01-01' },
    cursor: 10,
    history: { before: null, has_more: false },
    model_selection: { profile: 'main', effort: null },
    messages: [],
    calls: [],
    runs: [{ id: 'r1', status: 'completed' }],
    busy: false,
    queued_count: 0,
    question: null,
    approval: null,
    recovery: {
      latest_run: { id: 'r1', status: 'completed' },
      inputs: { accepted: 1, applied: 1, queued: 0, rejected: 0, pending: [], has_more: false },
      unknown_calls: { count: 0, items: [], has_more: false },
      approvals: { count: 0, items: [], has_more: false },
      note: {
        version: 2,
        through_seq: 20,
        trimmed_seq: 18,
        newer_messages: 4,
        latest_event_seq: 24,
        live_diagnostic: {
          building: true,
          publication: 'unchanged',
          deferrals: 0,
          input_estimate: 27000,
          prepare: 44000,
          trigger: 54000,
          target: 22000,
          profile: 'balanced',
          meter_scale: 1.05,
        },
      },
    },
  };

  const html = renderToStaticMarkup(
    React.createElement(SessionConsole, {
      snapshot,
      width: 320,
      overlay: false,
      close: () => {},
      tab: 'overview',
      onTabChange: () => {},
      disconnected: false,
      catalog: null,
      model: 'main',
      effort: '',
      modelLocked: false,
      onChangeModel: () => {},
      onChangeEffort: () => {},
      onSelectApprovalMode: () => {},
      onContinue: () => {},
      onResumeQueue: () => {},
      refresh: async () => {},
    }),
  );

  assert.match(html, /data-context-watermark/);
  assert.match(html, /水位 27\.0k \/ 触发 54\.0k \(50%\)/);
  assert.match(html, /均衡 · 预热整理中…/);
});

test('RuntimeSettings defaults max_steps to 180 and avoids clobbering context_plugins with empty array', () => {
  const src = fs.readFileSync(path.resolve(__dirname, '../src/components/settings/RuntimeSettings.tsx'), 'utf8');
  assert.match(src, /useState\('180'\)/);
  assert.match(src, /(?:settings|exec)\.max_steps \?\? 180/);
  assert.match(src, /pluginsConfigured/);
  assert.match(src, /runtime\.update_execution_settings/);
  assert.doesNotMatch(src, /nova-model-settings-changed|nova-runtime-options-changed/);
});
