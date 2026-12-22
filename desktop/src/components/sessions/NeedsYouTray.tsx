/** Kiki-style decision tray, upgraded to NOVA's unified session decision queue. */
import { useRef, useState } from 'react';
import type { Snapshot } from '../../api';
import { getBridgeClient } from '../../bridge';
import { ApprovalDetails } from './ApprovalDetails';
import { StaticDocument } from '../timeline/StaticDocument';
import {
 AgentAvatar,
 AlertTriangle,
 ArrowRight,
 Badge,
 Button,
 Notice,
 Textarea,
 ICON_STROKE_WIDTH,
} from '../ui';

export function NeedsYouTray({ session, question, approval, subagentPending = 0, unknownCalls = 0, onOpenSubagents, onOpenOverview, onResolved }: {
 session: string; question: Snapshot['question']; approval: Snapshot['approval'];
 subagentPending?: number; unknownCalls?: number;
 onOpenSubagents?: () => void; onOpenOverview?: () => void; onResolved?: () => void;
}) {
 const [answer, setAnswer] = useState('');
 const [pending, setPending] = useState(false);
 const [done, setDone] = useState(false);
 const [error, setError] = useState('');
 const lock = useRef(false);
 async function submit(action: () => Promise<{ accepted: boolean }>) {
  if (lock.current) return;
  lock.current = true; setPending(true); setError('');
  try { const result = await action(); if (!result.accepted) throw new Error('请求已失效，请等待刷新'); setDone(true); onResolved?.(); }
  catch (e) { setError(String(e)); lock.current = false; }
  finally { setPending(false); }
 }
 const disabled = pending || done;
 const totalPending = (question ? 1 : 0) + (approval ? 1 : 0) + subagentPending + (unknownCalls > 0 ? 1 : 0);
 if (!totalPending) return null;
 if (!question && !approval) {
  return <section data-needs-you role="region" aria-label="待处理事项" className="mb-3 flex flex-wrap items-center gap-2 rounded-[12px] border border-attention/30 bg-attention-soft/55 px-4 py-2.5 text-[12px] text-ink shadow-[var(--shadow-rim-top),var(--shadow-card)]">
   {subagentPending > 0 && <div className="flex flex-1 items-center gap-2">
    <AgentAvatar role="subagent" size={22} status="waiting" className="shrink-0"/>
    <span className="font-medium tabular-nums">子代理有 {subagentPending} 项提问或审批等你处理</span>
    {onOpenSubagents && <Button variant="secondary" size="xs" onClick={onOpenSubagents} className="ml-auto shrink-0">前往子代理处理</Button>}
   </div>}
   {unknownCalls > 0 && <div className="flex flex-1 items-center gap-2">
    <AlertTriangle size={15} strokeWidth={ICON_STROKE_WIDTH} className="shrink-0 text-attention"/>
    <span className="tabular-nums">有 {unknownCalls} 项外部操作结果尚未确认</span>
    {onOpenOverview && <Button variant="secondary" size="xs" onClick={onOpenOverview} className="ml-auto shrink-0">前往概览核对</Button>}
   </div>}
  </section>;
 }
 return <section data-needs-you role="region" aria-label={question ? '等待回答' : '操作审批'} className="mb-3 overflow-hidden rounded-[12px] border border-hairline bg-panel text-[13px] text-ink shadow-[var(--shadow-rim-top),var(--shadow-card)]">
  <div className="flex items-center gap-2 border-b border-hairline px-4 py-2.5 text-[12px] font-medium text-ink-soft">
   <AgentAvatar role="general" size={22} status="waiting" className="shrink-0"/>
   <span>{question ? '需要你的回答 · 主代理' : '需要你的授权 · 主代理'}</span>
   {totalPending > 1 && <Badge tone="accent" size="sm" className="tabular-nums">共 {totalPending} 项待处理</Badge>}
   <span role="status" className="ml-auto text-[11px] text-ink-faint">{done ? '已提交，等待继续' : pending ? '提交中…' : '等待处理'}</span>
  </div>
  <div className="max-h-[40vh] overflow-y-auto p-4">
   {question ? <>
    <StaticDocument mode="static">{question.text}</StaticDocument>
    {!!question.options.length && <div className="mt-3 flex flex-wrap gap-2">{question.options.map(o => <Button type="button" variant="secondary" size="sm" key={o.id} disabled={disabled} onClick={() => void submit(() => getBridgeClient().call('sessions.answer', { session, id: question.id, option_id: o.id }))}>{o.label}</Button>)}</div>}
    <form className="mt-3 flex flex-col gap-2" onSubmit={e => { e.preventDefault(); if (answer.trim()) void submit(() => getBridgeClient().call('sessions.answer', { session, id: question.id, text: answer })); }}>
     <Textarea aria-label="回答" aria-describedby="answer-help" rows={3} disabled={disabled} placeholder="输入回答，可换行补充细节…" className="min-h-20 max-h-48 min-w-0 w-full resize-y px-3 py-2 text-[13px]" value={answer} onChange={e => setAnswer(e.target.value)} onKeyDown={e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && !e.nativeEvent.isComposing) { e.preventDefault(); e.currentTarget.form?.requestSubmit(); } }}/>
     <div className="flex flex-wrap items-center justify-between gap-2"><span id="answer-help" className="text-[11px] text-ink-faint">Enter 换行 · Ctrl/⌘+Enter 提交</span><Button type="submit" variant="primary" size="sm" disabled={disabled || !answer.trim()}>{done ? '已提交' : pending ? '提交中…' : '提交回答'}</Button></div>
    </form>
   </> : approval && <>
    <ApprovalDetails approval={approval}/>
    <div className="mt-3 flex flex-wrap gap-2">
     <Button type="button" variant="secondary" size="sm" disabled={disabled} onClick={() => void submit(() => getBridgeClient().call('sessions.approve', { session, id: approval.id, decision: 'deny' }))}>拒绝</Button>
     <Button type="button" variant="primary" size="sm" disabled={disabled} onClick={() => void submit(() => getBridgeClient().call('sessions.approve', { session, id: approval.id, decision: 'once' }))}>仅允许本次</Button>
     {approval.session_grant_key && <Button type="button" variant="secondary" size="sm" disabled={disabled} onClick={() => void submit(() => getBridgeClient().call('sessions.approve', { session, id: approval.id, decision: 'session' }))}>{approval.session_grant_label || '本会话同类放行'}</Button>}
    </div>
   </>}
   {error && <Notice tone="danger" className="mt-3">{error}</Notice>}
   {(subagentPending > 0 || unknownCalls > 0) && <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-hairline pt-2.5 text-[11px] text-ink-soft">
    {subagentPending > 0 && <Button type="button" variant="ghost" size="xs" onClick={onOpenSubagents}><span>另有 {subagentPending} 项子代理待办</span><ArrowRight size={12} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true"/></Button>}
    {unknownCalls > 0 && <Button type="button" variant="ghost" size="xs" onClick={onOpenOverview}><span>{unknownCalls} 项外部操作待核对</span><ArrowRight size={12} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true"/></Button>}
   </div>}
  </div>
 </section>;
}
