import type { ImageDraft, ModelSelection } from './api';
import type { NovaClient } from './bridge';
import type { BridgeCallOptions } from './bridge/transport';

type Request = {
 session: string; workspace: string; selection: ModelSelection | null; persona?: string;
 text: string; images: ImageDraft[]; mode: 'send' | 'queue' | 'steer';
};
type Pending = {
 id: string;
 session: string;
 signature: string;
 createSignature?: string;
 workspace?: string;
 text: string;
 imageKeys: string[];
 uncertain?: boolean;
 uncertainMessage?: string;
 updatedAt?: number;
};

export type UncertainPendingSubmission = {
 key: string;
 id: string;
 session: string;
 workspace: string;
 text: string;
 message: string;
 updatedAt: number;
};

export class SendDeliveryError extends Error {
 readonly sessionId: string;
 readonly uncertain: boolean;
 constructor(message: string, sessionId: string, uncertain: boolean) {
  super(message);
  this.name = 'SendDeliveryError';
  this.sessionId = sessionId;
  this.uncertain = uncertain;
 }
}

export type SendMessageBridge = Pick<NovaClient, 'call'>;

const storageKey = 'nova-pending-submissions-v1';
const corruptBackupKey = 'nova-pending-submissions-corrupt-v1';
const defaultUncertainMessage = '暂时无法确认是否送达，草稿已保留；恢复连接后重试会先核对回执';
const pendingListeners = new Set<() => void>();

function notifyPendingListeners(): void {
 for (const listener of pendingListeners) {
  try { listener(); } catch { /* isolate subscriber errors */ }
 }
}

export function subscribePendingSubmissions(listener: () => void): () => void {
 pendingListeners.add(listener);
 return () => { pendingListeners.delete(listener); };
}

function readPending(): Record<string, Pending> {
 const raw = localStorage.getItem(storageKey);
 if (!raw) return {};
 let value: unknown;
 try {
  value = JSON.parse(raw);
 } catch {
  try { localStorage.setItem(corruptBackupKey, raw); localStorage.removeItem(storageKey); } catch { /* ignore */ }
  return {};
 }
 if (!value || typeof value !== 'object' || Array.isArray(value) || Object.values(value).some((p: any) =>
  !p || typeof p.id !== 'string' || typeof p.session !== 'string' || typeof p.signature !== 'string' ||
  (p.createSignature !== undefined && typeof p.createSignature !== 'string') ||
  (p.workspace !== undefined && typeof p.workspace !== 'string') ||
  (p.uncertain !== undefined && typeof p.uncertain !== 'boolean') ||
  (p.uncertainMessage !== undefined && typeof p.uncertainMessage !== 'string') ||
  (p.updatedAt !== undefined && typeof p.updatedAt !== 'number') ||
  typeof p.text !== 'string' || !Array.isArray(p.imageKeys) || p.imageKeys.some((k: unknown) => typeof k !== 'string'))) {
  try { localStorage.setItem(corruptBackupKey, raw); localStorage.removeItem(storageKey); } catch { /* ignore */ }
  return {};
 }
 return value as Record<string, Pending>;
}

/** Atomic read-modify-write so concurrent sends across sessions never clobber each other. */
function mutatePending(fn: (journal: Record<string, Pending>) => void): void {
 const latest = readPending();
 fn(latest);
 localStorage.setItem(storageKey, JSON.stringify(latest));
 notifyPendingListeners();
}

function pendingWorkspace(pending: Pending): string {
 if (typeof pending.workspace === 'string') return pending.workspace;
 try {
  const parts = JSON.parse(pending.signature);
  if (Array.isArray(parts) && typeof parts[0] === 'string') return parts[0];
 } catch { /* ignore */ }
 return '';
}

/** Return persisted submissions whose delivery status could not be confirmed, newest first. */
export function listUncertainPendingSubmissions(): UncertainPendingSubmission[] {
 let journal: Record<string, Pending>;
 try {
  journal = readPending();
 } catch {
  return [];
 }
 const seenIds = new Set<string>();
 const rows: UncertainPendingSubmission[] = [];
 for (const [key, entry] of Object.entries(journal)) {
  if (!entry.uncertain || seenIds.has(entry.id)) continue;
  seenIds.add(entry.id);
  const resolvedSession = entry.session || (key === '__new__' ? '' : key);
  rows.push({
   key,
   id: entry.id,
   session: resolvedSession,
   workspace: pendingWorkspace(entry),
   text: entry.text,
   message: entry.uncertainMessage || defaultUncertainMessage,
   updatedAt: entry.updatedAt ?? 0,
  });
 }
 rows.sort((a, b) => b.updatedAt - a.updatedAt || a.key.localeCompare(b.key));
 return rows;
}

function pendingCreateSignature(pending: Pending): string | null {
 if (typeof pending.createSignature === 'string') return pending.createSignature;
 try {
  const parts = JSON.parse(pending.signature);
  if (Array.isArray(parts) && parts.length >= 3) return JSON.stringify(parts.slice(0, 3));
 } catch { /* ignore */ }
 return null;
}

