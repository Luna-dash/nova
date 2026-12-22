import { ArtifactCards } from './Artifacts';
import { ArtifactDocument } from './ArtifactDocument';
import { StaticDocument } from './StaticDocument';
import { MessageImages } from '../sessions/ImageAttachments';
/** NOVA data adapter for Kiki's conversation and activity lanes. */
import { memo, useEffect, useMemo, useRef, useState } from 'react';
import { AlertTriangle, Check, ChevronDown, ChevronRight, Circle, GitBranch, LoaderCircle, Minus, Wrench, X, ICON_STROKE_WIDTH } from '../ui/icons';
import { AgentAvatar } from '../ui/AgentAvatar';
import { textOf, type RunStepItem, type Snapshot } from '../../api';
import { mergeSubagentsWithLive, useSessionLive, useSessionSubagentLive } from '../../sessionLiveStore';
import { MessageTime } from './MessageTime';
import { ActivityRow, type ActivityTone } from './ActivityRow';
import { formatCallSummary, formatStepTitle, groupProcessEntries, type StepItem } from './stepSummary';
type Call = Snapshot['calls'][number];
type Live = Snapshot['live'];
type SubagentChild = NonNullable<Snapshot['subagents']>['children'][number];
const LivePreview = memo(function LivePreview({live}: {live: NonNullable<Live>}) {
 const label = live.phase === 'approval' ? `等待操作授权 · ${live.tool ?? '工具'}` : live.phase === 'maintenance' ? (live.label || '正在维护任务记忆') : live.phase === 'retry' ? `等待重试 · 第 ${live.retry ?? 1} 次 · ${Math.ceil(live.delay ?? 0)} 秒后` : live.phase === 'tool' ? `正在执行 ${live.tool ?? '工具'}` : null;
 return <div data-live-preview className="space-y-2 text-[length:calc(var(--nova-chat-font-size,13.5px)*0.94)] leading-[var(--nova-line-height,1.5)] text-ink">
  {label && <div role="status" className="text-[12px] text-ink-faint">{label}</div>}
  {live.thinking && <details data-live-thinking open={!live.text} className="rounded-[8px] border border-hairline/70 bg-well/70 px-2.5 py-1.5 text-[12px] text-ink-soft">
   <summary className="cursor-pointer select-none text-[11.5px] font-medium text-ink-faint">思考过程</summary>
   <div className="mt-1.5 max-h-40 overflow-y-auto whitespace-pre-wrap break-words font-mono text-[11.5px] leading-relaxed">{live.thinking}</div>
  </details>}
  {live.text && <div className="nova-message-body break-words"><StaticDocument mode="streaming" className="nova-markdown">{live.text}</StaticDocument></div>}
  {live.truncated && <div className="text-[12px] text-ink-faint">预览已达长度上限，完整内容将在生成结束后显示。</div>}
 </div>;
});
function parse(value: string | null | undefined): unknown { try { return value ? JSON.parse(value) : null; } catch { return value; } }
function display(value: unknown): string { return typeof value === 'string' ? value : JSON.stringify(value, null, 2) ?? ''; }
function matchSubagentChild(call: Call, args: unknown, result: unknown, children?: SubagentChild[]): SubagentChild | undefined {
 if (!children?.length || (call.tool_name !== 'subagent_run' && call.tool_name !== 'subagent_send')) return undefined;
 if (call.tool_name === 'subagent_run') {
  const byOrigin = children.find(c => c.origin_call_id && c.origin_call_id === call.id);
  if (byOrigin) return byOrigin;
 }
 const resObj = result && typeof result === 'object' ? (result as Record<string, unknown>) : null;
 const argObj = args && typeof args === 'object' ? (args as Record<string, unknown>) : null;
 const id = (typeof resObj?.delegation_id === 'string' && resObj.delegation_id) ||
            (typeof argObj?.delegation_id === 'string' && argObj.delegation_id) || '';
 if (id) return children.find(c => c.id === id);
 if (call.tool_name === 'subagent_run') {
  const task = typeof argObj?.task === 'string' ? argObj.task : '';
  if (task) return children.find(c => c.parent_run === call.run_id && c.task === task);
 }
 return undefined;
}
export const ToolCard = memo(function ToolCard({call, runStatus, subagents}: {call: Call; runStatus?: string; subagents?: Snapshot['subagents']}) {
 const [expanded, setExpanded] = useState(false);
 const args = parse(call.args_json);
 const result = parse(call.result_json);
 const summary = formatCallSummary(call);
 const active = ['running', 'waiting_user', 'waiting_approval', 'stopping'].includes(runStatus ?? '');
 const live = active && !call.result_json && ['planned', 'dispatch_intent'].includes(call.state);
 const waiting = live && (runStatus === 'waiting_user' || runStatus === 'waiting_approval');
 const isSubagentTool = call.tool_name === 'subagent_run' || call.tool_name === 'subagent_send';
 const argObj = args && typeof args === 'object' ? (args as Record<string, unknown>) : null;
 const child = matchSubagentChild(call, args, result, subagents?.children);
 const childLiveMeta = live && child && child.active
  ? [child.steps ? `第${child.steps}步` : '', child.live?.phase === 'tool' && child.live.tool ? child.live.tool : child.status === 'waiting_approval' ? '待审批' : child.status === 'waiting' ? '待回答' : ''].filter(Boolean).join(' · ')
  : '';
 const cardLabel = isSubagentTool && child?.scenario_name ? `${summary.label} · ${child.scenario_name}` : summary.label;
 const label = childLiveMeta || (call.state === 'succeeded' ? '成功' : call.state === 'failed' ? '失败' : call.state === 'unknown' ? '结果待核查' : call.state === 'cancelled' ? '已中断' : waiting ? (runStatus === 'waiting_user' ? '等待回答' : '等待审批') : live ? (call.state === 'planned' ? '等待执行' : '执行中') : '未执行');
 const tone: ActivityTone = call.state === 'failed' ? 'danger' : call.state === 'unknown' || waiting || (live && (child?.status === 'waiting_approval' || child?.status === 'waiting')) ? 'warn' : live ? 'accent' : 'plain';
 const Icon = call.state === 'succeeded' ? Check : call.state === 'failed' || call.state === 'cancelled' ? X : call.state === 'unknown' ? AlertTriangle : live && !waiting ? LoaderCircle : Circle;
 const directReport = isSubagentTool && result && typeof result === 'object' && typeof (result as Record<string, unknown>).report === 'string'
  ? String((result as Record<string, unknown>).report) : null;
 const reportText = directReport
  ?? (call.tool_name === 'subagent_run' && argObj?.background === true && call.state === 'succeeded' && child && !child.active ? child.report : null);
 return <ActivityRow attrs={{'data-tool-id': call.id, 'data-tool-state': call.state}} glyph={<Wrench size={14} strokeWidth={ICON_STROKE_WIDTH}/>} label={cardLabel} detail={summary.detail ? <span title={summary.fullDetail ?? summary.detail}>{summary.detail}</span> : undefined} tone={tone} meta={label} metaWidth="auto" status={<Icon size={13} strokeWidth={ICON_STROKE_WIDTH} className={live && !waiting ? 'animate-spin motion-reduce:animate-none' : ''}/>} expanded={expanded} onToggle={() => setExpanded(v => !v)}>
 {expanded && <div className="space-y-2">
 {reportText && <div className="rounded-[8px] border border-hairline/80 bg-well px-3 py-2 shadow-[var(--shadow-well)]"><div className="mb-1 text-[11px] text-ink-faint">子代理报告（未验证）</div><pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words font-sans text-[12px] text-ink">{reportText}</pre></div>}
 <div className="rounded-[8px] border border-hairline/80 bg-well px-3 py-2 shadow-[var(--shadow-well)]"><div className="mb-1 text-[11px] text-ink-faint">参数 · <span className="font-mono">{call.tool_name}</span></div><pre className="max-h-80 overflow-auto whitespace-pre-wrap break-all font-mono text-[12px] text-ink-soft">{display(args)}</pre></div>
 {result !== null && <div className="rounded-[8px] border border-hairline/80 bg-well px-3 py-2 shadow-[var(--shadow-well)]"><div className="mb-1 text-[11px] text-ink-faint">结果</div><pre className="max-h-80 overflow-auto whitespace-pre-wrap break-all font-mono text-[12px] text-ink-soft">{display(result)}</pre></div>}
 </div>}
 </ActivityRow>;
});
type Message = Snapshot['messages'][number];
const activeStatuses = ['running', 'waiting_user', 'waiting_approval', 'stopping'];
function prose(message: Message) {
 const raw = textOf(message.content);
 const summary = raw.match(/<summary[^>]*>([\s\S]*?)<\/summary>/i)?.[1]?.trim();
 const body = raw.replace(/<summary[^>]*>[\s\S]*?<\/summary>/gi, '').trim();
 return { body, title: summary || body.split('\n').find(line => line.trim())?.trim().slice(0, 160) || '' };
}
function StepRail({steps, active}: {steps: RunStepItem[]; active: boolean}) {
 const [open, setOpen] = useState(active);
 const isOpen = active || open;
 const doneCount = steps.filter(s => s.status === 'done').length;
 const failedCount = steps.filter(s => s.status === 'failed').length;
 return <div data-step-rail data-step-rail-open={isOpen} className="rounded-[8px] border border-hairline/70 bg-well/60 px-2.5 py-1.5 text-[12px]">
  {active ? <div className="mb-1 flex items-center justify-between gap-2 text-[11.5px] text-ink-faint">
   <span className="font-medium text-ink-soft">任务阶段</span>
   <span className="tabular-nums">{doneCount}/{steps.length}</span>
  </div> : <button type="button" aria-expanded={isOpen} onClick={() => setOpen(v => !v)} className="-my-0.5 flex w-full items-center gap-1.5 py-0.5 text-left text-[11.5px] text-ink-soft hover:text-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-selected-ink">
   {isOpen ? <ChevronDown size={12} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true" className="shrink-0"/> : <ChevronRight size={12} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true" className="shrink-0"/>}
   <span className="font-medium">已完成 {doneCount}/{steps.length} 个阶段</span>
   {failedCount > 0 && <span className="text-danger">· {failedCount} 项失败</span>}
  </button>}
  {isOpen && <ol className={`space-y-1 ${active ? '' : 'mt-1.5'}`}>
   {steps.map((step, index) => {
    const icon = step.status === 'done'
     ? <Check size={12} strokeWidth={ICON_STROKE_WIDTH} className="mt-0.5 shrink-0 text-success"/>
     : step.status === 'in_progress'
      ? <LoaderCircle size={12} strokeWidth={ICON_STROKE_WIDTH} className="mt-0.5 shrink-0 animate-spin text-accent motion-reduce:animate-none"/>
      : step.status === 'failed'
       ? <X size={12} strokeWidth={ICON_STROKE_WIDTH} className="mt-0.5 shrink-0 text-danger"/>
       : step.status === 'skipped'
        ? <Minus size={12} strokeWidth={ICON_STROKE_WIDTH} className="mt-0.5 shrink-0 text-ink-faint"/>
        : <Circle size={11} strokeWidth={ICON_STROKE_WIDTH} className="mt-0.5 shrink-0 text-ink-faint"/>;
    const textTone = step.status === 'in_progress'
     ? 'font-medium text-ink'
     : step.status === 'failed'
      ? 'text-danger'
      : step.status === 'skipped'
       ? 'line-through text-ink-faint'
       : step.status === 'done'
        ? 'text-ink-soft'
        : 'text-ink-faint';
    return <li key={`${index}-${step.title}`} data-step-status={step.status} className="flex items-start gap-2 leading-4">
     {icon}
     <span className={`min-w-0 break-words ${textTone}`}>{step.title}</span>
    </li>;
   })}
  </ol>}
 </div>;
}
type DocumentContext = { session: string; workspace: string; artifactCalls: Call[] };
function Step({item, runStatus, open, toggle, document, subagents}: {document: DocumentContext; item: StepItem; runStatus?: string; open: boolean; toggle: () => void; subagents?: Snapshot['subagents']}) {
 const { message, calls, body, title: rawTitle } = item;
 const title = formatStepTitle(rawTitle, calls);
 const failed = calls.some(c => c.state === 'failed');
 const uncertain = calls.some(c => c.state === 'unknown');
 return <div data-process-step={message?.id ?? 'unlinked'} className="group/msg min-w-0">
  <button type="button" aria-expanded={open} onClick={toggle} className="-my-1 flex w-full items-start gap-2 py-1 text-left text-[12px] leading-5 text-ink-soft hover:text-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-selected-ink">
   {open ? <ChevronDown size={12} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true" className="mt-1 shrink-0"/> : <ChevronRight size={12} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true" className="mt-1 shrink-0"/>}<span className="min-w-0 break-words">{title}</span>
   <MessageTime at={message?.created_at}/>
   {(failed || uncertain || message?.interrupted) && <span className="shrink-0 text-ink-faint">{uncertain ? '结果待核查' : failed ? '有操作失败' : '已中断'}</span>}
  </button>
  {open && <div className="space-y-2 pt-2 pl-5">
   {body && <div className="nova-message-body text-[length:calc(var(--nova-chat-font-size,13.5px)*0.93)] leading-[var(--nova-line-height,1.5)] text-ink"><ArtifactDocument session={document.session} workspace={document.workspace} calls={document.artifactCalls}>{body}</ArtifactDocument></div>}
   {calls.map(c => <ToolCard key={c.id} call={c} runStatus={runStatus} subagents={subagents}/>)}
  </div>}
 </div>;
}
function ExploreGroup({groupKey, items, summary, runStatus, open, toggle, openSteps, toggleStep, document, subagents}: {
 document: DocumentContext;
 groupKey: string;
 items: StepItem[];
 summary: string;
 runStatus?: string;
 open: boolean;
 toggle: () => void;
 openSteps: Set<string>;
 toggleStep: (key: string) => void;
 subagents?: Snapshot['subagents'];
}) {
 return <div data-explore-group={groupKey} className="min-w-0">
  <button type="button" aria-expanded={open} onClick={toggle} className="-my-1 flex w-full items-start gap-2 py-1 text-left text-[12px] leading-5 text-ink-faint hover:text-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-selected-ink">
   {open ? <ChevronDown size={12} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true" className="mt-1 shrink-0"/> : <ChevronRight size={12} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true" className="mt-1 shrink-0"/>}
   <span className="min-w-0 break-words">{summary}</span>
  </button>
  {open && <div className="mt-1.5 flex flex-col gap-2 border-l border-hairline/70 pl-3">
   {items.map(item => <Step document={document} key={item.key} item={item} runStatus={runStatus} open={openSteps.has(item.key)} toggle={() => toggleStep(item.key)} subagents={subagents}/>)}
  </div>}
 </div>;
}
const Process = memo(function Process({messages, calls, status, live, runSteps, showPlan = true, document, subagents}: {document: DocumentContext; messages: Message[]; calls: Call[]; status?: string; live?: Live; runSteps?: RunStepItem[]; showPlan?: boolean; subagents?: Snapshot['subagents']}) {
 const active = activeStatuses.includes(status ?? '');
 const [expanded, setExpanded] = useState(false);
 const [openSteps, setOpenSteps] = useState<Set<string>>(() => new Set());
 const viewport = useRef<HTMLDivElement>(null);
 const contents = useRef<HTMLDivElement>(null);
 const following = useRef(true);
 const visible = active || expanded;
 const detailed = openSteps.size > 0;
 useEffect(() => {
  const el = viewport.current, inner = contents.current;
  if (!visible || !el || !inner) return;
  const resize = new ResizeObserver(() => {
   if (following.current) el.scrollTop = el.scrollHeight;
  });
  resize.observe(el); resize.observe(inner);
  return () => resize.disconnect();
 }, [visible]);
 const toggleStep = (key: string) => {
  following.current = false;
  setOpenSteps(previous => {
   const next = new Set(previous);
   if (next.has(key)) next.delete(key); else next.add(key);
   return next;
  });
 };
 const hasPlan = !!runSteps?.length;
 const hasStepsRail = showPlan && hasPlan;
 const entries = useMemo(() => {
  const matched = new Set(messages.map(m => m.id));
  const remaining = calls.filter(c => c.message_seq == null || !matched.has(c.message_seq));
  const stepItems: StepItem[] = messages.map(m => {
   const text = prose(m);
   return { key: String(m.id), message: m, calls: calls.filter(c => c.message_seq === m.id), body: text.body, title: text.title };
  });
  if (remaining.length > 0) {
   stepItems.push({ key: 'remaining', calls: remaining, body: '', title: '' });
  }
  return groupProcessEntries(stepItems, hasPlan);
 }, [messages, calls, hasPlan]);
 if (!entries.length && !live && !hasStepsRail) return null;
 const currentStep = hasStepsRail ? runSteps!.find(s => s.status === 'in_progress') : undefined;
 const doneSteps = hasStepsRail ? runSteps!.filter(s => s.status === 'done').length : 0;
 return <section data-process-panel data-details-expanded={detailed} aria-label="执行过程" className="nova-process flex min-h-0 flex-col overflow-hidden rounded-[var(--nova-bubble-radius,12px)] border border-[color:var(--nova-frame-border,var(--color-hairline))] bg-panel shadow-[var(--nova-frame-shadow,var(--shadow-card))]" style={{maxHeight: detailed ? 'var(--process-max-height, 240px)' : 'min(240px, var(--process-max-height, 240px))'}}>
  <div className="shrink-0 px-[var(--nova-process-pad-x,11px)] py-[var(--nova-process-pad-y,7px)] text-[12px] text-ink-faint">
   {active ? <div className="flex items-center gap-2"><AgentAvatar role="general" size={18} status="working"/><LoaderCircle size={12} strokeWidth={ICON_STROKE_WIDTH} className="animate-spin motion-reduce:animate-none"/><span className="shrink-0">执行过程</span>{currentStep && <span className="min-w-0 truncate text-ink-soft">· {currentStep.title}</span>}{hasStepsRail && <span className="ml-auto shrink-0 tabular-nums">{doneSteps}/{runSteps!.length}</span>}</div> : <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)} className="-my-1 flex w-full items-center gap-2 py-1 text-left hover:text-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-selected-ink"><AgentAvatar role="general" size={18} status={status === 'failed' ? 'error' : status === 'completed' ? 'done' : 'idle'}/>{expanded ? <ChevronDown size={12} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true" className="shrink-0"/> : <ChevronRight size={12} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true" className="shrink-0"/>}<span>{expanded ? '收起执行过程' : '查看执行过程'}</span><span className="tabular-nums">· {hasStepsRail ? `${doneSteps}/${runSteps!.length} 阶段` : `${messages.length || 1} 步`}</span>{status !== 'completed' && <span>· {status === 'failed' ? '执行失败' : '已中断'}</span>}</button>}
  </div>
  {visible && <div ref={viewport} data-process-scroll tabIndex={0} role="region" aria-label="过程记录" className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden overscroll-contain border-t border-[color:var(--nova-frame-border,var(--color-hairline))] px-[var(--nova-process-pad-x,11px)] py-[var(--nova-process-pad-y,7px)]" onScroll={() => {
   const el = viewport.current!;
   following.current = el.scrollHeight - el.scrollTop - el.clientHeight < 32;
  }}>
   <div ref={contents} className="flex flex-col gap-[var(--nova-message-gap,12px)]">
    {hasStepsRail && <StepRail steps={runSteps!} active={active}/>}
    {entries.map(entry => entry.kind === 'explore_group'
     ? <ExploreGroup document={document} key={entry.key} groupKey={entry.key} items={entry.items} summary={entry.summary} runStatus={status} open={openSteps.has(entry.key)} toggle={() => toggleStep(entry.key)} openSteps={openSteps} toggleStep={toggleStep} subagents={subagents}/>
     : <Step document={document} key={entry.item.key} item={entry.item} runStatus={status} open={openSteps.has(entry.item.key)} toggle={() => toggleStep(entry.item.key)} subagents={subagents}/>
    )}
    {live && <LivePreview live={live}/>}
   </div>
  </div>}
 </section>;
});
const EMPTY_CALLS: Call[] = [];
const terminalLabels: Partial<Record<string, string>> = {
 failed: '执行失败', cancelled: '已取消', interrupted: '已中断', needs_review: '结果待核查',
};

