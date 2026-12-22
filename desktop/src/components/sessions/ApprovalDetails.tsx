/** Plain-language approval summary with collapsed technical code/diff details. */
import type { ApprovalDisplay, Snapshot } from '../../api';
import { Badge, type BadgeTone } from '../ui';

type ApprovalPayload = NonNullable<Snapshot['approval']>;

const ROUTE_LABELS: Record<string, string> = {
 guardrail: '红线护栏',
 review: '智能审查',
 appeal: '人工申诉',
 review_fallback: '审查回退',
 local_rule: '本地规则',
 session_grant: '会话授权',
 ask: '手动审批',
};

const ACTION_LABELS: Record<string, string> = {
 code_run: '执行脚本',
 bg_start: '后台进程',
 file_write: '写入文件',
 file_patch: '修改文件',
 web_execute_js: '浏览器脚本',
 credential_request: '外部请求',
 request_read_access: '只读授权',
 memory_write: '修改记忆',
 project_revise: '变更项目范围',
};

function cleanReason(raw: string): string {
 const trimmed = raw.trim();
 if (trimmed.startsWith('护栏拦截：')) return trimmed.slice('护栏拦截：'.length).trim();
 if (trimmed.startsWith('护栏确认：')) return trimmed.slice('护栏确认：'.length).trim();
 return trimmed;
}

export function resolveApprovalDisplay(approval: ApprovalPayload): ApprovalDisplay {
 if (approval.display) return approval.display;
 const tool = approval.snapshot?.tool || 'unknown';
 const args = (approval.snapshot?.arguments && typeof approval.snapshot.arguments === 'object'
  ? approval.snapshot.arguments : {}) as Record<string, unknown>;
 const preview = (approval.snapshot?.preview && typeof approval.snapshot.preview === 'object'
  ? approval.snapshot.preview : {}) as Record<string, unknown>;
 const assess = approval.assessment;
 const rawRisk = (assess?.risk || '').toLowerCase();
 const risk_level: ApprovalDisplay['risk_level'] =
  rawRisk === 'high' || rawRisk === 'critical' ? 'high' : rawRisk === 'medium' ? 'medium' : 'low';
 const risk_label = risk_level === 'high' ? '高风险' : risk_level === 'medium' ? '中风险' : '常规确认';
 const route = assess?.route || 'ask';
 const route_label = ROUTE_LABELS[route] || route;
 const action_label = ACTION_LABELS[tool] || tool;

 let title = assess?.summary || `${action_label}`;
 const facts: { label: string; value: string }[] = [];
 let detail_kind: ApprovalDisplay['detail_kind'] = 'json';
 let detail_label = `查看技术详情（${tool}）`;
 let detail_text = '';

 if (tool === 'code_run' || tool === 'bg_start') {
  const script = String(preview.script ?? args.script ?? '');
  const lang = String(preview.type ?? args.type ?? 'python');
  const langLabel = lang === 'python' ? 'Python' : 'PowerShell';
  const summary = typeof args.summary === 'string' ? args.summary.trim() : '';
  title = summary
   ? `${tool === 'bg_start' ? '启动后台进程' : '执行脚本'}：${summary}`
   : (assess?.summary || (tool === 'bg_start' ? '启动后台进程' : `执行 ${langLabel} 脚本`));
  if (preview.cwd || args.cwd) facts.push({ label: '执行目录', value: String(preview.cwd ?? args.cwd) });
  facts.push({ label: '运行环境', value: langLabel });
  const lines = script ? script.split(/\r?\n/).length : 0;
  detail_kind = 'script';
  detail_label = `查看 ${langLabel} 脚本源码（${lines} 行）`;
  detail_text = script;
 } else if (tool === 'file_write' || tool === 'file_patch') {
  const target = String(preview.path ?? args.path ?? '');
  title = target ? `${tool === 'file_patch' ? '局部修改文件' : '写入文件'}：${target}` : action_label;
  if (target) facts.push({ label: '目标路径', value: target });
  const diff = typeof preview.diff === 'string' ? preview.diff : '';
  if (diff) {
   detail_kind = 'diff';
   detail_label = '查看文件改动 Diff';
   detail_text = diff;
  } else {
   detail_text = JSON.stringify(approval.snapshot.preview ?? approval.snapshot.arguments, null, 2);
  }
 } else if (tool === 'web_execute_js') {
  const script = String(args.script ?? preview.script ?? '');
  title = assess?.summary || '在已登录浏览器中执行脚本';
  detail_kind = 'script';
  detail_label = `查看浏览器 JS 脚本（${script ? script.split(/\r?\n/).length : 0} 行）`;
  detail_text = script;
 } else {
  detail_text = JSON.stringify(approval.snapshot.preview ?? approval.snapshot.arguments, null, 2);
 }

 const why = cleanReason(assess?.reason || '') || cleanReason(assess?.summary || '') || '当前审批策略要求执行前由你确认。';
 const consequence = risk_level === 'high'
  ? '可能对文件、仓库历史或敏感配置造成不可逆影响，请确认后再放行。'
  : '该操作会产生外部效果，请确认是否继续。';

 return {
  title,
  action_label,
  risk_level,
  risk_label,
  route_label,
  why,
  consequence,
  facts,
  detail_kind,
  detail_label,
  detail_text,
  tool,
 };
}

