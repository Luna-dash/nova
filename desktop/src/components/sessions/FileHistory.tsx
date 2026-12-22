import { useLayoutEffect, useRef, useState, type CSSProperties } from 'react';
import type { CheckpointList, RestorePlan } from '../../api';
import { getBridgeClient } from '../../bridge';
import { Button, Checkbox, Notice, PopoverPanel } from '../ui';

export function FileHistory({ session, busy, refresh }: { session: string; busy: boolean; refresh: () => void }) {
 const [open, setOpen] = useState(false);
 const [placement, setPlacement] = useState<CSSProperties>();
 const triggerRef = useRef<HTMLButtonElement>(null);
 const [data, setData] = useState<CheckpointList | null>(null);
 const [plan, setPlan] = useState<RestorePlan | null>(null);
 const [error, setError] = useState('');
 const [pending, setPending] = useState(false);
 const [conflicts, setConflicts] = useState(false);
 const load = async () => setData(await getBridgeClient().call('sessions.file_checkpoints', { session }) as unknown as CheckpointList);
 const act = async (work: () => Promise<void>) => {
  setPending(true); setError('');
  try { await work(); } catch (e) { setError(String(e)); }
  finally { setPending(false); }
 };
 useLayoutEffect(() => {
  if (!open) return;
  const position = () => {
   const rect = triggerRef.current?.getBoundingClientRect();
   if (!rect) return;
   const width = Math.min(560, Math.round(window.innerWidth * 0.85), window.innerWidth - 16);
   const maxHeight = Math.max(160, window.innerHeight - rect.bottom - 18);
   setPlacement({
    position: 'fixed',
    top: rect.bottom + 6,
    right: Math.min(window.innerWidth - width - 8, Math.max(8, window.innerWidth - rect.right)),
    width,
    maxHeight,
    zIndex: 50,
   });
  };
  position();
  window.addEventListener('resize', position);
  window.addEventListener('scroll', position, true);
  return () => {
   window.removeEventListener('resize', position);
   window.removeEventListener('scroll', position, true);
  };
 }, [open]);
 return <div className="relative shrink-0 text-[12px]">
  <Button ref={triggerRef} type="button" variant="ghost" size="sm" aria-expanded={open} aria-haspopup="dialog"
   className={open ? 'bg-hover text-ink' : ''}
   onClick={() => setOpen(prev => { const next = !prev; if (next) void act(load); return next; })}>
   文件历史
  </Button>
  <PopoverPanel open={open} onClose={() => setOpen(false)} anchorRef={triggerRef} portal initialFocus role="dialog" aria-label="文件历史"
   style={placement} className="space-y-3 overflow-y-auto p-4 text-[12px] text-ink">
   <p className="text-ink-soft">只恢复文件，不删除对话；分支另行创建，不自动恢复文件。无法撤销外部服务副作用。</p>
   {data && <>
    <p className="text-ink-faint">{data.scope}</p>
    <div className="flex flex-wrap items-center justify-between gap-2">
     <Checkbox checked={data.enabled} disabled={pending || busy} label="启用此工作区的请求级快照（不补录过去）"
      onChange={enabled => { void act(async () => { setData(await getBridgeClient().call('sessions.file_checkpoints_configure', { session, enabled }) as unknown as CheckpointList); setPlan(null); }); }}/>
     <Button type="button" variant="secondary" size="xs" disabled={pending} onClick={() => void act(load)}>刷新</Button>
    </div>
    <div className="max-h-48 space-y-2 overflow-auto rounded-[8px] border border-hairline/80 bg-well/60 p-2 shadow-[var(--shadow-well)]">
     {data.checkpoints.slice().reverse().map(c => <div key={c.id} className="flex items-center justify-between gap-2">
      <span className="tabular-nums text-ink-soft">{c.created_at} · {c.phase}{!c.complete && ' · 不完整'}</span>
      <Button type="button" variant="secondary" size="xs" disabled={pending || busy || !c.complete} onClick={() => void act(async () => { setConflicts(false); setPlan(await getBridgeClient().call('sessions.file_restore_preview', { session, checkpoint: c.id }) as unknown as RestorePlan); })}>预览恢复</Button>
     </div>)}
     {!data.checkpoints.length && <p className="py-1 text-center text-ink-faint">暂无快照记录</p>}
    </div>
   </>}
   {plan && <section className="space-y-2 border-t border-hairline pt-3">
    <p className="font-medium tabular-nums">将变更 {plan.changes.length} 个文件（恢复前自动保存撤销点）</p>
    {plan.skipped_large && plan.skipped_large.length > 0 && <div data-skipped-large className="rounded-[8px] border border-hairline bg-well/60 p-2 text-ink-soft">
     <p className="font-medium tabular-nums">已跳过 {plan.skipped_large.length} 个超限文件（&gt;8MB，保持不变，不覆盖也不删除）</p>
     <p className="mt-1 break-all font-mono text-[11px] text-ink-faint">{plan.skipped_large.join('、')}</p>
    </div>}
    {plan.changes.map(c => <details key={c.path} className="rounded-[8px] border border-hairline bg-well/50 p-2"><summary className="cursor-pointer text-ink-soft">{c.action} · {c.path}{c.conflict && ' · 存在冲突/手动修改'}</summary><pre className="mt-1.5 overflow-auto whitespace-pre-wrap font-mono text-[11px]">{c.diff || '二进制文件或仅权限变化'}</pre></details>)}
    {plan.changes.some(c => c.conflict) && <Checkbox checked={conflicts} onChange={setConflicts} label="我确认覆盖冲突或手动修改"/>}
    <button type="button" className="btn btn-danger h-7 px-2.5 text-[12px]" disabled={pending || busy || !plan.changes.length || (plan.changes.some(c => c.conflict) && !conflicts)} onClick={() => { if (!window.confirm('仅恢复上述文件，对话保留。是否继续？')) return; void act(async () => { const result = await getBridgeClient().call('sessions.file_restore', { session, plan: plan.id, confirmed: true, confirm_conflicts: conflicts }); setPlan(null); await load(); refresh(); if (result.status !== 'completed') setError(`部分恢复：${result.error}。可使用 pre_restore 检查点撤销。`); }); }}>确认恢复文件</button>
   </section>}
   {error && <Notice tone="danger">{error}</Notice>}
  </PopoverPanel>
 </div>;
}