type TimelineBlock = { key: string; user?: Message; messages: Message[]; run: string };
type AssistantDerived = {
 status?: string;
 document: DocumentContext;
 calls: Call[];
 final?: Message;
 finalText: string;
 steps: Message[];
 hasSubagentCall: boolean;
};

interface ComputedTimeline {
 blocks: TimelineBlock[];
 callsByRun: Map<string, Call[]>;
 docsByRun: Map<string, DocumentContext>;
 blockDerived: (AssistantDerived | null)[];
 orphanRuns: { run: Snapshot['runs'][number]; calls: Call[]; document: DocumentContext; hasSubagentCall: boolean }[];
 lastAssistantByRun: Map<string, number>;
 terminalByInput: Map<number, string>;
}

const UserBlock = memo(function UserBlock({
 sessionId,
 user,
 run,
 terminal,
 busy,
 onBranch,
}: {
 sessionId: string;
 user: Message;
 run: string;
 terminal?: string;
 busy: boolean;
 onBranch?: (run: string) => void;
}) {
 return <div className="nova-timeline-history-item">
  <article data-message-seq={user.id} data-message-role="user" tabIndex={0} className="nova-user-message group/msg flex items-end gap-2.5">
   <div className="nova-user-meta flex shrink-0 items-center gap-1 whitespace-nowrap">
    <MessageTime at={user.created_at}/>
    {onBranch && <button type="button" aria-label="从此请求创建分支" title="从此请求创建分支（不会更改工作区文件）" disabled={busy} className="inline-flex size-6 shrink-0 items-center justify-center rounded-[6px] text-ink-faint opacity-0 pointer-events-none transition-opacity duration-[var(--kiki-motion-quick)] motion-reduce:transition-none group-hover/msg:opacity-100 group-hover/msg:pointer-events-auto group-focus-within/msg:opacity-100 group-focus-within/msg:pointer-events-auto [@media(hover:none)]:opacity-100 [@media(hover:none)]:pointer-events-auto hover:bg-hover hover:text-ink focus-visible:outline-2 focus-visible:outline-selected-ink disabled:cursor-not-allowed disabled:text-ink-faint" onClick={() => onBranch(run)}><GitBranch size={13} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true"/></button>}
   </div>
   <div className="nova-message-body min-w-0 max-w-[85%] rounded-[var(--nova-bubble-radius,14px)] border border-[color:var(--nova-frame-border,var(--color-hairline))] bg-bubble-user px-[var(--nova-bubble-pad-x,12.5px)] py-[var(--nova-bubble-pad-y,7px)] text-[length:var(--nova-chat-font-size,13.5px)] leading-[var(--nova-line-height,1.5)] whitespace-pre-wrap break-words text-ink shadow-[var(--nova-frame-shadow,var(--shadow-rim-top))]"><MessageImages session={sessionId} content={user.content}/>{textOf(user.content)}</div>
  </article>
  {terminal && <div data-run-id={run} className="mt-1.5 text-[12px] font-medium text-ink-soft">{terminal}</div>}
 </div>;
});

const AssistantBlock = memo(function AssistantBlock({
 sessionId,
 workspace,
 run,
 info,
 live,
 runSteps,
 showPlan,
 subagents,
 hideArtifacts,
}: {
 sessionId: string;
 workspace: string;
 run: string;
 info: AssistantDerived;
 live: Live;
 runSteps?: RunStepItem[];
 showPlan: boolean;
 subagents?: Snapshot['subagents'];
 hideArtifacts: boolean;
}) {
 return <div data-run-id={run}>
  {(info.steps.length > 0 || info.calls.length > 0 || !!live || !!(runSteps && runSteps.length > 0)) && <Process document={info.document} messages={info.steps} calls={info.calls} status={info.status} live={live} runSteps={runSteps} showPlan={showPlan} subagents={info.hasSubagentCall ? subagents : undefined}/>}
  {info.final && <article data-message-seq={info.final.id} data-message-role="assistant" tabIndex={0} className="group/msg nova-message-body text-[length:var(--nova-chat-font-size,13.5px)] leading-[var(--nova-line-height,1.5)] text-ink"><div className="mb-1.5 flex items-center gap-2"><AgentAvatar role="general" size={20} status="done"/><span className="text-[11.5px] font-medium text-ink-soft">NOVA</span></div><ArtifactDocument variant="answer" session={sessionId} workspace={workspace} calls={info.document.artifactCalls}>{info.finalText}</ArtifactDocument></article>}
  {!hideArtifacts && <ArtifactCards session={sessionId} calls={info.calls}/>}
  {['cancelled', 'interrupted', 'needs_review'].includes(info.status ?? '') && <span className={`mt-1.5 inline-flex items-center rounded-[5px] border px-2 py-0.5 text-[11px] font-medium ${info.status === 'needs_review' ? 'border-amber-rule/40 bg-amber-card text-amber-ink' : 'border-hairline bg-well text-ink-soft'}`}>{info.status === 'needs_review' ? '结果待核查' : '已中断'}</span>}
 </div>;
});

/**
 * Renders the settled history prefix independently of streaming `live` ticks.
 * When `live` text updates at high frequency, React skips this entire subtree
 * because none of its props change.
 */
const TimelineHistory = memo(function TimelineHistory({
 computed,
 tailIdx,
 sessionId,
 workspace,
 busy,
 runSteps,
 subagents,
 liveFallbackRunId,
 onBranch,
}: {
 computed: ComputedTimeline;
 tailIdx: number;
 sessionId: string;
 workspace: string;
 busy: boolean;
 runSteps?: Snapshot['run_steps'];
 subagents?: Snapshot['subagents'];
 liveFallbackRunId: string | null;
 onBranch?: (run: string) => void;
}) {
 const { blocks, blockDerived, lastAssistantByRun, terminalByInput } = computed;
 const ownsPlan = (run: string, assistantId?: number) =>
  liveFallbackRunId !== run && lastAssistantByRun.get(run) === assistantId;

 return <div data-timeline-history className="nova-timeline-history">
  {blocks.map((block, idx) => {
   if (idx === tailIdx) return null;
   if (block.user) {
    return <UserBlock
     key={block.key}
     sessionId={sessionId}
     user={block.user}
     run={block.run}
     terminal={terminalByInput.get(block.user.id)}
     busy={busy}
     onBranch={onBranch}
    />;
   }
   const info = blockDerived[idx]!;
   return <AssistantBlock
    key={block.key}
    sessionId={sessionId}
    workspace={workspace}
    run={block.run}
    info={info}
    live={null}
    runSteps={runSteps?.[block.run]}
    showPlan={ownsPlan(block.run, block.messages.at(-1)!.id)}
    subagents={info.hasSubagentCall ? subagents : undefined}
    hideArtifacts={false}
   />;
  })}
 </div>;
});

/**
 * Isolated tail component that subscribes to high-frequency streaming progress.
 * Only this tiny tail (at most the final block + orphan/fallback process panel)
 * re-renders on live token chunks, keeping updates O(1) regardless of history depth.
 */
const TimelineTail = memo(function TimelineTail({
 computed,
 tailIdx,
 snapshot,
 onBranch,
}: {
 computed: ComputedTimeline;
 tailIdx: number;
 snapshot: Snapshot;
 onBranch?: (run: string) => void;
}) {
 const sessionId = snapshot.session.id;
 const canShowLive = snapshot.busy && !snapshot.question && !snapshot.approval;
 const storeLive = useSessionLive(sessionId, snapshot.live);
 const subagentLive = useSessionSubagentLive(sessionId);
 const live = canShowLive ? (storeLive ?? null) : null;

 const effectiveSubagents = useMemo(
  () => mergeSubagentsWithLive(snapshot.subagents, subagentLive),
  [snapshot.subagents, subagentLive],
 );

 const { blocks, callsByRun, docsByRun, blockDerived, orphanRuns, lastAssistantByRun, terminalByInput } = computed;
 const tail = tailIdx >= 0 ? blocks[tailIdx] : undefined;
 const liveBlock = live && tail && !tail.user && tail.run === live.run_id ? tail : undefined;
 const ownsPlan = (run: string, assistantId?: number) =>
  !(live?.run_id === run && !liveBlock) && lastAssistantByRun.get(run) === assistantId;

 const liveFallbackDoc = useMemo<DocumentContext | null>(
  () => (live && liveBlock === undefined
   ? (docsByRun.get(live.run_id) ?? { session: snapshot.session.id, workspace: snapshot.session.workspace, artifactCalls: callsByRun.get(live.run_id) ?? EMPTY_CALLS })
   : null),
  [live, liveBlock, docsByRun, callsByRun, snapshot.session.id, snapshot.session.workspace],
 );

 return <div data-timeline-tail className="nova-timeline-tail">
  {tail && (tail.user ? (
   <UserBlock
    key={tail.key}
    sessionId={sessionId}
    user={tail.user}
    run={tail.run}
    terminal={terminalByInput.get(tail.user.id)}
    busy={snapshot.busy}
    onBranch={onBranch}
   />
  ) : (
   <AssistantBlock
    key={tail.key}
    sessionId={sessionId}
    workspace={snapshot.session.workspace}
    run={tail.run}
    info={blockDerived[tailIdx]!}
    live={liveBlock ? live : null}
    runSteps={snapshot.run_steps?.[tail.run]}
    showPlan={ownsPlan(tail.run, tail.messages.at(-1)!.id)}
    subagents={effectiveSubagents}
    hideArtifacts={Boolean(liveBlock)}
   />
  ))}
  {orphanRuns.map(({ run, calls, document, hasSubagentCall }) => (
   <Process
    document={document}
    key={`orphan-${run.id}`}
    messages={[]}
    calls={calls}
    status={run.status}
    runSteps={snapshot.run_steps?.[run.id]}
    showPlan={ownsPlan(run.id)}
    subagents={hasSubagentCall ? effectiveSubagents : undefined}
   />
  ))}
  {live && liveFallbackDoc && (
   <Process
    document={liveFallbackDoc}
    messages={[]}
    calls={EMPTY_CALLS}
    status="running"
    live={live}
    runSteps={snapshot.run_steps?.[live.run_id]}
    subagents={effectiveSubagents}
   />
  )}
  {snapshot.busy && !live && (
   <div role="status" className="flex items-center gap-2 py-2 text-[12px] text-ink-faint">
    <LoaderCircle size={13} strokeWidth={ICON_STROKE_WIDTH} className="animate-spin motion-reduce:animate-none"/>
    {snapshot.question ? '等待回答' : snapshot.approval ? '等待审批' : '正在执行…'}
   </div>
  )}
 </div>;
});

export const Timeline = memo(function Timeline({snapshot, onBranch}: {snapshot: Snapshot; onBranch?: (run: string) => void}) {
 // Reuse per-block derived objects across incremental sync / older-history prepends so
 // React.memo skips re-rendering unchanged UserBlock / AssistantBlock rows.
 const derivedCacheRef = useRef<{
  sessionKey: string;
  docs: Map<string, DocumentContext>;
  blocks: Map<string, {
   firstId: number;
   lastId: number;
   msgCount: number;
   status?: string;
   hasLaterAssistant: boolean;
   callCount: number;
   firstCall: Call | undefined;
   lastCall: Call | undefined;
   doc: DocumentContext;
   derived: AssistantDerived;
  }>;
 }>({ sessionKey: '', docs: new Map(), blocks: new Map() });

 const computed = useMemo<ComputedTimeline>(() => {
  const sessionKey = `${snapshot.session.id}\0${snapshot.session.workspace}`;
  if (derivedCacheRef.current.sessionKey !== sessionKey) {
   derivedCacheRef.current = { sessionKey, docs: new Map(), blocks: new Map() };
  }
  const prevDocs = derivedCacheRef.current.docs;
  const prevBlocks = derivedCacheRef.current.blocks;

  const nextBlocks: TimelineBlock[] = [];
  const lastInput = new Map<string, number>();
  const lastAssistant = new Map<string, number>();
  const known = new Set<number>();
  for (const m of snapshot.messages) {
   if (m.role === 'user') {
    lastInput.set(m.run, m.id);
    nextBlocks.push({key: `user-${m.id}`, user: m, messages: [], run: m.run});
    continue;
   }
   if (m.role !== 'assistant') continue;
   known.add(m.id);
   lastAssistant.set(m.run, m.id);
   const last = nextBlocks.at(-1);
   if (last && !last.user && last.run === m.run) last.messages.push(m);
   else nextBlocks.push({key: `assistant-${m.id}`, messages: [m], run: m.run});
  }
  const byRun = new Map<string, Call[]>();
  const byMsgSeq = new Map<number, Call[]>();
  const orphanByRun = new Map<string, Call[]>();
  for (const c of snapshot.calls) {
   let runList = byRun.get(c.run_id);
   if (!runList) { runList = []; byRun.set(c.run_id, runList); }
   runList.push(c);
   if (c.message_seq == null || !known.has(c.message_seq)) {
    let oList = orphanByRun.get(c.run_id);
    if (!oList) { oList = []; orphanByRun.set(c.run_id, oList); }
    oList.push(c);
   } else {
    let mList = byMsgSeq.get(c.message_seq);
    if (!mList) { mList = []; byMsgSeq.set(c.message_seq, mList); }
    mList.push(c);
   }
  }
  const runStatusMap = new Map(snapshot.runs.map(r => [r.id, r.status]));
  // A run can end before its first process panel. Keep the outcome by its last input.
  const terminalByInput = new Map<number, string>();
  for (const [run, id] of lastInput) {
   const label = terminalLabels[runStatusMap.get(run) ?? ''];
   if (label && !lastAssistant.has(run) && !byRun.has(run)) terminalByInput.set(id, label);
  }
  const nextDocs = new Map<string, DocumentContext>();
  const getDoc = (runId: string): DocumentContext => {
   let doc = nextDocs.get(runId);
   if (!doc) {
    const runCalls = byRun.get(runId) ?? EMPTY_CALLS;
    const prevDoc = prevDocs.get(runId);
    if (
     prevDoc &&
     prevDoc.artifactCalls.length === runCalls.length &&
     (runCalls.length === 0 || (
      prevDoc.artifactCalls[0] === runCalls[0] &&
      prevDoc.artifactCalls[runCalls.length - 1] === runCalls[runCalls.length - 1] &&
      prevDoc.artifactCalls.every((c, i) => c === runCalls[i])
     ))
    ) {
     doc = prevDoc;
    } else {
     doc = { session: snapshot.session.id, workspace: snapshot.session.workspace, artifactCalls: runCalls };
    }
    nextDocs.set(runId, doc);
   }
   return doc;
  };
  const nextBlockCache = new Map<string, {
   firstId: number;
   lastId: number;
   msgCount: number;
   status?: string;
   hasLaterAssistant: boolean;
   callCount: number;
   firstCall: Call | undefined;
   lastCall: Call | undefined;
   doc: DocumentContext;
   derived: AssistantDerived;
  }>();
  const derived: (AssistantDerived | null)[] = nextBlocks.map(block => {
   if (block.user) return null;
   const status = runStatusMap.get(block.run);
   const calls: Call[] = [];
   let hasSubagentCall = false;
   for (const m of block.messages) {
    const seqCalls = byMsgSeq.get(m.id);
    if (seqCalls) {
     for (let i = 0; i < seqCalls.length; i++) {
      const c = seqCalls[i];
      calls.push(c);
      if (c.tool_name === 'subagent_run' || c.tool_name === 'subagent_send') hasSubagentCall = true;
     }
    }
   }
   if (calls.length > 1) calls.sort((a, b) => (a.message_seq! - b.message_seq!) || a.ordinal - b.ordinal);
   const first = block.messages[0]!;
   const last = block.messages.at(-1)!;
   const hasLaterAssistant = (lastAssistant.get(block.run) ?? last.id) > last.id;
   const doc = getDoc(block.run);
   const cached = prevBlocks.get(block.key);
   if (
    cached &&
    cached.firstId === first.id &&
    cached.lastId === last.id &&
    cached.msgCount === block.messages.length &&
    cached.status === status &&
    cached.hasLaterAssistant === hasLaterAssistant &&
    cached.doc === doc &&
    cached.callCount === calls.length &&
    cached.firstCall === calls[0] &&
    cached.lastCall === calls[calls.length - 1] &&
    cached.derived.final?.content === (status === 'completed' && !last.interrupted && !byMsgSeq.has(last.id) && !hasLaterAssistant ? last.content : undefined) &&
    cached.derived.calls.every((c, i) => c === calls[i]) &&
    (cached.derived.steps.length + (cached.derived.final ? 1 : 0)) === block.messages.length &&
    cached.derived.steps.every((m, i) => m === block.messages[i])
   ) {
    nextBlockCache.set(block.key, cached);
    return cached.derived;
   }
   const final = status === 'completed' && !last.interrupted && !byMsgSeq.has(last.id) && !hasLaterAssistant ? last : undefined;
   const steps = final ? block.messages.filter(m => m !== final) : block.messages;
   const finalText = final ? (prose(final).body || prose(final).title) : '';
   const value: AssistantDerived = { status, document: doc, calls, final, finalText, steps, hasSubagentCall };
   nextBlockCache.set(block.key, {
    firstId: first.id,
    lastId: last.id,
    msgCount: block.messages.length,
    status,
    hasLaterAssistant,
    callCount: calls.length,
    firstCall: calls[0],
    lastCall: calls[calls.length - 1],
    doc,
    derived: value,
   });
   return value;
  });
  derivedCacheRef.current = { sessionKey, docs: nextDocs, blocks: nextBlockCache };
  const orphans = snapshot.runs
   .filter(r => orphanByRun.has(r.id))
   .map(r => {
    const calls = orphanByRun.get(r.id)!;
    const hasSubagentCall = calls.some(c => c.tool_name === 'subagent_run' || c.tool_name === 'subagent_send');
    return { run: r, calls, document: getDoc(r.id), hasSubagentCall };
   });
  return { blocks: nextBlocks, callsByRun: byRun, docsByRun: nextDocs, blockDerived: derived, orphanRuns: orphans, lastAssistantByRun: lastAssistant, terminalByInput };
 }, [snapshot.messages, snapshot.calls, snapshot.runs, snapshot.session.id, snapshot.session.workspace]);

 // Keep the last block in TimelineTail so live streaming only touches the tail, never history blocks.
 const tailIdx = computed.blocks.length - 1;
 const tail = tailIdx >= 0 ? computed.blocks[tailIdx] : undefined;
 const canShowLive = snapshot.busy && !snapshot.question && !snapshot.approval;
 const fallbackRun = canShowLive && snapshot.live && (!tail || tail.user || tail.run !== snapshot.live.run_id)
  ? snapshot.live.run_id
  : null;
 const latestRunningRun = useMemo(() => {
  if (!canShowLive) return null;
  for (let i = snapshot.runs.length - 1; i >= 0; i--) {
   if (activeStatuses.includes(snapshot.runs[i].status)) return snapshot.runs[i].id;
  }
  return null;
 }, [canShowLive, snapshot.runs]);
 // When an intervention just appended a user message at the tail, the active run's plan moves
 // to the live tail panel rather than duplicating in earlier assistant blocks of the same run.
 const liveFallbackRunId = fallbackRun ?? (tail?.user && latestRunningRun === tail.run ? latestRunningRun : null);

 return <div data-timeline className="nova-timeline mb-5">
  <TimelineHistory
   computed={computed}
   tailIdx={tailIdx}
   sessionId={snapshot.session.id}
   workspace={snapshot.session.workspace}
   busy={snapshot.busy}
   runSteps={snapshot.run_steps}
   subagents={snapshot.subagents}
   liveFallbackRunId={liveFallbackRunId}
   onBranch={onBranch}
  />
  <TimelineTail
   computed={computed}
   tailIdx={tailIdx}
   snapshot={snapshot}
   onBranch={onBranch}
  />
 </div>;
});
