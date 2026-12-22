import { useEffect, useRef, useState } from 'react';
import type { ImageDraft } from './api';

export const NEW_DRAFT_KEY = '__new__';
export const DEFAULT_DRAFTS_STORAGE_KEY = 'nova-drafts';
export type DraftTarget = { key: string };
export type DraftAttachment = { readonly key: string };

export type ComposerDraftState<A extends DraftAttachment = ImageDraft> = {
 drafts: Record<string, string>;
 images: Record<string, A[]>;
 /** Monotonic per-key edit revision to prevent ABA text-edit loss on async send ACK. */
 revisions?: Record<string, number>;
};

export type ComposerDraftAction<A extends DraftAttachment = ImageDraft> =
 | { type: 'text'; key: string; value: string }
 | { type: 'images_add'; key: string; images: A[]; maxAttachments?: number }
 | { type: 'image_remove'; key: string; imageKey: string }
 | { type: 'move'; from: string; to: string }
 | { type: 'sent'; key: string; text: string; imageKeys: string[]; revision?: number }
 | { type: 'clear'; key: string };

export function composerDraftReducer<A extends DraftAttachment = ImageDraft>(
 state: ComposerDraftState<A>,
 action: ComposerDraftAction<A>,
): ComposerDraftState<A> {
 switch (action.type) {
  case 'text': {
   if ((state.drafts[action.key] ?? '') === action.value) return state;
   const prevRev = state.revisions?.[action.key] ?? 0;
   return {
    ...state,
    drafts: { ...state.drafts, [action.key]: action.value },
    revisions: { ...(state.revisions ?? {}), [action.key]: prevRev + 1 },
   };
  }
  case 'images_add': {
   const current = state.images[action.key] ?? [];
   const limit = action.maxAttachments ?? 8;
   if (current.length + action.images.length > limit) throw new Error(`每条消息最多${limit}个附件`);
   return { ...state, images: { ...state.images, [action.key]: [...current, ...action.images] } };
  }
  case 'image_remove':
   return { ...state, images: { ...state.images, [action.key]: (state.images[action.key] ?? []).filter(image => image.key !== action.imageKey) } };
  case 'move': {
   if (action.from === action.to) return state;
   const drafts = { ...state.drafts };
   const images = { ...state.images };
   const revisions = { ...(state.revisions ?? {}) };
   // Only move to a freshly created session, never merge two existing drafts.
   if (drafts[action.to] || images[action.to]?.length) throw new Error('目标会话已有草稿');
   drafts[action.to] = drafts[action.from] ?? '';
   images[action.to] = images[action.from] ?? [];
   revisions[action.to] = revisions[action.from] ?? 0;
   delete drafts[action.from];
   delete images[action.from];
   delete revisions[action.from];
   return { drafts, images, revisions };
  }
  case 'sent': {
   const currentRev = state.revisions?.[action.key] ?? 0;
   const textUnchanged = action.revision !== undefined
    ? currentRev === action.revision && state.drafts[action.key] === action.text
    : state.drafts[action.key] === action.text;
   const drafts = textUnchanged ? { ...state.drafts, [action.key]: '' } : state.drafts;
   const revisions = textUnchanged
    ? { ...(state.revisions ?? {}), [action.key]: currentRev + 1 }
    : (state.revisions ?? {});
   const sent = new Set(action.imageKeys);
   const images = { ...state.images, [action.key]: (state.images[action.key] ?? []).filter(image => !sent.has(image.key)) };
   return { drafts, images, revisions };
  }
  case 'clear': {
   if (!(action.key in state.drafts) && !(action.key in state.images) && !(action.key in (state.revisions ?? {}))) return state;
   const drafts = { ...state.drafts };
   const images = { ...state.images };
   const revisions = { ...(state.revisions ?? {}) };
   delete drafts[action.key];
   delete images[action.key];
   delete revisions[action.key];
   return { drafts, images, revisions };
  }
 }
}

export function readStoredDrafts(storageKey: string | null = DEFAULT_DRAFTS_STORAGE_KEY): Record<string, string> {
 if (!storageKey) return {};
 try {
  const value: unknown = JSON.parse(localStorage.getItem(storageKey) || '{}');
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {};
  return Object.fromEntries(Object.entries(value).filter(([, text]) => typeof text === 'string'));
 } catch { return {}; }
}

export interface UseComposerDraftsOptions {
 /** localStorage key for text draft persistence (pass `null` for memory-only). Defaults to `'nova-drafts'`. */
 storageKey?: string | null;
 /** Maximum attachments allowed per message. Defaults to `8`. */
 maxAttachments?: number;
}

export function useComposerDrafts<A extends DraftAttachment = ImageDraft>(
 session: string,
 options?: UseComposerDraftsOptions,
) {
 const storageKey = options && 'storageKey' in options ? (options.storageKey ?? null) : DEFAULT_DRAFTS_STORAGE_KEY;
 const maxAttachments = options?.maxAttachments ?? 8;
 const [state, setState] = useState<ComposerDraftState<A>>(() => ({ drafts: readStoredDrafts(storageKey), images: {}, revisions: {} }));
 const current = useRef(state);
 const prevStorageKey = useRef(storageKey);
 const targets = useRef(new Map<string, DraftTarget>());
 if (prevStorageKey.current !== storageKey) {
  prevStorageKey.current = storageKey;
  targets.current.clear();
  const reloaded: ComposerDraftState<A> = { drafts: readStoredDrafts(storageKey), images: {}, revisions: {} };
  current.current = reloaded;
  setState(reloaded);
 }
 // Event-time state makes concurrent attachment completions validate against the latest
 // count; no side effects/errors inside a React updater or reducer render pass.
 function dispatch(action: ComposerDraftAction<A>) {
  const next = composerDraftReducer(current.current, action);
  current.current = next;
  setState(next);
 }
 useEffect(() => {
  if (!storageKey) return;
  try { localStorage.setItem(storageKey, JSON.stringify(state.drafts)); } catch { /* retain in memory */ }
 }, [state.drafts, storageKey]);
 const key = session || NEW_DRAFT_KEY;
 // Capture per render, not after a picker/upload await: old callbacks must
 // follow a migrated draft rather than acquire the next __new__ draft.
 let target = targets.current.get(key);
 if (!target) { target = { key }; targets.current.set(key, target); }
 const capturedTarget = target;
 function captureTarget(): DraftTarget { return capturedTarget; }
 return {
  key,
  text: state.drafts[key] ?? '',
  images: state.images[key] ?? [],
  revision: state.revisions?.[key] ?? 0,
  captureTarget,
  setText: (value: string, target?: DraftTarget) => dispatch({ type: 'text', key: target?.key ?? key, value }),
  addImages: (images: A[], target: DraftTarget) => dispatch({ type: 'images_add', key: target.key, images, maxAttachments }),
  removeImage: (imageKey: string, target?: DraftTarget) => dispatch({ type: 'image_remove', key: target?.key ?? key, imageKey }),
  move: (to: string, target: DraftTarget) => {
   dispatch({ type: 'move', from: target.key, to });
   targets.current.delete(target.key);
   target.key = to;
   targets.current.set(to, target);
  },
  sent: (text: string, imageKeys: string[], target: DraftTarget, revision?: number) => dispatch({ type: 'sent', key: target.key, text, imageKeys, revision }),
  clear: (targetKey: string = key) => {
   dispatch({ type: 'clear', key: targetKey });
   targets.current.delete(targetKey);
  },
 };
}
