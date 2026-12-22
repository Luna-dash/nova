/**
 * Shared pure state helpers for NOVA remote workload session isolation.
 * Zero DOM or @tauri-apps/* dependencies so invariants run directly in Node unit tests.
 */
import type { Message, Run } from '../api';
import type { StagedUploadResult } from '../bridge/novalinkTypes';
import type { DraftAttachment, DraftTarget } from '../composerDrafts';

export type RemoteUploadDraft = StagedUploadResult & DraftAttachment;

export function toRemoteUploadDraft(upload: StagedUploadResult): RemoteUploadDraft {
  return { ...upload, key: upload.upload_id };
}

export function remoteDraftStorageKey(nodeId: string): string {
  return `nova:remote:drafts:v1:${nodeId || 'default'}`;
}

export function answerDraftKey(sessionId: string, questionId: string): string {
  return `${sessionId}:${questionId}`;
}

export type AnswerDraftMap = Record<string, string>;

export type AnswerDraftAction =
  | { type: 'set'; key: string; value: string }
  | { type: 'submitted'; key: string; text: string }
  | { type: 'clear_session'; sessionId: string };

/** Pure reducer keeping question reply drafts scoped to `(sessionId, questionId)` and safe against mid-flight edits. */
export function answerDraftReducer(state: AnswerDraftMap, action: AnswerDraftAction): AnswerDraftMap {
  switch (action.type) {
    case 'set':
      return { ...state, [action.key]: action.value };
    case 'submitted':
      if (state[action.key] !== action.text) return state;
      if (!(action.key in state)) return state;
      {
        const next = { ...state };
        delete next[action.key];
        return next;
      }
    case 'clear_session': {
      const prefix = `${action.sessionId}:`;
      let changed = false;
      const next: AnswerDraftMap = {};
      for (const [k, v] of Object.entries(state)) {
        if (k.startsWith(prefix)) {
          changed = true;
        } else {
          next[k] = v;
        }
      }
      return changed ? next : state;
    }
  }
}

export interface FrozenRemoteSubmission {
  readonly sessionId: string;
  readonly target: DraftTarget;
  readonly rawText: string;
  readonly trimmedText: string;
  readonly uploads: readonly RemoteUploadDraft[];
  readonly uploadKeys: readonly string[];
  readonly idempotencyKey: string;
  readonly revision?: number;
}

/** Freeze the active session's composer payload at send initiation so later edits or session switches cannot mutate it. */
export function freezeRemoteSubmission(params: {
  sessionId: string;
  target: DraftTarget;
  rawText: string;
  uploads: readonly RemoteUploadDraft[];
  idempotencyKey: string;
  revision?: number;
}): FrozenRemoteSubmission | null {
  const trimmedText = params.rawText.trim();
  if (!trimmedText && params.uploads.length === 0) return null;
  const uploads = [...params.uploads];
  return {
    sessionId: params.sessionId,
    target: params.target,
    rawText: params.rawText,
    trimmedText,
    uploads,
    uploadKeys: uploads.map(u => u.key),
    idempotencyKey: params.idempotencyKey,
    revision: params.revision,
  };
}

/** Track in-flight operations by stable DraftTarget identity so __new__ -> sessionId migration preserves locks. */
export function addInFlightTarget(set: ReadonlySet<DraftTarget>, target: DraftTarget): Set<DraftTarget> {
  if (set.has(target)) return new Set(set);
  const next = new Set(set);
  next.add(target);
  return next;
}

export function removeInFlightTarget(set: ReadonlySet<DraftTarget>, target: DraftTarget): Set<DraftTarget> {
  if (!set.has(target)) return new Set(set);
  const next = new Set(set);
  next.delete(target);
  return next;
}

const terminalLabels = new Map([
  ['failed', '执行失败'], ['cancelled', '已取消'], ['interrupted', '已中断'], ['needs_review', '结果待核查'],
]);

// Never echo arbitrary exception text (paths, request bodies, provider details) in chat history.
function failureSummary(reason?: string): string {
  switch (reason?.split(':', 1)[0]) {
    case 'TimeoutError': return '执行超时';
    case 'ConnectionError': return '连接异常';
    case 'PermissionError': return '权限不足';
    case 'ValueError': return '数据或参数异常';
    case 'RuntimeError': return '运行时异常';
    default: return '请在桌面端查看详情';
  }
}

/** Attach the outcome once, even with partial replies, intervening input or merged history pages. */
export function remoteRunOutcomes(messages: Message[], runs: Run[]): Map<number, string> {
  const lastMessage = new Map<string, Message>();
  for (const message of messages) lastMessage.set(message.run, message);
  const outcomes = new Map<number, string>();
  for (const run of runs) {
    const last = lastMessage.get(run.id);
    const label = terminalLabels.get(run.status);
    if (!last || !label) continue;
    outcomes.set(last.id, run.status === 'failed' ? `${label} · ${failureSummary(run.end_reason)}` : label);
  }
  return outcomes;
}
