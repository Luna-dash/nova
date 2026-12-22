import type { Snapshot } from '../../api';
import { useArtifactSelection } from '../timeline/Artifacts';
import { sessionWorkflow } from './sessionWorkflow';
import { ArrowRight, Button, FileText, ICON_STROKE_WIDTH } from '../ui';

/** A handoff, not another diagnostics panel. Execution evidence stays in the timeline. */
export function SessionHandoff({ snapshot, disconnected, pending, onContinue, onResumeQueue, onReview, onArtifacts, onFollowUp }: {
 snapshot: Snapshot; disconnected: boolean; pending: boolean;
 onContinue: () => void; onResumeQueue: () => void; onReview: () => void;
 onArtifacts: () => void; onFollowUp: () => void;
}) {
 const flow = sessionWorkflow(snapshot, disconnected);
 const openArtifact = useArtifactSelection();
 if (!flow.visible) return null;
 return <section data-session-handoff aria-label="结果与下一步" className="mt-5 border-t border-hairline pt-4 pb-2">
  <h2 className="text-[13px] font-medium text-ink">{flow.heading}</h2>
  {flow.description && <p className="mt-1 text-[12px] leading-5 text-ink-soft">{flow.description}</p>}
  {flow.artifacts.length > 0 && <div className="mt-2 flex flex-wrap gap-2" aria-label="本轮交付物">
   {flow.artifacts.slice(0, 3).map(ref => <Button key={`${ref.call}:${ref.index}`} type="button" variant="secondary" size="xs" onClick={() => openArtifact(ref)} className="max-w-full text-ink-soft" title={ref.path}><FileText size={13} strokeWidth={ICON_STROKE_WIDTH} className="shrink-0"/><span className="truncate">{ref.title}</span></Button>)}
   {flow.artifacts.length > 3 && <Button type="button" variant="ghost" size="xs" onClick={onArtifacts}>全部 {flow.artifacts.length} 项</Button>}
  </div>}
  <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
   {flow.review ? <Button type="button" variant="secondary" size="xs" className="text-attention" onClick={onReview}><span>核对操作结果</span><ArrowRight size={12} strokeWidth={ICON_STROKE_WIDTH}/></Button> : <>
    {flow.canResumeQueue && <Button type="button" variant="primary" size="xs" disabled={pending} onClick={onResumeQueue}>运行排队任务 ({snapshot.queued_count})</Button>}
    {flow.canContinue && <Button type="button" variant="primary" size="xs" disabled={pending} onClick={onContinue}>继续未完任务</Button>}
    <Button type="button" variant="ghost" size="xs" onClick={onFollowUp}><span>补充或调整要求</span><ArrowRight size={12} strokeWidth={ICON_STROKE_WIDTH}/></Button>
   </>}
  </div>
 </section>;
}
