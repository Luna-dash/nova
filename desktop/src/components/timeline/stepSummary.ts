/**
 * Deterministic semantic titles, tool summaries, and consecutive read-only
 * step aggregation for NOVA's Timeline Process panel (Phase 4).
 */
import type { Call, Message } from '../../api';

export interface CallSummary {
  label: string;
  detail?: string;
  fullDetail?: string;
  /** Short headline used when this call stands for an entire step. */
  headline: string;
}

export interface StepItem {
  key: string;
  message?: Message;
  calls: Call[];
  body: string;
  title: string;
}

export type ProcessEntry =
  | { kind: 'step'; item: StepItem }
  | { kind: 'explore_group'; key: string; items: StepItem[]; summary: string; callCount: number };

export const READ_ONLY_EXPLORE_TOOLS = new Set([
  'file_read',
  'read_file',
  'list_files',
  'search_text',
  'code_navigate',
  'read_attachment',
  'read_image',
  'memory_get',
  'memory_search',
  'context_find',
  'context_page',
  'output_read',
  'web_search',
  'web_fetch',
  'web_map',
  'web_scan',
  'gui_list_windows',
  'gui_capture_window',
  'gui_uia_snapshot',
  'gui_ocr',
  'credential_catalog',
  'activate_tools',
]);

function parseArgs(raw: string | null | undefined): Record<string, unknown> {
  if (!raw) return {};
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {};
  } catch {
    return {};
  }
}

function readStr(obj: Record<string, unknown>, ...keys: string[]): string | undefined {
  for (const key of keys) {
    const value = obj[key];
    if (typeof value === 'string') {
      const trimmed = value.trim();
      if (trimmed) return trimmed;
    }
  }
  return undefined;
}

function readNum(obj: Record<string, unknown>, ...keys: string[]): number | undefined {
  for (const key of keys) {
    const value = obj[key];
    if (typeof value === 'number' && Number.isFinite(value)) return value;
  }
  return undefined;
}

function truncate(text: string, max = 48): string {
  const compact = text.replace(/\s+/g, ' ').trim();
  if (compact.length <= max) return compact;
  return compact.slice(0, max - 1) + '…';
}

function firstLine(text: string): string {
  for (const line of text.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (trimmed && !trimmed.startsWith('#') && !trimmed.startsWith('//')) {
      return trimmed;
    }
  }
  return text.trim();
}

function shortPath(raw: string): string {
  const normalized = raw.replace(/\\/g, '/').replace(/\/+$/, '');
  const parts = normalized.split('/').filter(Boolean);
  if (parts.length <= 2) return normalized;
  return parts.slice(-2).join('/');
}

function shortUrl(raw: string): string {
  try {
    const parsed = new URL(raw);
    const tail = parsed.pathname && parsed.pathname !== '/' ? parsed.pathname : '';
    return truncate(parsed.host + tail, 48);
  } catch {
    return truncate(raw, 48);
  }
}

function lineRange(args: Record<string, unknown>): string {
  const start = readNum(args, 'start_line', 'offset');
  const end = readNum(args, 'end_line');
  const limit = readNum(args, 'limit');
  if (start !== undefined && end !== undefined) return ` (L${start}-${end})`;
  if (start !== undefined && limit !== undefined) return ` (L${start}+${limit})`;
  if (start !== undefined) return ` (L${start}+)`;
  return '';
}

function build(label: string, detail?: string, fullDetail?: string, customHeadline?: string): CallSummary {
  const cleanDetail = detail ? truncate(detail, 56) : undefined;
  const headline = customHeadline
    ? truncate(customHeadline, 64)
    : cleanDetail
      ? `${label} ${cleanDetail}`
      : label;
  return {
    label,
    detail: cleanDetail,
    fullDetail: fullDetail ?? detail,
    headline,
  };
}

