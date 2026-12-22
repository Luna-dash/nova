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
    if (id === '../api' || id === '../../api' || id === './api') {
      return { textOf: value => (typeof value === 'string' ? value : '') };
    }
    if (id === './Artifacts') return { ArtifactCards: () => null };
    if (id === '../sessions/ImageAttachments' || id === './ImageAttachments') return { MessageImages: () => null };
    if (id === './MessageTime') return { MessageTime: ({ at }) => (at ? React.createElement('time', { dateTime: at }, at) : null) };
    if (id === './ArtifactDocument') return { ArtifactDocument: ({ children }) => React.createElement('div', null, children) };
    if (id === './StaticDocument') return { StaticDocument: ({ children }) => React.createElement('div', null, children) };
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
  return mod.exports;
}

const {
  formatCallSummary,
  formatStepTitle,
  groupProcessEntries,
} = load(path.resolve(__dirname, '../src/components/timeline/stepSummary.ts'));
const { Timeline, ToolCard } = load(path.resolve(__dirname, '../src/components/timeline/Timeline.tsx'));
const { mergeProjection, applySync } = load(path.resolve(__dirname, '../src/conversationSync.ts'));

test('formatCallSummary renders semantic Chinese labels and respects optional summary on black-box tools', () => {
  const read = formatCallSummary({
    tool_name: 'file_read',
    args_json: JSON.stringify({ path: 'src/nova/tools/steps.py', start_line: 1, end_line: 40 }),
  });
  assert.equal(read.label, '读取文件');
  assert.match(read.detail, /tools\/steps\.py \(L1-40\)/);
  assert.match(read.headline, /^读取文件 tools\/steps\.py/);

  const codeWithSummary = formatCallSummary({
    tool_name: 'code_run',
    args_json: JSON.stringify({ script: 'pytest -q', summary: '运行阶段四单元测试' }),
  });
  assert.equal(codeWithSummary.label, '运行脚本');
  assert.equal(codeWithSummary.detail, '运行阶段四单元测试');
  assert.equal(codeWithSummary.headline, '运行阶段四单元测试');

  const codeWithoutSummary = formatCallSummary({
    tool_name: 'code_run',
    args_json: JSON.stringify({ type: 'powershell', script: '# comment\nGet-ChildItem' }),
  });
  assert.equal(codeWithoutSummary.label, '运行命令');
  assert.equal(codeWithoutSummary.detail, 'Get-ChildItem');

  const js = formatCallSummary({
    tool_name: 'web_execute_js',
    args_json: JSON.stringify({ script: 'document.title', summary: '提取页面标题' }),
  });
  assert.equal(js.label, '页面脚本');
  assert.equal(js.headline, '提取页面标题');

  const scanTabs = formatCallSummary({
    tool_name: 'web_scan',
    args_json: JSON.stringify({ tabs_only: true }),
  });
  assert.equal(scanTabs.label, '浏览网页');
  assert.equal(scanTabs.detail, '列出标签页');

  const scanTabText = formatCallSummary({
    tool_name: 'web_scan',
    args_json: JSON.stringify({ switch_tab_id: '42', text_only: true }),
  });
  assert.equal(scanTabText.label, '浏览网页');
  assert.equal(scanTabText.detail, '标签 #42 · 纯文本');

  const scanAxShot = formatCallSummary({
    tool_name: 'web_scan',
    args_json: JSON.stringify({ switch_tab_id: '7', view: 'ax', screenshot: true }),
  });
  assert.equal(scanAxShot.label, '浏览网页');
  assert.equal(scanAxShot.detail, '标签 #7 · 语义视图 · 截图');

  const actClick = formatCallSummary({
    tool_name: 'web_execute_js',
    args_json: JSON.stringify({ script: JSON.stringify({ action: 'click', ref: 'e5' }) }),
  });
  assert.equal(actClick.label, '页面操作');
  assert.equal(actClick.detail, 'click e5');

  const search = formatCallSummary({
    tool_name: 'web_search',
    args_json: JSON.stringify({ query: 'Playwright MCP' }),
  });
  assert.equal(search.label, '网页搜索');
  assert.equal(search.detail, 'Playwright MCP');

  const fetch = formatCallSummary({
    tool_name: 'web_fetch',
    args_json: JSON.stringify({ url: 'https://docs.example.com/guide' }),
  });
  assert.equal(fetch.label, '抓取网页');
  assert.equal(fetch.detail, 'docs.example.com/guide');

  const map = formatCallSummary({
    tool_name: 'web_map',
    args_json: JSON.stringify({ url: 'https://docs.example.com' }),
  });
  assert.equal(map.label, '扫描站点');
  assert.equal(map.detail, 'docs.example.com');

  const sub = formatCallSummary({
    tool_name: 'subagent_run',
    args_json: JSON.stringify({ task: 'long prompt', summary: '分析日志根因' }),
  });
  assert.equal(sub.label, '子代理调研');
  assert.equal(sub.headline, '子代理调研：分析日志根因');

  const subResearch = formatCallSummary({
    tool_name: 'subagent_run',
    args_json: JSON.stringify({ task: 'check docs', role: 'research' }),
  });
  assert.equal(subResearch.label, '子代理调研');

  const subGeneral = formatCallSummary({
    tool_name: 'subagent_run',
    args_json: JSON.stringify({ task: 'fix bug', role: 'general' }),
  });
  assert.equal(subGeneral.label, '子代理执行');

  const subScenario = formatCallSummary({
    tool_name: 'subagent_run',
    args_json: JSON.stringify({ task: 'implement feature', scenario: 'scoped_delivery' }),
  });
  assert.equal(subScenario.label, '子代理执行');

  const subWorker = formatCallSummary({
    tool_name: 'subagent_run',
    args_json: JSON.stringify({ task: 'legacy fix', role: 'worker' }),
  });
  assert.equal(subWorker.label, '子代理执行');

  const subSend = formatCallSummary({
    tool_name: 'subagent_send',
    args_json: JSON.stringify({ delegation_id: 'd1', text: '补充检查边界条件' }),
  });
  assert.equal(subSend.label, '继续子代理');
  assert.equal(subSend.detail, '补充检查边界条件');

  const subAnswer = formatCallSummary({
    tool_name: 'subagent_send',
    args_json: JSON.stringify({ delegation_id: 'd1', envelope_id: 'e1', text: '用方案 B' }),
  });
  assert.equal(subAnswer.label, '答复子代理');

  const subWait = formatCallSummary({
    tool_name: 'subagent_wait',
    args_json: JSON.stringify({ delegation_id: 'd1', view: 'output' }),
  });
  assert.equal(subWait.label, '读取子代理报告');

  const subStop = formatCallSummary({
    tool_name: 'subagent_stop',
    args_json: JSON.stringify({ delegation_id: 'd1' }),
  });
  assert.equal(subStop.label, '停止子代理');

  const broken = formatCallSummary({ tool_name: 'search_text', args_json: '{bad json' });
  assert.equal(broken.label, '搜索文本');
  assert.equal(broken.detail, undefined);
});

