import type { Snapshot, Projection, HistoryPage, SyncPage, RunStepItem } from './api';

function merge<T>(current: T[], incoming: T[], key: (item: T) => string | number, older = false): T[] {
 if (!incoming.length) return current;
 const rows = new Map(current.map(item => [key(item), item]));
 for (const item of incoming) if (!older || !rows.has(key(item))) rows.set(key(item), item);
 return [...rows.values()];
}
function mergeSorted<T>(
 current: T[],
 incoming: T[],
 key: (item: T) => string | number,
 compare: (a: T, b: T) => number,
 older = false,
): T[] {
 if (!incoming.length) return current;
 if (!older && current.length > 0) {
  let tail = current[current.length - 1];
  let strictlyAppend = true;
  for (let i = 0; i < incoming.length; i++) {
   if (compare(tail, incoming[i]) >= 0) {
    strictlyAppend = false;
    break;
   }
   tail = incoming[i];
  }
  if (strictlyAppend) return [...current, ...incoming];
 }
 return merge(current, incoming, key, older).sort(compare);
}
const cmpMessage = (a: Snapshot['messages'][number], b: Snapshot['messages'][number]) => a.id - b.id;
const cmpCall = (a: Snapshot['calls'][number], b: Snapshot['calls'][number]) =>
 (a.message_seq ?? 0) - (b.message_seq ?? 0) || a.ordinal - b.ordinal;

function mergeRunSteps(
 current: Record<string, RunStepItem[]> | undefined,
 incoming: Record<string, RunStepItem[]> | undefined,
 older = false,
): Record<string, RunStepItem[]> | undefined {
 if (!incoming || Object.keys(incoming).length === 0) return current;
 const merged: Record<string, RunStepItem[]> = { ...(current ?? {}) };
 for (const [runId, steps] of Object.entries(incoming)) {
  if (!older || !(runId in merged)) merged[runId] = steps;
 }
 return merged;
}
export function mergeProjection(state: Snapshot, patch: Projection, older = false): Snapshot {
 const run_steps = mergeRunSteps(state.run_steps, patch.run_steps, older);
 return { ...state,
  messages: mergeSorted(state.messages, patch.messages, m => m.id, cmpMessage, older),
  runs: patch.runs.length === 0
   ? state.runs
   : (older ? merge(patch.runs, state.runs, r => r.id) : merge(state.runs, patch.runs, r => r.id)),
  calls: mergeSorted(state.calls, patch.calls, c => c.id, cmpCall, older),
  ...(run_steps !== undefined ? { run_steps } : {}),
 };
}
export function applySync(state: Snapshot, page: SyncPage): Snapshot {
 if (page.reset || page.from_cursor !== state.cursor || page.next_cursor < state.cursor ||
     (page.has_more && page.next_cursor === state.cursor) || page.session.id !== state.session.id) {
  throw new Error('conversation_cursor_mismatch');
 }
 const { reset: _reset, from_cursor: _from, next_cursor, has_more: _more, ...patch } = page;
 const merged = mergeProjection(state, page);
 return { ...merged, ...patch, messages: merged.messages, runs: merged.runs,
  calls: merged.calls, ...(merged.run_steps !== undefined ? { run_steps: merged.run_steps } : {}),
  cursor: next_cursor, history: state.history };
}
export interface SyncTransport {
 snapshot(): Promise<Snapshot>;
 sync(cursor: number): Promise<SyncPage>;
 history(before: number): Promise<HistoryPage>;
}
export type ConversationPublishKind = 'refresh' | 'history';
export interface ConversationPublishMeta {
 kind: ConversationPublishKind;
}
/** One lane for history, timer, notifications and action refreshes. Never replay actions. */
export class ConversationSync {
 private state: Snapshot | null = null;
 private tail: Promise<unknown> = Promise.resolve();
 private pending: Promise<void> | null = null;
 private rescheduleTimer: ReturnType<typeof setTimeout> | null = null;
 private dirty = false;
 private reset = true;
 private alive = true;
 constructor(
  private transport: SyncTransport,
  private publish: (state: Snapshot, meta: ConversationPublishMeta) => void,
  private onError?: (error: unknown) => void,
 ) {}
 stop() {
  this.alive = false;
  if (this.rescheduleTimer !== null) {
   clearTimeout(this.rescheduleTimer);
   this.rescheduleTimer = null;
  }
 }
 private enqueue(job: () => Promise<void>): Promise<void> {
  const result = this.tail.then(async () => { if (this.alive) await job(); });
  this.tail = result.catch(() => {});
  return result;
 }
 refresh(): Promise<void> {
  if (this.rescheduleTimer !== null) {
   clearTimeout(this.rescheduleTimer);
   this.rescheduleTimer = null;
  }
  this.dirty = true;
  if (this.pending) return this.pending;
  let failed = false;
  this.pending = this.enqueue(async () => {
   // Bound each catch-up batch so continuous writers cannot starve history/UI,
   // and coalesce publish() to once per batch to avoid redundant full re-renders.
   let updated = false;
   try {
    for (let i = 0; i < 8 && this.alive && this.dirty; i++) {
     this.dirty = false;
     if (this.reset || !this.state) {
      const state = await this.transport.snapshot();
      if (!this.alive) return;
      this.state = state; this.reset = false; updated = true;
     } else {
      const page = await this.transport.sync(this.state.cursor);
      if (!this.alive) return;
      if (page.reset) { this.reset = true; this.dirty = true; continue; }
      try { this.state = applySync(this.state, page); }
      catch { this.reset = true; this.dirty = true; continue; }
      this.dirty ||= page.has_more;
      updated = true;
     }
    }
    if (updated && this.alive && this.state) this.publish(this.state, { kind: 'refresh' });
   } catch (error) {
    if (updated && this.alive && this.state) this.publish(this.state, { kind: 'refresh' });
    failed = true; this.reset = true; this.dirty = false; throw error;
   }
  }).finally(() => {
   this.pending = null;
   if (!failed && this.alive && this.dirty && this.rescheduleTimer === null) {
    this.rescheduleTimer = setTimeout(() => {
     this.rescheduleTimer = null;
     if (this.alive && this.dirty) {
      void this.refresh().catch(error => { if (this.alive) this.onError?.(error); });
     }
    }, 0);
   }
  });
  return this.pending;
 }
 older(): Promise<void> {
  return this.enqueue(async () => {
   if (!this.state?.history.has_more || this.state.history.before === null) return;
   const page = await this.transport.history(this.state.history.before);
   if (!this.alive) return;
   this.state = { ...mergeProjection(this.state, page, true), history: page.history };
   this.publish(this.state, { kind: 'history' });
  });
 }
}
