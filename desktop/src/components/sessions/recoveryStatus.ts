import type { Snapshot } from '../../api';

/** Only surface unresolved execution risks; maintenance is an internal concern. */
export function recoveryView(snapshot: Snapshot) {
 const r = snapshot.recovery;
 if (!r) return null;
 if (r.unknown_calls.count > 0) return {
  heading: '有操作结果需要核查',
  description: `有 ${r.unknown_calls.count} 次操作的结果尚未确认。请先检查实际结果，不要直接重试，以免重复执行。`,
  operations: [...new Set(r.unknown_calls.items.map(call => call.tool_name))].join('、'),
 };
 if (r.latest_run?.status === 'interrupted') return {
  heading: '任务已中断',
  description: '请先检查已有回复和产物，再决定是否继续。任务不会自动续跑。',
  operations: '',
 };
 if (r.latest_run?.status === 'needs_review' && !r.latest_run.review_resolved) return {
  heading: '任务需要核查',
  description: '上次执行未能确认正常结束。请先检查已有结果，不要直接重复操作。',
  operations: '',
 };
 return null;
}