function riskTone(level: ApprovalDisplay['risk_level']): BadgeTone {
 if (level === 'high') return 'danger';
 if (level === 'medium') return 'warning';
 return 'neutral';
}

function DiffBlock({ text }: { text: string }) {
 const lines = text.split(/\r?\n/);
 return <pre className="mt-2 max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-[8px] border border-hairline bg-well p-2.5 font-mono text-[11px] leading-relaxed text-ink shadow-[var(--shadow-well)]">
  {lines.map((line, i) => {
   const cls = line.startsWith('+++') || line.startsWith('---') || line.startsWith('@@')
    ? 'text-ink-faint'
    : line.startsWith('+')
     ? 'text-success'
     : line.startsWith('-')
      ? 'text-danger'
      : 'text-ink-soft';
   return <span key={i} className={`block ${cls}`}>{line || ' '}</span>;
  })}
 </pre>;
}

export function ApprovalDetails({ approval }: { approval: ApprovalPayload }) {
 const d = resolveApprovalDisplay(approval);
 const highRisk = d.risk_level === 'high';
 return <>
  <div className="flex flex-wrap items-center gap-1.5">
   <p className="text-[13.5px] font-semibold text-ink">{d.title}</p>
   <Badge tone={riskTone(d.risk_level)} size="sm" dot={highRisk}>{d.risk_label}</Badge>
   <Badge tone="neutral" size="sm">{d.route_label}</Badge>
  </div>

  <div className={`mt-2 rounded-[8px] border px-3 py-2 text-[12px] leading-relaxed ${
   highRisk
    ? 'border-danger/25 bg-danger-soft/50 text-ink'
    : 'border-hairline bg-well/70 text-ink-soft'
  }`}>
   <p className="font-medium text-ink">{d.why}</p>
   {d.consequence && <p className="mt-0.5 text-ink-soft">{d.consequence}</p>}
  </div>

  {!!d.facts.length && <dl className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[11.5px]">
   {d.facts.map((fact, idx) => <div key={idx} className="flex items-baseline gap-1.5">
    <dt className="text-ink-faint">{fact.label}</dt>
    <dd className="font-mono text-ink-soft break-all">{fact.value}</dd>
   </div>)}
  </dl>}

  <p className="mt-2 text-[11.5px] text-ink-faint">
   {approval.session_grant_key
    ? '可仅授权本次，或在本会话内放行同类操作（重启或拒绝后失效）。'
    : '高危或专项操作仅授权本次，不会自动允许后续操作。'}
  </p>

  <details className="mt-2.5">
   <summary className="cursor-pointer select-none text-[12px] text-ink-soft hover:text-ink">
    {d.detail_label}
   </summary>
   <p className="mt-1.5 text-[11px] text-ink-faint">底层工具：<span className="font-mono">{d.tool}</span></p>
   {d.detail_kind === 'diff'
    ? <DiffBlock text={d.detail_text}/>
    : <pre className="mt-1.5 max-h-56 overflow-auto whitespace-pre-wrap break-words rounded-[8px] border border-hairline bg-well p-3 font-mono text-[11px] leading-relaxed text-ink shadow-[var(--shadow-well)]">{d.detail_text}</pre>}
  </details>
 </>;
}