test('formatStepTitle skips parallel update_steps and summarizes multiple calls cleanly', () => {
  const parallel = formatStepTitle('', [
    { tool_name: 'update_steps', args_json: JSON.stringify({ steps: [{ title: 'A', status: 'in_progress' }] }) },
    { tool_name: 'file_read', args_json: JSON.stringify({ path: 'a/b/c.py' }) },
  ]);
  assert.equal(parallel, '读取文件 b/c.py');

  const multiRead = formatStepTitle('', [
    { tool_name: 'file_read', args_json: JSON.stringify({ path: 'a.py' }) },
    { tool_name: 'file_read', args_json: JSON.stringify({ path: 'b.py' }) },
    { tool_name: 'file_read', args_json: JSON.stringify({ path: 'c.py' }) },
  ]);
  assert.match(multiRead, /^读取 3 个文件/);

  const explicit = formatStepTitle('手动摘要标题', [
    { tool_name: 'file_read', args_json: JSON.stringify({ path: 'a.py' }) },
  ]);
  assert.equal(explicit, '手动摘要标题');
});

test('groupProcessEntries folds 2+ consecutive read-only explore steps and hides pure update_steps when rail exists', () => {
  const makeCall = (id, tool_name, state = 'succeeded', args = {}) => ({
    id,
    tool_name,
    state,
    args_json: JSON.stringify(args),
  });
  const items = [
    { key: '1', calls: [makeCall('c0', 'update_steps', 'succeeded', { steps: [] })], body: '', title: '' },
    { key: '2', calls: [makeCall('c1', 'file_read', 'succeeded', { path: 'a.py' })], body: '', title: '' },
    { key: '3', calls: [makeCall('c2', 'search_text', 'succeeded', { pattern: 'foo' })], body: '', title: '' },
    { key: '4', calls: [makeCall('c3', 'file_patch', 'succeeded', { path: 'a.py' })], body: '', title: '' },
    { key: '5', calls: [makeCall('c4', 'file_read', 'succeeded', { path: 'b.py' })], body: '', title: '' },
    { key: '6', calls: [makeCall('c5', 'file_read', 'failed', { path: 'c.py' })], body: '', title: '' },
  ];

  const grouped = groupProcessEntries(items, true);
  assert.equal(grouped.length, 4);
  assert.equal(grouped[0].kind, 'explore_group');
  assert.equal(grouped[0].items.length, 2);
  assert.match(grouped[0].summary, /连续查阅 2 步/);
  assert.equal(grouped[1].kind, 'step');
  assert.equal(grouped[1].item.key, '4');
  assert.equal(grouped[2].kind, 'step');
  assert.equal(grouped[2].item.key, '5');
  assert.equal(grouped[3].kind, 'step');
  assert.equal(grouped[3].item.key, '6');

  const withoutRail = groupProcessEntries([items[0]], false);
  assert.equal(withoutRail.length, 1);
  assert.equal(withoutRail[0].kind, 'step');
});

