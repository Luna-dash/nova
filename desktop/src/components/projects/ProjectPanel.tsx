import { useState } from 'react';
import type { Snapshot } from '../../api';
import { getBridgeClient } from '../../bridge';
import { ProjectCodeGraph } from './ProjectCodeGraph';
import { ProjectDeliveryStatus } from './ProjectDeliveryStatus';

const decisionNames: Record<string, string> = { accept: '接受', rework: '定向返工', blocked: '阻塞' };
export function ProjectPanel({ snapshot, disconnected, refresh, compact, codegraphEnabled }: { snapshot: Snapshot; disconnected: boolean; refresh: () => Promise<unknown>; compact?: boolean; codegraphEnabled?: boolean }) {
 const [expanded, setExpanded] = useState(!!compact && !!snapshot.project);
 const [goal, setGoal] = useState('');
 const [criteria, setCriteria] = useState('');
 const [projects, setProjects] = useState<{id: string; goal: string}[]>([]);
 const [pending, setPending] = useState(false);
 const [error, setError] = useState('');
 const state = snapshot.project;
 const locked = disconnected || pending || snapshot.busy || !!snapshot.queued_count;
 const criteriaItems = criteria.split('\n').map(c => c.trim()).filter(Boolean);
 const continuationReason = disconnected ? '连接已断开，恢复连接后才能继续。'
  : pending ? '项目操作正在提交，请稍候。'
  : snapshot.busy ? '当前会话仍在运行，请等待本轮结束。'
  : snapshot.queued_count ? '当前会话仍有排队任务，请等待处理完成。'
  : state?.project.control !== 'active' ? '项目已暂停或取消，不能继续。'
  : !state?.unfinished.length ? '项目已无未完成任务。'
  : state.active_attempts.some(a => a.state === 'active' && a.execution_settled !== true) ? '有任务仍在执行，或执行结果尚未确认。'
  : snapshot.recovery?.unknown_calls.count ? '有操作结果尚未确认，请先检查恢复面板，避免重复执行。'
  : '';
 async function action(fn: () => Promise<unknown>) {
  setPending(true); setError('');
  try { await fn(); await refresh(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  finally { setPending(false); }
 }
 return <section aria-label="项目进度" className={compact ? 'border-t border-hairline/70 pt-3.5 text-[12px]' : 'my-4 rounded-[12px] border border-hairline bg-panel p-4 text-[13px] shadow-[var(--shadow-rim-top),var(--shadow-card)]'}>
  <div className="flex items-center justify-between gap-3"><strong>{state ? state.project.goal : '项目协作'}</strong>
   <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)} className="-my-1.5 -mr-2 shrink-0 rounded-[6px] px-2 py-1.5 text-ink-soft hover:bg-hover hover:text-ink">{expanded ? '收起' : '查看项目'}</button></div>
  {state && <p className="mt-2 tabular-nums text-ink-soft">已完成 {state.completed.length} · 待审查 {state.awaiting_review.length} · 未完成 {state.unfinished.length} · {state.project.control === 'active' ? '进行中' : state.project.control === 'paused' ? '已暂停' : '已取消'}</p>}
  {expanded && <div className="mt-3 space-y-3">
   {state && <>
    <p className="break-all text-ink-soft">工作目录：{state.project.workspace}</p>
    {codegraphEnabled && expanded && snapshot.session.workspace_kind !== 'scratch' && <ProjectCodeGraph key={`${snapshot.session.id}:${state.project.id}`} session={snapshot.session.id} disconnected={disconnected} />}
    <ProjectDeliveryStatus delivery={state.delivery} />
    <ul className="list-disc pl-5">{state.project.criteria.map(c => <li key={c}>{c}</li>)}</ul>
    {!!state.project.constraints && <p>约束：{state.project.constraints}</p>}
    {state.ready.map(i => <p key={i.id}>待办：{i.goal}{i.next_step ? ` · ${i.next_step}` : ''}</p>)}
    {state.active_attempts.map(a => <p key={a.id}>{a.state === 'active' ? (a.execution_settled === true ? '执行已停止，待主流程处理' : '执行中') : '待显式审查'}：{a.owner}</p>)}
    {state.blocked.map(i => <p key={i.id}>阻塞：{i.reason}{i.next_step ? ` · 下一步：${i.next_step}` : ''}</p>)}
    {state.reviews.slice(-5).map(i => <p key={i.item}>评审：{decisionNames[i.decision] || i.decision} · {i.reason}</p>)}
    <button type="button" disabled={!!continuationReason}
     onClick={() => void action(() => getBridgeClient().call('projects.continue_task', { session: snapshot.session.id }, { idempotencyKey: crypto.randomUUID() }))}
     className="btn btn-secondary h-8 px-3 text-[12px]">继续同一项目</button>
    {continuationReason ? <p role="status" className="text-ink-soft">暂不能继续：{continuationReason}</p>
     : <p className="text-ink-soft">显式继续会读取当前成果并沿用本会话权限；待验收成果不会自动标记完成。</p>}
   </>}
   <details><summary className="cursor-pointer text-ink-soft hover:text-ink">创建或关联项目</summary>
    <div className="mt-3 space-y-2">
     <label className="block text-ink-soft">项目目标<input aria-label="项目目标" value={goal} onChange={e => setGoal(e.target.value)} className="mt-1 block w-full rounded-[8px] border border-hairline bg-well px-2.5 py-1.5 text-ink shadow-[var(--shadow-well)] focus:border-selected-ink focus:outline-none"/></label>
     <label className="block text-ink-soft">验收条件（每行一项）<textarea aria-label="项目验收条件" value={criteria} onChange={e => setCriteria(e.target.value)} className="mt-1 block w-full rounded-[8px] border border-hairline bg-well px-2.5 py-1.5 text-ink shadow-[var(--shadow-well)] focus:border-selected-ink focus:outline-none"/></label>
     <div className="flex flex-wrap gap-2">
      <button type="button" className="btn btn-primary h-7 px-2.5 text-[12px]" disabled={locked || !goal.trim() || !criteriaItems.length} onClick={() => void action(() => getBridgeClient().call('projects.create', { session: snapshot.session.id, goal: goal.trim(), criteria: criteriaItems }))}>创建并关联</button>
      <button type="button" className="btn btn-secondary h-7 px-2.5 text-[12px]" disabled={locked} onClick={() => void action(async () => { const res = await getBridgeClient().call('projects.list', { session: snapshot.session.id }); setProjects(res.projects as unknown as {id: string; goal: string}[]); })}>查找此目录的项目</button>
     </div>
     {projects.map(p => <button type="button" key={p.id} disabled={locked} className="btn btn-ghost block h-7 px-2 text-left text-[12px]" onClick={() => void action(() => getBridgeClient().call('projects.bind', { session: snapshot.session.id, project: p.id }))}>关联：{p.goal}</button>)}
    </div>
   </details>
  </div>}
  {error && <p role="alert" className="mt-2 text-danger">{error}</p>}
 </section>;
}
