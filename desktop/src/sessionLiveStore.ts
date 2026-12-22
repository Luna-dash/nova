import { createContext, useContext, useSyncExternalStore } from 'react';
import type { LiveProgress, Snapshot } from './api';

export interface SessionLiveState {
  sessionId: string;
  live: LiveProgress | null | undefined;
  subagentLive: Readonly<Record<string, LiveProgress | null | undefined>>;
}

export interface SessionLiveStore {
  getSnapshot: () => SessionLiveState;
  subscribe: (listener: () => void) => () => void;
  reset: (sessionId: string, live?: LiveProgress | null, subagentLive?: Record<string, LiveProgress | null | undefined>) => void;
  syncFromSnapshot: (snapshot: Snapshot | null) => void;
  patchLive: (
    sessionId: string,
    patch: { live?: LiveProgress | null; subagent_live?: Record<string, LiveProgress | null | undefined> },
  ) => void;
  flush: () => void;
}

const EMPTY_SUBAGENT_LIVE: Readonly<Record<string, LiveProgress | null | undefined>> = Object.freeze({});
const INITIAL_STATE: SessionLiveState = Object.freeze({
  sessionId: '',
  live: null,
  subagentLive: EMPTY_SUBAGENT_LIVE,
});

function shallowEqualLive(a: LiveProgress | null | undefined, b: LiveProgress | null | undefined): boolean {
  if (a === b) return true;
  if (!a || !b) return false;
  return (
    a.run_id === b.run_id &&
    a.request_id === b.request_id &&
    a.call_id === b.call_id &&
    a.phase === b.phase &&
    a.label === b.label &&
    a.text === b.text &&
    a.thinking === b.thinking &&
    a.tool === b.tool &&
    a.truncated === b.truncated &&
    a.retry === b.retry &&
    a.delay === b.delay
  );
}

function shallowEqualSubagentLive(
  a: Readonly<Record<string, LiveProgress | null | undefined>>,
  b: Readonly<Record<string, LiveProgress | null | undefined>>,
): boolean {
  if (a === b) return true;
  const keysA = Object.keys(a);
  const keysB = Object.keys(b);
  if (keysA.length !== keysB.length) return false;
  for (let i = 0; i < keysA.length; i++) {
    const key = keysA[i];
    if (!Object.prototype.hasOwnProperty.call(b, key)) return false;
    if (!shallowEqualLive(a[key], b[key])) return false;
  }
  return true;
}

function extractSubagentLive(snapshot: Snapshot | null): Readonly<Record<string, LiveProgress | null | undefined>> {
  const children = snapshot?.subagents?.children;
  if (!children?.length) return EMPTY_SUBAGENT_LIVE;
  let next: Record<string, LiveProgress | null | undefined> | null = null;
  for (let i = 0; i < children.length; i++) {
    const child = children[i];
    if (child.live !== undefined) {
      if (!next) next = {};
      next[child.id] = child.live;
    }
  }
  return next ?? EMPTY_SUBAGENT_LIVE;
}

