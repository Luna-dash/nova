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
    if (id === '../../api' || id === '../api') return { api: async () => ({ accepted: true }) };
    if (id === '../timeline/StaticDocument' || id === './StaticDocument') return { StaticDocument: ({ children }) => React.createElement('div', null, children) };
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

const { NeedsYouTray } = load(path.resolve(__dirname, '../src/components/sessions/NeedsYouTray.tsx'));

test('NeedsYouTray renders session-grant button for tier-2 approvals and hides it for hard redlines', () => {
  const tier2Html = renderToStaticMarkup(
    React.createElement(NeedsYouTray, {
      session: 's1',
      question: null,
      approval: {
        id: 'call_1',
        snapshot: { tool: 'web_execute_js', arguments: { script: 'return 1' } },
        session_grant_key: 'tool:web_execute_js',
        session_grant_label: '本会话允许浏览器脚本',
        assessment: { summary: '浏览器脚本', reason: '需确认', risk: 'medium', route: 'guardrail' },
      },
    }),
  );
  assert.match(tier2Html, /仅允许本次/);
  assert.match(tier2Html, /本会话允许浏览器脚本/);

  const hardRedlineHtml = renderToStaticMarkup(
    React.createElement(NeedsYouTray, {
      session: 's1',
      question: null,
      approval: {
        id: 'call_2',
        snapshot: { tool: 'code_run', arguments: { script: 'rm -rf /tmp/x' } },
        assessment: { summary: '高危红线', reason: '递归删除', risk: 'high', route: 'guardrail' },
      },
    }),
  );
  assert.match(hardRedlineHtml, /仅允许本次/);
  assert.doesNotMatch(hardRedlineHtml, /本会话允许/);
  assert.match(hardRedlineHtml, /高危或专项操作仅授权本次/);
  // Technical details are collapsed by default (<details> without open attribute).
  assert.doesNotMatch(hardRedlineHtml, /<details[^>]*\sopen(?:\s|=|>)/);
  assert.match(hardRedlineHtml, /高风险/);
  assert.match(hardRedlineHtml, /红线护栏/);
});

test('NeedsYouTray renders backend plain-language display, facts, consequence, and diff details collapsed', () => {
  const html = renderToStaticMarkup(
    React.createElement(NeedsYouTray, {
      session: 's1',
      question: null,
      approval: {
        id: 'call_3',
        snapshot: { tool: 'file_patch', arguments: { path: '.git/config' } },
        assessment: { summary: 'Git 配置', reason: '护栏拦截：敏感配置', risk: 'high', route: 'guardrail' },
        display: {
          title: '局部修改文件：.git/config',
          action_label: '修改文件',
          risk_level: 'high',
          risk_label: '高风险',
          route_label: '红线护栏',
          why: '目标路径属于系统密钥或 Git 钩子保护范围',
          consequence: '涉及本机密钥或 Git 自动执行配置，误改可能影响账号与执行安全。',
          facts: [
            { label: '目标路径', value: '.git/config' },
            { label: '改动规模', value: '+1 行 / -0 行' },
          ],
          detail_kind: 'diff',
          detail_label: '查看文件改动 Diff（+1 / -0 行）',
          detail_text: '@@ -1 +1,2 @@\n [core]\n+autocrlf = false',
          tool: 'file_patch',
        },
      },
    }),
  );
  assert.match(html, /局部修改文件：\.git\/config/);
  assert.match(html, /目标路径属于系统密钥或 Git 钩子保护范围/);
  assert.match(html, /涉及本机密钥或 Git 自动执行配置/);
  assert.match(html, /查看文件改动 Diff（\+1 \/ -0 行）/);
  assert.doesNotMatch(html, /<details[^>]*\sopen(?:\s|=|>)/);
});