export function formatCallSummary(call: Pick<Call, 'tool_name' | 'args_json'>): CallSummary {
  const args = parseArgs(call.args_json);
  const name = call.tool_name;
  const userSummary = readStr(args, 'summary');

  switch (name) {
    case 'file_read':
    case 'read_file': {
      const p = readStr(args, 'path', 'file_path');
      const range = lineRange(args);
      return build('读取文件', p ? `${shortPath(p)}${range}` : undefined, p ? `${p}${range}` : undefined);
    }
    case 'file_write': {
      const p = readStr(args, 'path', 'file_path');
      return build('写入文件', p ? shortPath(p) : undefined, p);
    }
    case 'file_patch': {
      const p = readStr(args, 'path', 'file_path');
      return build('修改文件', p ? shortPath(p) : undefined, p);
    }
    case 'list_files': {
      const p = readStr(args, 'path', 'directory');
      const pattern = readStr(args, 'glob', 'pattern');
      const target = p ? shortPath(p) : '.';
      return build('浏览目录', pattern ? `${target} (${pattern})` : target, p ?? '.');
    }
    case 'search_text': {
      const query = readStr(args, 'pattern', 'query', 'text');
      const p = readStr(args, 'path', 'directory');
      const detail = query ? (p ? `「${truncate(query, 28)}」· ${shortPath(p)}` : `「${truncate(query, 36)}」`) : (p ? shortPath(p) : undefined);
      return build('搜索文本', detail, query ?? p);
    }
    case 'code_navigate': {
      const target = readStr(args, 'symbol', 'query', 'path', 'action');
      return build('代码导航', target ? shortPath(target) : undefined, target);
    }
    case 'code_run': {
      const lang = readStr(args, 'type');
      const label = lang === 'powershell' ? '运行命令' : '运行脚本';
      if (userSummary) return build(label, userSummary, userSummary, userSummary);
      const script = readStr(args, 'script', 'command');
      const preview = script ? firstLine(script) : undefined;
      return build(label, preview, script);
    }
    case 'web_search': {
      const query = readStr(args, 'query');
      return build('网页搜索', query, query);
    }
    case 'web_fetch': {
      const url = readStr(args, 'url');
      return build('抓取网页', url ? shortUrl(url) : undefined, url);
    }
    case 'web_map': {
      const url = readStr(args, 'url');
      return build('扫描站点', url ? shortUrl(url) : undefined, url);
    }
    case 'web_scan': {
      const tabId = readStr(args, 'switch_tab_id');
      const tabsOnly = args.tabs_only === true;
      const view = readStr(args, 'view');
      const textOnly = args.text_only === true || view === 'text';
      const axView = view === 'ax';
      const screenshot = args.screenshot === true;
      const fullPage = args.full_page === true;
      const parts: string[] = [];
      if (tabsOnly) parts.push('列出标签页');
      if (tabId) parts.push(`标签 #${tabId}`);
      if (!tabsOnly && axView) parts.push('语义视图');
      else if (!tabsOnly && textOnly) parts.push('纯文本');
      if (screenshot) parts.push(fullPage ? '整页截图' : '截图');
      const detail = parts.length > 0 ? parts.join(' · ') : undefined;
      return build('浏览网页', detail, detail);
    }
    case 'web_execute_js': {
      if (userSummary) return build('页面脚本', userSummary, userSummary, userSummary);
      const script = readStr(args, 'script', 'code');
      if (script && script.trimStart().startsWith('{')) {
        try {
          const parsed = JSON.parse(script) as Record<string, unknown>;
          if (parsed && typeof parsed === 'object' && typeof parsed.action === 'string' && parsed.action.trim()) {
            const act = parsed.action.trim();
            const target = readStr(parsed, 'ref', 'selector', 'key', 'text');
            const detail = target ? `${act} ${truncate(target, 32)}` : act;
            return build('页面操作', detail, detail);
          }
        } catch {
          // Not valid JSON; fall through to raw script preview.
        }
      }
      return build('页面脚本', script ? firstLine(script) : undefined, script);
    }
    case 'gui_list_windows': {
      const filter = readStr(args, 'title', 'filter', 'query');
      return build('列出窗口', filter, filter);
    }
    case 'gui_capture_window': {
      const target = readStr(args, 'title', 'window_id', 'hwnd');
      return build('截取窗口', target, target);
    }
    case 'gui_uia_snapshot': {
      const target = readStr(args, 'title', 'window_id', 'hwnd');
      return build('读取界面树', target, target);
    }
    case 'gui_ocr': {
      const target = readStr(args, 'title', 'window_id', 'hwnd');
      return build('识别界面文字', target, target);
    }
    case 'read_attachment': {
      const target = readStr(args, 'name', 'artifact_id', 'id');
      return build('读取附件', target, target);
    }
    case 'export_attachment': {
      const target = readStr(args, 'path', 'name', 'artifact_id');
      return build('导出附件', target ? shortPath(target) : undefined, target);
    }
    case 'read_image': {
      const target = readStr(args, 'path', 'artifact_id', 'id');
      return build('查看图片', target ? shortPath(target) : undefined, target);
    }
    case 'memory_get': {
      const id = readStr(args, 'id');
      return build('读取记忆', id, id);
    }
    case 'memory_search': {
      const q = readStr(args, 'query');
      return build('检索记忆', q, q);
    }
    case 'memory_write': {
      const target = readStr(args, 'title', 'id', 'action');
      return build('更新记忆', target, target);
    }
    case 'context_find': {
      const q = readStr(args, 'query');
      return build('检索历史', q, q);
    }
    case 'context_page': {
      const page = readNum(args, 'page', 'offset', 'before_seq');
      return build('翻阅历史', page !== undefined ? `#${page}` : undefined);
    }
    case 'output_read': {
      const id = readStr(args, 'output_id', 'id');
      return build('读取归档输出', id, id);
    }
    case 'credential_catalog':
      return build('查看凭据目录');
    case 'credential_request': {
      const target = readStr(args, 'url', 'endpoint', 'credential');
      return build('发起凭据请求', target ? shortUrl(target) : undefined, target);
    }
    case 'request_read_access': {
      const p = readStr(args, 'path');
      const paths = Array.isArray(args.paths) ? args.paths.filter((x): x is string => typeof x === 'string') : [];
      const target = p ? shortPath(p) : paths.length ? `${shortPath(paths[0])}${paths.length > 1 ? ` 等 ${paths.length} 处` : ''}` : undefined;
      return build('申请只读权限', target, p ?? paths.join(', '));
    }
    case 'activate_tools': {
      const groups = Array.isArray(args.groups) ? args.groups.filter((x): x is string => typeof x === 'string') : [];
      const detail = groups.length ? groups.join(', ') : undefined;
      return build('启用工具组', detail, detail);
    }
    case 'update_steps': {
      const steps = Array.isArray(args.steps) ? args.steps : [];
      const active = steps.find(
        (s): s is { title?: string; status?: string } =>
          !!s && typeof s === 'object' && (s as { status?: string }).status === 'in_progress',
      );
      const detail = typeof active?.title === 'string' && active.title.trim()
        ? active.title.trim()
        : steps.length ? `${steps.length} 个阶段` : undefined;
      return build('更新任务进度', detail, detail);
    }
    case 'ask_user': {
      const q = readStr(args, 'question', 'text');
      return build('向用户提问', q, q);
    }
    case 'report_task': {
      const status = readStr(args, 'status');
      return build('提交任务结果', status, status);
    }
    case 'subagent_run': {
      const role = readStr(args, 'role');
      const mode = readStr(args, 'mode');
      const scenario = readStr(args, 'scenario');
      const roleLabel =
        role === 'general' || role === 'worker'
        || mode === 'writable' || mode === 'execute' || mode === 'file_write' || mode === 'host_execute'
        || scenario === 'scoped_delivery'
          ? '子代理执行'
          : role === 'explore'
            ? '子代理探索'
            : '子代理调研';
      if (userSummary) return build(roleLabel, userSummary, userSummary, `${roleLabel}：${userSummary}`);
      const task = readStr(args, 'task', 'prompt');
      return build(roleLabel, task, task);
    }
    case 'subagent_send': {
      if (readStr(args, 'envelope_id')) {
        const text = readStr(args, 'text', 'option_id');
        return build('答复子代理', text, text);
      }
      const text = readStr(args, 'text') ?? readStr(args, 'delegation_id');
      return build('继续子代理', text, text);
    }
    case 'subagent_wait': {
      const view = readStr(args, 'view');
      const id = readStr(args, 'delegation_id', 'id');
      if (view === 'evidence') return build('查阅子代理证据', id, id);
      if (view === 'output') return build('读取子代理报告', id, id);
      if (args.wait === false) return build('查看子代理状态', id, id);
      return build('等待子代理', id, id);
    }
    case 'subagent_stop': {
      const id = readStr(args, 'delegation_id', 'id');
      return build('停止子代理', id, id);
    }
    case 'subagent_status':
    case 'subagent_message':
    case 'subagent_report':
    case 'subagent_answer': {
      const id = readStr(args, 'delegation_id', 'id');
      return build('协作子代理', id, id);
    }
    case 'task_checkpoint': {
      const goal = readStr(args, 'goal', 'stage');
      return build('记录任务检查点', goal, goal);
    }
    default: {
      if (name.startsWith('gui_')) {
        const target = userSummary ?? readStr(args, 'title', 'text', 'key', 'window_id');
        return build('界面操作', target, target, userSummary);
      }
      const fallback = userSummary ?? readStr(args, 'path', 'file_path', 'command', 'query', 'url', 'question');
      return build(name, fallback, fallback, userSummary);
    }
  }
}

