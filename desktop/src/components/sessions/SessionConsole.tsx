import { useMemo, useState, type ComponentProps, type CSSProperties, type ReactNode } from 'react';
import type { ApprovalMode, DesktopFeatures, ModelSettings, Snapshot } from '../../api';
import { getBridgeClient } from '../../bridge';
import { mergeSubagentsWithLive, useSessionLive, useSessionSubagentLive } from '../../sessionLiveStore';
import { useArtifactSelection } from '../timeline/Artifacts';
import { sessionWorkflow } from './sessionWorkflow';
import { ModelChip } from './ModelChip';
import { ProjectCodeGraph } from '../projects/ProjectCodeGraph';
import { ProjectPanel } from '../projects/ProjectPanel';
import { RecoveryPanel } from './RecoveryPanel';
import { SessionUsage } from './SessionUsage';
import { Subagents } from './Subagents';
import { sessionArtifacts, sessionStatusSummary, type ConsoleTab } from './sessionConsoleModel';
import {
 AgentAvatar,
 AlertTriangle,
 Button,
 CheckCircle2,
 EmptyState,
 FileText,
 FolderOpen,
 IconButton,
 LoaderCircle,
 PanelRightClose,
 Play,
 Settings2,
 ShieldAlert,
 ShieldCheck,
 Sparkles,
 ICON_STROKE_WIDTH,
} from '../ui';

export interface SessionConsoleProps {
 snapshot: Snapshot | null;
 width: number;
 overlay: boolean;
 close: () => void;
 resizer?: ReactNode;
 tab: ConsoleTab;
 onTabChange: (tab: ConsoleTab) => void;
 disconnected: boolean;
 catalog: ModelSettings | null;
 model: string;
 effort: string;
 modelLocked: boolean;
 approvalLocked?: boolean;
 pending?: boolean;
 onChangeModel: (model: string) => void;
 onChangeEffort: (effort: string) => void;
 onSelectApprovalMode: (mode: ApprovalMode) => void;
 onContinue: () => void;
 onResumeQueue: () => void;
 refresh: () => Promise<void>;
 features?: DesktopFeatures;
 subagentProps?: Omit<ComponentProps<typeof Subagents>, 'variant'>;
}

function LiveSubagentsPanel({
 sessionId,
 props,
}: {
 sessionId: string;
 props: Omit<ComponentProps<typeof Subagents>, 'variant'>;
}) {
 const subagentLive = useSessionSubagentLive(sessionId);
 const mergedState = useMemo(
  () => mergeSubagentsWithLive(props.state, subagentLive) ?? props.state,
  [props.state, subagentLive],
 );
 return <Subagents {...props} state={mergedState} variant="tasks" renderChildAvatar={child => <AgentAvatar role="subagent" size={20} status={child.active ? (child.approval || child.questions?.length ? 'waiting' : 'working') : (child.status === 'failed' || child.status === 'needs_review' ? 'error' : child.status === 'cancelled' || child.status === 'interrupted' ? 'idle' : 'done')}/>}/>;
}