export function createSessionLiveStore(): SessionLiveStore {
  let state: SessionLiveState = INITIAL_STATE;
  const listeners = new Set<() => void>();
  let scheduled = false;
  let rafHandle: number | null = null;
  let timerHandle: ReturnType<typeof setTimeout> | null = null;

  const notify = () => {
    scheduled = false;
    rafHandle = null;
    timerHandle = null;
    for (const listener of listeners) listener();
  };

  const cancelScheduled = () => {
    if (rafHandle !== null && typeof cancelAnimationFrame === 'function') {
      cancelAnimationFrame(rafHandle);
      rafHandle = null;
    }
    if (timerHandle !== null) {
      clearTimeout(timerHandle);
      timerHandle = null;
    }
    scheduled = false;
  };

  const scheduleNotify = () => {
    if (scheduled || listeners.size === 0) return;
    scheduled = true;
    // Coalesce burst live_only frames within a single animation frame (or tick when hidden).
    const hidden = typeof document !== 'undefined' && document.visibilityState === 'hidden';
    if (!hidden && typeof requestAnimationFrame === 'function') {
      rafHandle = requestAnimationFrame(notify);
    } else {
      timerHandle = setTimeout(notify, 16);
    }
  };

  const commit = (next: SessionLiveState, immediate: boolean) => {
    if (
      next.sessionId === state.sessionId &&
      shallowEqualLive(next.live, state.live) &&
      shallowEqualSubagentLive(next.subagentLive, state.subagentLive)
    ) {
      return;
    }
    state = next;
    if (immediate) {
      cancelScheduled();
      notify();
    } else {
      scheduleNotify();
    }
  };

  return {
    getSnapshot: () => state,
    subscribe(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
        if (listeners.size === 0) cancelScheduled();
      };
    },
    reset(sessionId, live = null, subagentLive) {
      const nextSub = subagentLive && Object.keys(subagentLive).length > 0 ? { ...subagentLive } : EMPTY_SUBAGENT_LIVE;
      commit({ sessionId, live: live ?? null, subagentLive: nextSub }, true);
    },
    syncFromSnapshot(snapshot) {
      if (!snapshot) {
        commit(INITIAL_STATE, true);
        return;
      }
      commit(
        {
          sessionId: snapshot.session.id,
          live: snapshot.live ?? null,
          subagentLive: extractSubagentLive(snapshot),
        },
        true,
      );
    },
    patchLive(sessionId, patch) {
      if (!sessionId) return;
      const sameSession = state.sessionId === sessionId;
      const nextLive = patch.live !== undefined ? (patch.live ?? null) : (sameSession ? state.live : null);
      let nextSub = sameSession ? state.subagentLive : EMPTY_SUBAGENT_LIVE;
      if (patch.subagent_live !== undefined) {
        const merged: Record<string, LiveProgress | null | undefined> = sameSession ? { ...state.subagentLive } : {};
        for (const [childId, childLive] of Object.entries(patch.subagent_live)) {
          merged[childId] = childLive ?? null;
        }
        nextSub = Object.keys(merged).length > 0 ? merged : EMPTY_SUBAGENT_LIVE;
      }
      commit({ sessionId, live: nextLive, subagentLive: nextSub }, false);
    },
    flush() {
      if (scheduled) {
        cancelScheduled();
        notify();
      }
    },
  };
}

const SessionLiveContext = createContext<SessionLiveStore | null>(null);
export const SessionLiveProvider = SessionLiveContext.Provider;

const NOOP_SUBSCRIBE = () => () => {};
const EMPTY_SNAPSHOT = () => INITIAL_STATE;

export function useSessionLive(sessionId: string | undefined, fallbackLive?: LiveProgress | null): LiveProgress | null | undefined {
  const store = useContext(SessionLiveContext);
  const state = useSyncExternalStore(
    store ? store.subscribe : NOOP_SUBSCRIBE,
    store ? store.getSnapshot : EMPTY_SNAPSHOT,
    store ? store.getSnapshot : EMPTY_SNAPSHOT,
  );
  if (!store || !sessionId || state.sessionId !== sessionId) return fallbackLive;
  return state.live;
}

export function useSessionSubagentLive(
  sessionId: string | undefined,
): Readonly<Record<string, LiveProgress | null | undefined>> {
  const store = useContext(SessionLiveContext);
  const state = useSyncExternalStore(
    store ? store.subscribe : NOOP_SUBSCRIBE,
    store ? store.getSnapshot : EMPTY_SNAPSHOT,
    store ? store.getSnapshot : EMPTY_SNAPSHOT,
  );
  if (!store || !sessionId || state.sessionId !== sessionId) return EMPTY_SUBAGENT_LIVE;
  return state.subagentLive;
}

export function mergeSubagentsWithLive(
  subagents: Snapshot['subagents'],
  subagentLive: Readonly<Record<string, LiveProgress | null | undefined>>,
): Snapshot['subagents'] {
  if (!subagents?.children.length) return subagents;
  const keys = Object.keys(subagentLive);
  if (keys.length === 0) return subagents;
  let changed = false;
  const nextChildren = subagents.children.map(child => {
    if (!Object.prototype.hasOwnProperty.call(subagentLive, child.id)) return child;
    const nextLive = subagentLive[child.id] ?? null;
    if (shallowEqualLive(child.live, nextLive)) return child;
    changed = true;
    return { ...child, live: nextLive };
  });
  return changed ? { ...subagents, children: nextChildren } : subagents;
}