test('Timeline renders active StepRail, semantic step titles, and collapsed explore groups', () => {
  const snapshot = {
    session: { id: 's', workspace: '/w' },
    busy: true,
    question: null,
    approval: null,
    runs: [{ id: 'r1', status: 'running' }],
    run_steps: {
      r1: [
        { title: '阅读核心模块', status: 'done' },
        { title: '执行回归测试', status: 'in_progress' },
        { title: '整理结果', status: 'pending' },
      ],
    },
    messages: [
      { id: 1, run: 'r1', role: 'assistant', content: '', interrupted: false },
      { id: 2, run: 'r1', role: 'assistant', content: '', interrupted: false },
      { id: 3, run: 'r1', role: 'assistant', content: '', interrupted: false },
    ],
    calls: [
      { id: 'c1', run_id: 'r1', message_seq: 1, ordinal: 0, tool_name: 'file_read', state: 'succeeded', args_json: JSON.stringify({ path: 'src/a.py' }) },
      { id: 'c2', run_id: 'r1', message_seq: 2, ordinal: 0, tool_name: 'search_text', state: 'succeeded', args_json: JSON.stringify({ pattern: 'update_steps' }) },
      { id: 'c3', run_id: 'r1', message_seq: 3, ordinal: 0, tool_name: 'code_run', state: 'dispatch_intent', args_json: JSON.stringify({ script: 'pytest', summary: '运行回归测试' }) },
    ],
  };

  const activeHtml = renderToStaticMarkup(React.createElement(Timeline, { snapshot }));
  assert.match(activeHtml, /data-step-rail/);
  assert.match(activeHtml, /data-step-status="done"/);
  assert.match(activeHtml, /data-step-status="in_progress"/);
  assert.match(activeHtml, /执行回归测试/);
  assert.match(activeHtml, /1\/3/);
  assert.match(activeHtml, /data-explore-group/);
  assert.match(activeHtml, /连续查阅 2 步/);
  assert.match(activeHtml, /运行回归测试/);

  // Completed run shows stage progress on the collapsed process toggle button
  const doneSnapshot = {
    ...snapshot,
    busy: false,
    runs: [{ id: 'r1', status: 'completed' }],
    run_steps: {
      r1: [
        { title: '阅读核心模块', status: 'done' },
        { title: '执行回归测试', status: 'done' },
      ],
    },
  };
  const doneHtml = renderToStaticMarkup(React.createElement(Timeline, { snapshot: doneSnapshot }));
  assert.match(doneHtml, /2\/2 阶段/);

  // ToolCard displays human-readable label rather than raw tool identifier
  const cardHtml = renderToStaticMarkup(React.createElement(ToolCard, {
    call: {
      id: 'c9',
      run_id: 'r1',
      message_seq: 1,
      ordinal: 0,
      tool_name: 'file_patch',
      state: 'succeeded',
      args_json: JSON.stringify({ path: 'src/nova/runtime.py' }),
    },
    runStatus: 'completed',
  }));
  assert.match(cardHtml, /修改文件/);
  assert.match(cardHtml, /nova\/runtime\.py/);

  // ToolCard displays live inline subagent telemetry badge while running
  const subCardHtml = renderToStaticMarkup(React.createElement(ToolCard, {
    call: {
      id: 'c10',
      run_id: 'r1',
      message_seq: 2,
      ordinal: 0,
      tool_name: 'subagent_run',
      state: 'dispatch_intent',
      args_json: JSON.stringify({ task: 'inspect auth', summary: '分析认证流程', role: 'research' }),
    },
    runStatus: 'running',
    subagents: {
      mode: 'auto',
      selection: null,
      children: [{
        id: 'del-1',
        parent_run: 'r1',
        task: 'inspect auth',
        summary: '分析认证流程',
        role: 'research',
        status: 'running',
        active: true,
        steps: 3,
        live: { phase: 'tool', tool: 'file_read' },
      }],
    },
  }));
  assert.match(subCardHtml, /子代理调研/);
  assert.match(subCardHtml, /分析认证流程/);
  assert.match(subCardHtml, /第3步 · file_read/);

  // Completed Attempt 1 ToolCard must NOT bleed Attempt 2 live telemetry or warn tone
  const settledCardHtml = renderToStaticMarkup(React.createElement(ToolCard, {
    call: {
      id: 'c10',
      run_id: 'r1',
      message_seq: 2,
      ordinal: 0,
      tool_name: 'subagent_run',
      state: 'succeeded',
      args_json: JSON.stringify({ task: 'inspect auth', summary: '分析认证流程', role: 'research' }),
      result_json: JSON.stringify({ delegation_id: 'del-1', report: 'Attempt 1 done' }),
    },
    runStatus: 'running',
    subagents: {
      mode: 'auto',
      selection: null,
      children: [{
        id: 'del-1',
        origin_call_id: 'c10',
        parent_run: 'r1',
        task: 'inspect auth',
        summary: '分析认证流程',
        role: 'research',
        status: 'waiting_approval',
        active: true,
        steps: 5,
        live: { phase: 'approval', tool: 'code_run' },
      }],
    },
  }));
  assert.match(settledCardHtml, />成功</);
  assert.doesNotMatch(settledCardHtml, /第5步/);
  assert.doesNotMatch(settledCardHtml, /待审批/);

  // Legacy file_write / host_execute modes still map to 子代理执行
  assert.equal(formatCallSummary({
    tool_name: 'subagent_run',
    args_json: JSON.stringify({ task: 'legacy write', mode: 'file_write' }),
  }).label, '子代理执行');
  assert.equal(formatCallSummary({
    tool_name: 'subagent_run',
    args_json: JSON.stringify({ task: 'legacy exec', mode: 'host_execute' }),
  }).label, '子代理执行');
});

