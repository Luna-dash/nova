import type { Snapshot } from '../../api';
import { artifactReferences, type ArtifactRef } from '../timeline/artifactReferences';
import { failureText } from '../timeline/evidenceStatus';
import { recoveryView } from './recoveryStatus';

export type ConsoleTab = 'overview' | 'subagents' | 'artifacts' | 'config';

export interface SessionStatusSummary {
 label: string;
 detail?: string;
 tone: 'accent' | 'attention' | 'danger' | 'neutral';
 spinning?: boolean;
 canContinueFailed?: boolean;
 subagentActive: number;
 subagentPending: number;
 unknownCalls: number;
 hasRecovery: boolean;
}

export function sessionArtifacts(snapshot: Snapshot | null): ArtifactRef[] {
 if (!snapshot) return [];
 return artifactReferences(snapshot.session.id, snapshot.calls);
}

export function sessionStatusSummary(snapshot: Snapshot | null, disconnected: boolean): SessionStatusSummary {
 const children = snapshot?.subagents?.children ?? [];
 const subagentActive = children.filter(c => c.active).length;
 const subagentPending = children.reduce(
  (sum, c) => sum + (c.active ? (c.questions?.length ?? 0) + (c.approval ? 1 : 0) : 0),
  0,
 );
 const unknownCalls = snapshot
  ? Math.max(
   snapshot.recovery?.unknown_calls.count ?? 0,
   snapshot.calls.filter(c => c.effect === 'unknown' || c.state === 'unknown').length,
  )
  : 0;
 const recovery = snapshot ? recoveryView(snapshot) : null;
 const hasRecovery = !!recovery;

 if (disconnected) {
  return {
   label: '本地引擎未连接',
   detail: '正在等待桌面桥恢复连接',
   tone: 'danger',
   subagentActive,
   subagentPending,
   unknownCalls,
   hasRecovery,
  };
 }
 if (!snapshot) {
  return { label: '就绪', tone: 'neutral', subagentActive: 0, subagentPending: 0, unknownCalls: 0, hasRecovery: false };
 }
 if (snapshot.question) {
  return {
   label: '等待你的回答',
   detail: snapshot.question.text?.slice(0, 60) || '模型提出了需要确认的问题',
   tone: 'attention',
   subagentActive,
   subagentPending,
   unknownCalls,
   hasRecovery,
  };
 }
 if (snapshot.approval) {
  return {
   label: '等待操作授权',
   detail: snapshot.approval.snapshot?.tool || '请确认待批准操作',
   tone: 'attention',
   subagentActive,
   subagentPending,
   unknownCalls,
   hasRecovery,
  };
 }
 if (subagentPending > 0) {
  return {
   label: `子代理待处理 ${subagentPending}`,
   detail: '子代理正在等待你的回答或授权',
   tone: 'attention',
   subagentActive,
   subagentPending,
   unknownCalls,
   hasRecovery,
  };
 }
 if (snapshot.busy) {
  return {
   label: snapshot.live?.label || '执行中',
   detail: snapshot.live?.text || (subagentActive ? `${subagentActive} 个子代理并行运行中` : undefined),
   tone: 'accent',
   spinning: true,
   subagentActive,
   subagentPending,
   unknownCalls,
   hasRecovery,
  };
 }
 const lastRun = snapshot.runs.at(-1);
 const status = snapshot.session.status;
 if (status === 'failed' || lastRun?.status === 'failed' || snapshot.error) {
  return {
   label: '上次执行失败',
   detail: failureText(snapshot.error || lastRun?.end_reason),
   tone: 'danger',
   canContinueFailed: !snapshot.queued_count && lastRun?.status === 'failed',
   subagentActive,
   subagentPending,
   unknownCalls,
   hasRecovery,
  };
 }
 if (hasRecovery && recovery) {
  return {
   label: recovery.heading,
   detail: recovery.description,
   tone: 'attention',
   subagentActive,
   subagentPending,
   unknownCalls,
   hasRecovery,
  };
 }
 if (unknownCalls > 0) {
  return {
   label: `${unknownCalls} 项操作待核对`,
   detail: '部分外部操作尚未确认最终结果',
   tone: 'attention',
   subagentActive,
   subagentPending,
   unknownCalls,
   hasRecovery,
  };
 }
 if (status === 'interrupted') {
  return { label: '已中断', tone: 'attention', subagentActive, subagentPending, unknownCalls, hasRecovery };
 }
 if (status === 'needs_review' && !snapshot.recovery?.latest_run?.review_resolved) {
  return { label: '需要检查', tone: 'attention', subagentActive, subagentPending, unknownCalls, hasRecovery };
 }
 if (snapshot.queued_count) {
  return {
   label: `${snapshot.queued_count} 条排队待发`,
   tone: 'neutral',
   subagentActive,
   subagentPending,
   unknownCalls,
   hasRecovery,
  };
 }
 return {
  label: status === 'completed' ? '已完成' : '空闲',
  tone: 'neutral',
  subagentActive,
  subagentPending,
  unknownCalls,
  hasRecovery,
 };
}
