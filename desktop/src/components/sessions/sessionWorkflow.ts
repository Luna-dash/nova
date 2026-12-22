import type { Snapshot } from '../../api';
import { sessionArtifacts, sessionStatusSummary } from './sessionConsoleModel';

/** One policy for the conversation and inspector; never infer success from tool exits. */
export function sessionWorkflow(snapshot: Snapshot | null, disconnected = false) {
 const summary = sessionStatusSummary(snapshot, disconnected);
 const latest = snapshot?.runs.at(-1);
 const status = latest?.status ?? snapshot?.session.status;
 const latestResolved = snapshot?.recovery?.latest_run?.review_resolved === true;
 const review = summary.unknownCalls > 0
  || (snapshot?.recovery?.unresolved_reviews?.length ?? 0) > 0
  || (!latestResolved && (status === 'needs_review' || snapshot?.recovery?.latest_run?.status === 'needs_review'));
 const idle = !!snapshot && !disconnected && !snapshot.busy && !snapshot.question && !snapshot.approval && !summary.subagentPending;
 const canResumeQueue = idle && !review && !!snapshot.queued_count;
 const canContinue = idle && !review && !snapshot.queued_count && !!latest && ['failed', 'cancelled', 'interrupted'].includes(latest.status);
 // The handoff only highlights the latest run. Older deliverables remain in the inspector.
 const artifacts = snapshot && latest ? sessionArtifacts({ ...snapshot, calls: snapshot.calls.filter(c => c.run_id === latest.id) }).filter(a => a.role === 'deliverable') : [];
 const failed = status === 'failed' || !!snapshot?.error;
 // Normal completion is quiet in the conversation; status and deliverables stay in the inspector.
 const heading = review ? '先核对已有操作，再继续' : failed ? '执行未完成' : status === 'cancelled' ? '任务已停止' : status === 'interrupted' ? '任务已中断' : canResumeQueue ? '还有任务等待执行' : summary.label;
 const description = review ? '部分操作尚未确认结果。先查看详情并核对，避免重复执行。' : failed ? summary.detail : canContinue ? '已有回复和文件仍保留。可继续未完步骤，或在下方补充调整要求。' : canResumeQueue ? '队列已暂停，不会自动重跑。由你决定何时继续。' : '';
 return { summary, review, canResumeQueue, canContinue, artifacts, heading, description, visible: idle && (failed || review || canContinue || canResumeQueue) };
}