function isSessionUnavailableError(error: unknown): boolean {
 const code = error && typeof error === 'object' && 'code' in error ? String((error as { code?: unknown }).code) : '';
 if (code === 'session/deleted' || code === 'session/not_found') return true;
 const message = error instanceof Error ? error.message : String(error);
 return message.includes('session_deleted:') || message.includes('会话已删除') || message.includes('Unknown session');
}

function isDraftConflictError(error: unknown): boolean {
 const message = error instanceof Error ? error.message : String(error);
 return message.includes('已有草稿');
}

/** Remove persisted pending journal records belonging to a deleted session. */
export function clearPendingSubmission(sessionId: string): void {
 if (!sessionId) return;
 try {
  mutatePending(journal => {
   const entry = journal[sessionId];
   delete journal[sessionId];
   for (const k of Object.keys(journal)) {
    if (journal[k].session === sessionId || (entry && journal[k].id === entry.id)) delete journal[k];
   }
  });
 } catch { /* ignore storage errors */ }
}

/** Persist operation identity before sending. No image bytes are stored in this journal. */
export async function sendMessage(
 request: Request,
 client: SendMessageBridge,
 created: (session: string) => void | Promise<void>,
 accepted: (text: string, imageKeys: string[]) => void,
 status: (message: string) => void = () => {},
): Promise<string> {
 const key = request.session || '__new__';
 let pending = readPending()[key];
 const createSignature = JSON.stringify([request.workspace.trim(), request.selection, request.persona ?? '']);
 const signature = JSON.stringify([request.workspace.trim(), request.selection, request.persona ?? '', request.text, request.mode,
  request.images.map(i => [i.key, i.path, i.sha256, i.artifact_id])]);
 const put = (entryKey: string, entry: Pending) => mutatePending(j => { j[entryKey] = entry; });
 const delKey = (entryKey: string) => mutatePending(j => { delete j[entryKey]; });
 const remove = () => mutatePending(j => {
  for (const k of Object.keys(j)) if (j[k].id === pending.id) delete j[k];
 });
 const markUncertain = (message: string) => {
  if (!pending) return;
  const ts = Math.max(Date.now(), (pending.updatedAt ?? 0) + 1);
  pending.uncertain = true;
  pending.uncertainMessage = message;
  pending.updatedAt = ts;
  try {
   mutatePending(j => {
    for (const k of Object.keys(j)) {
     if (j[k].id === pending.id) {
      j[k] = {
       ...j[k],
       session: pending.session,
       uncertain: true,
       uncertainMessage: message,
       updatedAt: ts,
      };
     }
    }
   });
  } catch { /* retain in-memory error even if storage fails */ }
 };
 const clearUncertain = () => {
  if (!pending || !pending.uncertain) return;
  delete pending.uncertain;
  delete pending.uncertainMessage;
  try {
   mutatePending(j => {
    for (const k of Object.keys(j)) {
     if (j[k].id === pending.id) {
      const next = { ...j[k] };
      delete next.uncertain;
      delete next.uncertainMessage;
      j[k] = next;
     }
    }
   });
  } catch { /* ignore */ }
 };
 const lookup = async (id: string) => {
  status('正在确认是否送达…');
  try {
   const res = await client.call('bridge.receipt', { idempotency_key: id });
   clearUncertain();
   return res;
  } catch {
   markUncertain(defaultUncertainMessage);
   throw new SendDeliveryError(defaultUncertainMessage, pending?.session || request.session, true);
  } finally { status(''); }
 };
 const isSessionActive = async (sessionId: string): Promise<boolean> => {
  status('正在确认上次创建的会话…');
  try {
   await client.call('sessions.snapshot', { session: sessionId, limit: 1 });
   return true;
  } catch (error) {
   if (isSessionUnavailableError(error)) return false;
   const message = '暂时无法确认上次创建的会话状态，草稿已保留；恢复连接后重试会先核对回执';
   markUncertain(message);
   throw new SendDeliveryError(message, pending?.session || request.session, true);
  } finally {
   status('');
  }
 };
 if (pending) {
  const receipt = await lookup(pending.id + '-send');
  if (receipt.found) {
   const res = receipt.result as { accepted?: boolean } | null;
   if (!res?.accepted) throw Error('发送回执无效，草稿已保留');
   if (!request.session) {
    if (pending.signature !== signature) {
     // Stale __new__ entry whose original submission was already sent & accepted on its own session.
     // Never hijack a different new-session draft into that old session.
     delKey(key);
     throw Error('上次新建会话的消息已确认送达，当前草稿尚未发送，请核对后再次发送');
    }
    let targetSession = pending.session;
    if (!targetSession) {
     const oldCreate = await lookup(pending.id + '-create');
     if (oldCreate.found) {
      targetSession = String((oldCreate.result as { session?: { id?: string } } | null)?.session?.id ?? '');
     }
    }
    if (targetSession) {
     pending.session = targetSession;
     try {
      await created(targetSession);
     } catch (error) {
      if (isDraftConflictError(error)) {
       remove();
       throw Error('上次新建会话的消息已确认送达，当前草稿尚未发送，请核对后再次发送');
      }
      throw error;
     }
    }
   }
   accepted(pending.text, pending.imageKeys);
   remove();
   return pending.session;
  }
  // BridgeRuntime serializes receipt lookup behind any in-flight mutation barrier.
  // An absent receipt therefore confirms no acceptance before this query.
  if (pending.signature !== signature) {
   if (!request.session && pendingCreateSignature(pending) === createSignature) {
    const oldCreate = await lookup(pending.id + '-create');
    if (oldCreate.found) {
     const createdSnap = oldCreate.result as { session?: { id?: string } } | null;
     const recoveredId = String(createdSnap?.session?.id ?? '');
     if (recoveredId && await isSessionActive(recoveredId)) {
      pending.session = recoveredId;
      mutatePending(j => { if (j[key]?.id === pending.id) j[key] = pending; });
      try {
       await created(recoveredId);
      } catch (error) {
       if (isDraftConflictError(error)) {
        delKey(key);
        throw Error('上次创建的会话已有草稿，已解除新建锁定，请再次发送以创建新会话');
       }
       throw error;
      }
      mutatePending(j => {
       if (!j[recoveredId] || j[recoveredId].id === pending.id) j[recoveredId] = pending;
       if (j[key]?.id === pending.id) delete j[key];
      });
      throw Error('已恢复上次创建的会话，草稿已保留，请再次发送');
     }
    }
   }
   // When freeing __new__, remove only the __new__ entry so any previously migrated session
   // retains its own recovery record independently.
   if (!request.session) delKey(key);
   else remove();
   pending = undefined!;
  } else if (!request.session) {
   const oldCreate = await lookup(pending.id + '-create');
   if (oldCreate.found) {
    const createdSnap = oldCreate.result as { session?: { id?: string } } | null;
    const recoveredId = String(createdSnap?.session?.id ?? '');
    if (recoveredId && await isSessionActive(recoveredId)) {
     pending.session = recoveredId;
    } else {
     delKey(key);
     pending = undefined!;
    }
   }
  }
 }
 if (!pending) {
  pending = { id: crypto.randomUUID(), session: request.session, signature, createSignature,
   workspace: request.workspace.trim(), text: request.text, imageKeys: request.images.map(i => i.key), updatedAt: Date.now() };
  put(key, pending);
 }
 async function operation<T>(
  invokeOp: (opts: BridgeCallOptions) => Promise<T>,
  suffix: string,
 ): Promise<T> {
  try {
   return await invokeOp({ idempotencyKey: pending.id + suffix });
  } catch (error) {
   const receipt = await lookup(pending.id + suffix);
   if (receipt.found) return receipt.result as T;
   throw error;
  }
 }
 let session = pending.session;
 if (!request.session) {
  if (!session) {
   const result = await operation(
    opts => client.call('sessions.create', {
     workspace: request.workspace.trim(),
     ...(request.selection?.profile ? { profile: request.selection.profile, effort: request.selection.effort ?? null } : {}),
     ...(request.persona ? { persona: request.persona } : {}),
    }, opts),
    '-create',
   );
   session = String((result.session as { id: string }).id);
   pending.session = session;
  }
  // Record session id on __new__ before ownership migration, then transfer journal key
  // atomically once migration succeeds so __new__ is immediately free and never left stale.
  mutatePending(j => { if (j[key]?.id === pending.id) j[key] = pending; });
  try {
   await created(session);
  } catch (error) {
   if (isDraftConflictError(error)) delKey(key);
   throw error;
  }
  mutatePending(j => {
   j[session] = pending;
   if (j[key]?.id === pending.id) delete j[key];
  });
 }
 const attachments: string[] = [];
 for (const [index, image] of request.images.entries()) {
  if (image.artifact_id && request.session) {
   attachments.push(image.artifact_id);
   continue;
  }
  let payload: Record<string, unknown>;
  if (image.path) {
   payload = { path: image.path, sha256: image.sha256 };
  } else {
   const comma = typeof image.url === 'string' ? image.url.indexOf(',') : -1;
   if (typeof image.url !== 'string' || !image.url.startsWith('data:') || comma < 0) {
    throw new Error(`附件「${image.name || '未命名'}」数据格式无效，请重新添加后发送`);
   }
   payload = { name: image.name, data: image.url.slice(comma + 1) };
  }
  const result = await operation(
   opts => client.call('sessions.attach', {
    session,
    ...payload,
   }, opts),
   `-attach-${index}`,
  );
  attachments.push(result.id);
 }
 const result = await operation(
  opts => client.call('sessions.send', {
   session, text: request.text, mode: request.mode, attachments,
  }, opts),
  '-send',
 );
 if (!result.accepted) throw new Error('消息未被接受，草稿已保留');
 accepted(pending.text, pending.imageKeys);
 remove();
 return session;
}