export function formatStepTitle(messageTitle: string, calls: Call[]): string {
  if (messageTitle.trim()) return messageTitle.trim();
  if (!calls.length) return '处理本轮请求';
  const workCalls = calls.filter(c => c.tool_name !== 'update_steps');
  const effective = workCalls.length ? workCalls : calls;
  if (effective.length === 1) {
    return formatCallSummary(effective[0]).headline;
  }

  // Group identical tool names for cleaner plural titles
  const uniqueNames = new Set(effective.map(c => c.tool_name));
  if (uniqueNames.size === 1) {
    const first = formatCallSummary(effective[0]);
    const tool = effective[0].tool_name;
    if (tool === 'file_read' || tool === 'read_file') {
      return `读取 ${effective.length} 个文件${first.detail ? `（${first.detail} 等）` : ''}`;
    }
    if (tool === 'search_text') {
      return `搜索 ${effective.length} 处文本${first.detail ? `（${first.detail} 等）` : ''}`;
    }
    if (tool === 'web_search') {
      return `网页搜索 ${effective.length} 次${first.detail ? `（${first.detail} 等）` : ''}`;
    }
    if (tool === 'web_fetch') {
      return `抓取 ${effective.length} 个网页${first.detail ? `（${first.detail} 等）` : ''}`;
    }
    return `${first.label} × ${effective.length}`;
  }

  // If all calls are read-only explore tools, summarize the breakdown concisely
  if (effective.every(c => READ_ONLY_EXPLORE_TOOLS.has(c.tool_name))) {
    return summarizeExploreCalls(effective);
  }

  // Mixed action calls: show first 2 headlines
  const heads = effective.slice(0, 2).map(c => formatCallSummary(c).headline);
  return effective.length > 2 ? `${heads.join(' · ')} 等 ${effective.length} 项` : heads.join(' · ');
}