function LiveOverviewStatusCard({
 snapshot,
 disconnected,
 status,
 toneClass,
 canContinue,
 canResumeQueue,
 actionLocked,
 onContinue,
 onResumeQueue,
}: {
 snapshot: Snapshot;
 disconnected: boolean;
 status: ReturnType<typeof sessionStatusSummary>;
 toneClass: string;
 canContinue: boolean;
 canResumeQueue: boolean;
 actionLocked: boolean;
 onContinue: () => void;
 onResumeQueue: () => void;
}) {
 const live = useSessionLive(snapshot.session.id, snapshot.live);
 const effectiveStatus = useMemo(() => {
  if (!snapshot.busy || disconnected || snapshot.question || snapshot.approval || status.subagentPending > 0) return status;
  return {
   ...status,
   label: live?.label || '执行中',
   detail: live?.text || (status.subagentActive ? `${status.subagentActive} 个子代理并行运行中` : undefined),
  };
 }, [snapshot.busy, disconnected, snapshot.question, snapshot.approval, status, live]);
 return <section className={`rounded-[10px] p-3 ${toneClass}`}>
  <div className="flex items-center gap-2 font-medium">
   <AgentAvatar role="general" size={22} status={effectiveStatus.spinning ? 'working' : effectiveStatus.tone === 'danger' ? 'error' : effectiveStatus.tone === 'attention' ? 'waiting' : 'done'}/>
   {effectiveStatus.spinning ? <LoaderCircle size={14} strokeWidth={ICON_STROKE_WIDTH} className="shrink-0 animate-spin text-accent motion-reduce:animate-none"/>
    : effectiveStatus.tone === 'danger' || effectiveStatus.tone === 'attention' ? <AlertTriangle size={14} strokeWidth={ICON_STROKE_WIDTH} className="shrink-0 text-attention"/>
    : <CheckCircle2 size={14} strokeWidth={ICON_STROKE_WIDTH} className="shrink-0 text-success"/>}
   <span className="min-w-0 flex-1 truncate">{effectiveStatus.label}</span>
  </div>
  {effectiveStatus.detail && <p className="mt-1.5 break-words text-ink-soft">{effectiveStatus.detail}</p>}
  {canContinue && <div className="mt-2.5 flex items-center gap-2">
   <Button type="button" variant="primary" size="xs" disabled={actionLocked} onClick={onContinue}>
    <Play size={12} strokeWidth={ICON_STROKE_WIDTH}/>继续未完步骤
   </Button>
  </div>}
  {canResumeQueue && <div className="mt-2.5">
   <Button type="button" variant="secondary" size="xs" disabled={actionLocked} onClick={onResumeQueue}>
    <Play size={12} strokeWidth={ICON_STROKE_WIDTH}/><span className="tabular-nums">运行排队任务 ({snapshot.queued_count})</span>
   </Button>
  </div>}
 </section>;
}