test('mergeProjection and applySync preserve live run_steps across sync ticks and older history pages', () => {
  const base = {
    session: { id: 's1', workspace: '/w', created_at: '2026-01-01' },
    cursor: 5,
    history: { before: 10, has_more: true },
    model_selection: null,
    messages: [],
    calls: [],
    runs: [{ id: 'r2', status: 'running' }],
    run_steps: { r2: [{ title: '最新阶段', status: 'in_progress' }] },
    busy: true,
    queued_count: 0,
    question: null,
    approval: null,
  };

  // Incremental sync with empty run_steps must NOT wipe existing run_steps
  const afterQuietTick = applySync(base, {
    ...base,
    reset: false,
    from_cursor: 5,
    next_cursor: 6,
    has_more: false,
    run_steps: {},
  });
  assert.deepEqual(afterQuietTick.run_steps, base.run_steps);

  // Forward sync with updated steps replaces the run's steps
  const afterUpdate = applySync(afterQuietTick, {
    ...afterQuietTick,
    reset: false,
    from_cursor: 6,
    next_cursor: 7,
    has_more: false,
    run_steps: { r2: [{ title: '最新阶段', status: 'done' }] },
  });
  assert.equal(afterUpdate.run_steps.r2[0].status, 'done');

  // Older history page adds older run's steps without overwriting newer r2
  const afterOlder = mergeProjection(
    afterUpdate,
    {
      messages: [],
      calls: [],
      runs: [{ id: 'r1', status: 'completed' }],
      run_steps: {
        r1: [{ title: '历史阶段', status: 'done' }],
        r2: [{ title: '过期副本', status: 'pending' }],
      },
    },
    true,
  );
  assert.equal(afterOlder.run_steps.r1[0].title, '历史阶段');
  assert.equal(afterOlder.run_steps.r2[0].title, '最新阶段');
});