function summarizeExploreCalls(calls: Call[], stepCount?: number): string {
  const counts = {
    read: 0,
    search: 0,
    list: 0,
    web: 0,
    other: 0,
  };
  for (const call of calls) {
    const n = call.tool_name;
    if (n === 'file_read' || n === 'read_file' || n === 'read_attachment' || n === 'read_image' || n === 'memory_get' || n === 'output_read') {
      counts.read += 1;
    } else if (n === 'search_text' || n === 'memory_search' || n === 'context_find' || n === 'code_navigate') {
      counts.search += 1;
    } else if (n === 'list_files' || n === 'gui_list_windows') {
      counts.list += 1;
    } else if (n === 'web_search' || n === 'web_fetch' || n === 'web_map' || n === 'web_scan') {
      counts.web += 1;
    } else {
      counts.other += 1;
    }
  }
  const parts: string[] = [];
  if (counts.read) parts.push(`读取 ${counts.read} 项`);
  if (counts.search) parts.push(`搜索 ${counts.search} 次`);
  if (counts.list) parts.push(`浏览 ${counts.list} 次`);
  if (counts.web) parts.push(`联网查阅 ${counts.web} 次`);
  if (counts.other) parts.push(`检查 ${counts.other} 项`);
  const detail = parts.join('、') || `${calls.length} 次只读检查`;
  return stepCount !== undefined ? `连续查阅 ${stepCount} 步（${detail}）` : `查阅资料（${detail}）`;
}

export function isStepsOnlyStep(item: StepItem): boolean {
  if (item.body || item.title || item.message?.interrupted) return false;
  if (!item.calls.length) return false;
  return item.calls.every(c => c.tool_name === 'update_steps' && c.state === 'succeeded');
}

export function isReadOnlyExploreStep(item: StepItem): boolean {
  if (item.body || item.title || item.message?.interrupted) return false;
  if (!item.calls.length) return false;
  if (!item.calls.every(c => c.state === 'succeeded')) return false;
  const workCalls = item.calls.filter(c => c.tool_name !== 'update_steps');
  if (!workCalls.length) return false;
  return workCalls.every(c => READ_ONLY_EXPLORE_TOOLS.has(c.tool_name));
}

export function groupProcessEntries(items: StepItem[], hasStepsRail: boolean): ProcessEntry[] {
  const filtered = hasStepsRail ? items.filter(item => !isStepsOnlyStep(item)) : items;
  const entries: ProcessEntry[] = [];
  let runBuffer: StepItem[] = [];

  const flush = () => {
    if (!runBuffer.length) return;
    if (runBuffer.length === 1) {
      entries.push({ kind: 'step', item: runBuffer[0] });
    } else {
      const workCalls = runBuffer.flatMap(item => item.calls.filter(c => c.tool_name !== 'update_steps'));
      entries.push({
        kind: 'explore_group',
        key: `explore-${runBuffer[0].key}-${runBuffer[runBuffer.length - 1].key}`,
        items: runBuffer,
        summary: summarizeExploreCalls(workCalls, runBuffer.length),
        callCount: workCalls.length,
      });
    }
    runBuffer = [];
  };

  for (const item of filtered) {
    if (isReadOnlyExploreStep(item)) {
      runBuffer.push(item);
    } else {
      flush();
      entries.push({ kind: 'step', item });
    }
  }
  flush();
  return entries;
}