export function SessionConsole({
 snapshot, width, overlay, close, resizer, tab, onTabChange,
 disconnected, catalog, model, effort, modelLocked, approvalLocked, pending = false, onChangeModel, onChangeEffort,
 onSelectApprovalMode, onContinue, onResumeQueue, refresh, features, subagentProps,
}: SessionConsoleProps) {
 const actionLocked = pending || disconnected;
 const [compactBusy, setCompactBusy] = useState(false);
 const [compactNote, setCompactNote] = useState('');
 const [reviewNote, setReviewNote] = useState('');
 const [reviewBusy, setReviewBusy] = useState(false);
 const [reviewError, setReviewError] = useState('');
 const unresolvedRunId = snapshot?.recovery?.unresolved_reviews?.at(-1)
  ?? (snapshot?.recovery?.latest_run?.status === 'needs_review' && !snapshot.recovery.latest_run.review_resolved ? snapshot.recovery.latest_run.id : '');

 async function handleCompact() {
  if (!snapshot || snapshot.busy || disconnected) return;
  setCompactBusy(true); setCompactNote('');
  try {
   const res = await getBridgeClient().call('sessions.compact', { session: snapshot.session.id });
   const pub = String(res.result?.publication ?? '');
   setCompactNote(pub === 'nothing_to_compact' ? '当前暂无需要压缩的历史上下文。' : '上下文整理已完成。');
   await refresh();
  } catch (e) {
   setCompactNote(String(e));
  } finally {
   setCompactBusy(false);
  }
 }

 async function handleResolveReview() {
  if (!snapshot || !unresolvedRunId) return;
  const trimmed = reviewNote.trim();
  if (!trimmed) { setReviewError('请填写简短的人工核查结论'); return; }
  setReviewBusy(true); setReviewError('');
  try {
   await getBridgeClient().call('sessions.resolve_review', { session: snapshot.session.id, run: unresolvedRunId, note: trimmed });
   setReviewNote('');
   await refresh();
  } catch (e) {
   setReviewError(String(e));
  } finally {
   setReviewBusy(false);
  }
 }

 const openArtifact = useArtifactSelection();
 const workflow = sessionWorkflow(snapshot, disconnected);
 const status = sessionStatusSummary(snapshot, disconnected);
 const artifacts = sessionArtifacts(snapshot);
 const deliverables = artifacts.filter(a => a.role === 'deliverable');
 const evidences = artifacts.filter(a => a.role === 'evidence');
 const subagents = snapshot?.subagents;
 const approvalMode = snapshot?.approval_mode ?? 'trusted';
 const subagentBadge = status.subagentPending || status.subagentActive;
 const overviewBadge = (status.hasRecovery ? 1 : 0) + (status.canContinueFailed ? 1 : 0) + (status.unknownCalls > 0 ? 1 : 0);

 const tabs: { id: ConsoleTab; label: string; badge?: number; urgent?: boolean }[] = [
  { id: 'overview', label: '概览', badge: overviewBadge || undefined, urgent: overviewBadge > 0 },
  { id: 'subagents', label: '子代理', badge: subagentBadge || (subagents?.children.length || undefined), urgent: status.subagentPending > 0 },
  { id: 'artifacts', label: '产物', badge: artifacts.length || undefined },
  { id: 'config', label: '配置', urgent: approvalMode === 'auto' },
 ];

 const toneClass = {
  accent: 'bg-accent-soft/50 text-ink',
  attention: 'bg-attention-soft/55 text-ink',
  danger: 'bg-danger-soft/65 text-ink',
  neutral: 'bg-ink/[0.03] text-ink',
 }[status.tone];

 const taskSubagentProps = subagentProps ? { ...subagentProps, onOpenConfig: () => onTabChange('config') } : null;

 return <div className="app-rail-shell">
  {resizer}
  <aside id="session-inspector" data-session-rail className="app-rail" style={{ '--kiki-rail-width': `${width}px` } as CSSProperties}
   role={overlay ? 'dialog' : undefined} aria-modal={overlay || undefined} aria-label="会话控制台">
   <header className="flex h-[50px] shrink-0 items-center gap-2 border-b border-hairline/70 px-4">
    <span className="min-w-0 flex-1 truncate text-[13px] font-medium text-ink">会话控制台</span>
    <IconButton variant="ghost" size="md" onClick={close} aria-label="收起右栏" title="收起右栏" icon={<PanelRightClose size={16} strokeWidth={ICON_STROKE_WIDTH}/>}/>
   </header>

   <div className="shrink-0 border-b border-hairline/70 px-3 py-2">
    <div role="tablist" aria-label="会话控制台视图" className="flex items-center gap-1">
     {tabs.map(item => {
      const active = tab === item.id;
      return <button key={item.id} type="button" role="tab" aria-selected={active} data-console-tab={item.id}
       onClick={() => onTabChange(item.id)}
       className={`flex flex-1 items-center justify-center gap-1 whitespace-nowrap rounded-[7px] px-1.5 py-1 text-[12px] transition-[background-color,color] duration-[var(--kiki-motion-quick)] focus-visible:outline-2 focus-visible:outline-selected-ink ${
        active ? 'bg-ink/[0.07] font-semibold text-ink' : 'text-ink-soft hover:bg-ink/[0.04] hover:text-ink'
       }`}>
       <span>{item.label}</span>
       {item.badge !== undefined && <span className={`rounded-full px-1.5 text-[10px] leading-4 tabular-nums ${
        item.urgent ? 'bg-attention-soft font-semibold text-attention' : 'bg-ink/[0.06] text-ink-faint'
       }`}>{item.badge}</span>}
       {item.id === 'config' && item.urgent && <span aria-label="自动审批已开启" className="h-1.5 w-1.5 rounded-full bg-attention"/>}
      </button>;
     })}
    </div>
   </div>

   <div data-agent-panel-scroll className="min-h-0 flex-1 overflow-y-auto px-4 py-3.5">
    {!snapshot ? <EmptyState compact icon={<AgentAvatar role="general" size={24} status="idle"/>} title="暂无活动会话" description="选择一个会话以查看运行状态、子代理、产物与会话配置。"/> : <>
     {tab === 'overview' && <div role="tabpanel" aria-label="概览" className="space-y-4 text-[12px]">
      <LiveOverviewStatusCard
       snapshot={snapshot}
       disconnected={disconnected}
       status={status}
       toneClass={toneClass}
       canContinue={workflow.canContinue}
       canResumeQueue={workflow.canResumeQueue}
       actionLocked={actionLocked}
       onContinue={onContinue}
       onResumeQueue={onResumeQueue}
      />

      <SessionUsage usage={snapshot.usage}/>
      {snapshot.recovery?.note && (() => {
       const note = snapshot.recovery.note;
       const diag = note.live_diagnostic;
       const est = typeof diag?.input_estimate === 'number' ? diag.input_estimate : null;
       const trigger = typeof diag?.trigger === 'number' && diag.trigger > 0 ? diag.trigger : null;
       const ratio = est !== null && trigger !== null ? Math.min(100, Math.round((est / trigger) * 100)) : null;
       const fmtTok = (n: number) => n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n);
       const profileLabel = diag?.profile === 'compact' ? '紧凑' : diag?.profile === 'extended' ? '长上下文' : diag?.profile === 'balanced' ? '均衡' : diag?.profile ?? '';
       return <section aria-label="上下文整理" data-context-status className="border-t border-hairline/70 pt-3 text-[11px] text-ink-faint">
        <div className="flex items-center justify-between gap-2">
         <span>上下文便签 v{note.version} · 新增 {note.newer_messages} 条消息</span>
         <Button type="button" variant="secondary" size="xs" disabled={compactBusy || actionLocked || !!snapshot.busy || !snapshot.runs.length} onClick={() => void handleCompact()}>
          {compactBusy ? '整理中…' : '整理上下文'}
         </Button>
        </div>
        {est !== null && trigger !== null && <div data-context-watermark className="mt-2 space-y-1">
         <div className="flex items-center justify-between gap-2 text-[10.5px]">
          <span className="tabular-nums">水位 {fmtTok(est)} / 触发 {fmtTok(trigger)} ({ratio}%)</span>
          <span>{[profileLabel, diag?.building ? '预热整理中…' : ''].filter(Boolean).join(' · ')}</span>
         </div>
         <div className="h-1.5 w-full overflow-hidden rounded-full bg-ink/[0.08]">
          <div className={`h-full rounded-full transition-[width] duration-200 ${ratio! >= 85 ? 'bg-attention' : 'bg-accent'}`} style={{ width: `${ratio}%` }}/>
         </div>
        </div>}
        {compactNote && <p role="status" className="mt-1.5 text-ink-soft">{compactNote}</p>}
       </section>;
      })()}
      <RecoveryPanel snapshot={snapshot}/>
      {unresolvedRunId && !snapshot.busy && !disconnected && <section aria-label="确认核查并解除审查" className="rounded-[10px] border border-amber-rule/45 bg-well/80 p-3 text-[12px]">
       <p className="font-medium text-ink">核查完成后解除拦截</p>
       <p className="mt-1 text-ink-faint">请先核实上述未确认操作的实际结果，再填写说明解除本会话的待核查状态。</p>
       <input aria-label="人工核查说明" type="text" maxLength={500} value={reviewNote} disabled={reviewBusy}
        onChange={e => { setReviewNote(e.target.value); if (reviewError) setReviewError(''); }}
        placeholder="例如：已确认文件/外部服务状态无重复写入"
        className="mt-2 block w-full rounded-[8px] border border-hairline bg-paper px-2.5 py-1.5 text-[12px] text-ink focus:border-selected-ink focus:outline-none"/>
       {reviewError && <p role="alert" className="mt-1.5 text-danger">{reviewError}</p>}
       <div className="mt-2 flex justify-end">
        <Button type="button" variant="secondary" size="xs" disabled={reviewBusy || !reviewNote.trim()} onClick={() => void handleResolveReview()}>
         {reviewBusy ? '提交中…' : '确认已核查并解除'}
        </Button>
       </div>
      </section>}
      {features?.projects && <ProjectPanel snapshot={snapshot} disconnected={disconnected} refresh={refresh} compact codegraphEnabled={!!features?.codegraph}/>}

      <section aria-label="会话属性" className="border-t border-hairline/70 pt-3.5">
       <dl className="space-y-3">
        <div>
         <dt className="mb-0.5 flex items-center gap-1.5 text-[11px] text-ink-faint"><FolderOpen size={12} strokeWidth={ICON_STROKE_WIDTH}/>工作区</dt>
         <dd className="break-all text-ink-soft">{snapshot.session.workspace}</dd>
        </div>
        <div className="grid grid-cols-2 gap-2 pt-1">
         <div>
          <dt className="mb-0.5 text-[11px] text-ink-faint">主模型</dt>
          <dd className="truncate text-ink-soft" title={model}>{model || snapshot.model_selection?.profile || snapshot.session.model_profile || '—'}</dd>
         </div>
         <div>
          <dt className="mb-0.5 text-[11px] text-ink-faint">审批策略</dt>
          <dd className="flex items-center gap-1 text-ink-soft">
           {approvalMode === 'auto'
            ? <><ShieldAlert size={12} strokeWidth={ICON_STROKE_WIDTH} className="text-attention"/><span className="font-medium text-attention">完全放权</span></>
            : <><ShieldCheck size={12} strokeWidth={ICON_STROKE_WIDTH} className="text-accent"/><span className="font-medium text-ink">护栏放权</span></>}
          </dd>
         </div>
        </div>
        <div>
         <dt className="mb-0.5 text-[11px] text-ink-faint">文件访问范围</dt>
         <dd className="text-ink-soft">
          {snapshot.file_scope === 'full'
           ? '本机全放行（保留 NOVA 受保护路径）'
           : snapshot.file_scope === 'trusted_paths'
            ? `工作区 + ${snapshot.trusted_paths_count ?? 0} 个信任目录`
            : '仅当前工作区'}
         </dd>
        </div>
        <div>
         <dt className="mb-0.5 text-[11px] text-ink-faint">会话 ID</dt>
         <dd className="break-all font-mono text-[11px] text-ink-faint">{snapshot.session.id}</dd>
        </div>
       </dl>
      </section>
     </div>}

     {tab === 'subagents' && <div role="tabpanel" aria-label="子代理">
      {taskSubagentProps ? <LiveSubagentsPanel sessionId={snapshot.session.id} props={taskSubagentProps}/> : <EmptyState compact icon={<AgentAvatar role="subagent" size={24} status="idle"/>} title="当前会话未启用子代理状态"/>}
     </div>}

     {tab === 'artifacts' && <div role="tabpanel" aria-label="产物" className="space-y-4 text-[12px]">
      {!artifacts.length ? <EmptyState compact icon={<FileText size={20} strokeWidth={ICON_STROKE_WIDTH}/>} title="当前会话暂无可预览产物" description="工具生成的交付文件与截图证据会自动汇总到这里，无需翻找对话历史。"/> : <>
       {!!deliverables.length && <section aria-label="交付文件" className="space-y-1.5">
        <h3 className="px-1 text-[11px] font-medium tabular-nums text-ink-faint">交付文件 ({deliverables.length})</h3>
        <div className="grid grid-cols-3 gap-1.5">
         {deliverables.map(ref => <button key={`${ref.call}:${ref.index}`} type="button" data-console-artifact={ref.path}
          title={`${ref.title}\n${ref.path}`} onClick={() => openArtifact(ref)}
          className="flex min-w-0 flex-col items-start gap-1 rounded-[10px] border border-hairline bg-panel px-2.5 py-2 text-left shadow-[var(--shadow-rim-top),var(--shadow-card)] transition-[border-color,background-color,box-shadow] duration-[var(--kiki-motion-quick)] hover:border-hairline-strong hover:bg-hover hover:shadow-[var(--shadow-rim-top),var(--shadow-card-hover)] focus-visible:outline-2 focus-visible:outline-selected-ink">
          <FileText size={14} strokeWidth={ICON_STROKE_WIDTH} className="shrink-0 text-accent"/>
          <span className="w-full truncate text-[11px] font-medium text-ink">{ref.title}</span>
          <span className="w-full truncate text-[10px] text-ink-faint">{ref.path}</span>
         </button>)}
        </div>
       </section>}
       {!!evidences.length && <section aria-label="辅助证据" className="space-y-1.5">
        <h3 className="px-1 text-[11px] font-medium tabular-nums text-ink-faint">辅助证据 ({evidences.length})</h3>
        {evidences.map(ref => <button key={`${ref.call}:${ref.index}`} type="button" data-console-artifact={ref.path}
         onClick={() => openArtifact(ref)}
         className="flex w-full items-start gap-2.5 rounded-[10px] border border-hairline bg-panel px-3 py-2 text-left shadow-[var(--shadow-rim-top),var(--shadow-card)] transition-[border-color,background-color,box-shadow] duration-[var(--kiki-motion-quick)] hover:border-hairline-strong hover:bg-hover hover:shadow-[var(--shadow-rim-top),var(--shadow-card-hover)] focus-visible:outline-2 focus-visible:outline-selected-ink">
         <FileText size={14} strokeWidth={ICON_STROKE_WIDTH} className="mt-0.5 shrink-0 text-ink-soft"/>
         <span className="min-w-0 flex-1">
          <span className="block truncate text-ink-soft">{ref.title}</span>
          <span className="mt-0.5 block truncate text-[11px] text-ink-faint">{ref.path}</span>
         </span>
        </button>)}
       </section>}
      </>}
     </div>}

     {tab === 'config' && <div role="tabpanel" aria-label="配置" className="space-y-4 text-[12px]">
      <section aria-label="主代理模型" className="space-y-2.5 rounded-[12px] border border-hairline bg-panel p-3.5 shadow-[var(--shadow-rim-top),var(--shadow-card)]">
       <div className="flex items-center gap-1.5 font-medium text-ink"><Sparkles size={13} strokeWidth={ICON_STROKE_WIDTH} className="text-ink-soft"/>主代理模型与思考</div>
       <div className="rounded-[8px] border border-hairline bg-well/60 px-2 py-1 shadow-[var(--shadow-well)]">
        <ModelChip catalog={catalog} model={model} effort={effort} disabled={modelLocked}
         onChangeModel={onChangeModel} onChangeEffort={onChangeEffort}/>
       </div>
       <p className="text-[11px] text-ink-faint">底部输入框左下角也可快速切换主模型。</p>
      </section>

      <section aria-label="操作审批策略" className="space-y-2.5 rounded-[12px] border border-hairline bg-panel p-3.5 shadow-[var(--shadow-rim-top),var(--shadow-card)]">
       <div className="flex items-center gap-1.5 font-medium text-ink"><Settings2 size={13} strokeWidth={ICON_STROKE_WIDTH} className="text-ink-soft"/>操作审批策略</div>
       <div role="radiogroup" aria-label="操作审批模式" className="grid grid-cols-2 gap-1 rounded-[10px] border border-hairline/80 bg-well p-1 shadow-[var(--shadow-well)]">
        <button type="button" role="radio" aria-checked={approvalMode === 'trusted'} disabled={disconnected || !!snapshot.busy || !!approvalLocked || pending}
         onClick={() => onSelectApprovalMode('trusted')}
         className={`flex items-center justify-center gap-1 rounded-[7px] px-2 py-1.5 text-[11.5px] transition-[background-color,color,box-shadow] duration-[var(--kiki-motion-quick)] focus-visible:outline-2 focus-visible:outline-selected-ink disabled:opacity-50 ${
          approvalMode === 'trusted' ? 'bg-panel font-medium text-ink shadow-[var(--shadow-rim-top),var(--shadow-card)]' : 'text-ink-soft hover:text-ink'
         }`}>
         <ShieldCheck size={12} strokeWidth={ICON_STROKE_WIDTH} className="text-accent"/>护栏放权
        </button>
        <button type="button" role="radio" aria-checked={approvalMode === 'auto'} disabled={disconnected || !!snapshot.busy || !!approvalLocked || pending}
         onClick={() => onSelectApprovalMode('auto')}
         className={`flex items-center justify-center gap-1 rounded-[7px] px-2 py-1.5 text-[11.5px] transition-[background-color,color,box-shadow] duration-[var(--kiki-motion-quick)] focus-visible:outline-2 focus-visible:outline-selected-ink disabled:opacity-50 ${
          approvalMode === 'auto' ? 'bg-attention-soft font-medium text-attention shadow-[var(--shadow-rim-top),var(--shadow-card)]' : 'text-ink-soft hover:text-ink'
         }`}>
         <ShieldAlert size={12} strokeWidth={ICON_STROKE_WIDTH}/>完全放权
        </button>
       </div>
       <p className={`text-[11px] leading-relaxed ${approvalMode === 'auto' ? 'text-attention' : 'text-ink-faint'}`}>
        {approvalMode === 'auto'
         ? '完全放权：跳过所有常规与红线审批直接执行（仍保留凭据脱敏与 NOVA 自身保护）；顶栏持续提示，可随时切换。'
         : '推荐日常使用：常规文件读写、脚本与记忆直接执行；仅递归删除、强推/重置 Git、删库、系统破坏或凭据外传会弹窗确认。'}
       </p>
      </section>

      {subagentProps && <section aria-label="子代理委派设置" className="space-y-2.5 rounded-[12px] border border-hairline bg-panel p-3.5 shadow-[var(--shadow-rim-top),var(--shadow-card)]">
       <div className="flex items-center gap-2 font-medium text-ink"><AgentAvatar role="subagent" size={18} status="idle"/><span>子代理委派设置</span></div>
       <Subagents {...subagentProps} variant="config"/>
      </section>}

      {features?.codegraph && snapshot.session.workspace_kind !== 'scratch' && (
       <ProjectCodeGraph key={snapshot.session.id} session={snapshot.session.id} disconnected={disconnected} variant="section"/>
      )}
     </div>}
    </>}
   </div>
  </aside>
 </div>;
}
