/** React-agnostic DomainStore<T> (inspired by DSH SettingsDescribeMirror) + useDomainStore hook. */
import { useEffect, useSyncExternalStore } from 'react';
import {
  toNovaBridgeError,
  type BridgeEventEnvelope,
  type BridgeResyncNotice,
  type BridgeTransport,
  type NovaBridgeError,
} from './transport';

export interface DomainStoreSnapshot<T> {
  readonly status: 'idle' | 'loading' | 'ready' | 'error';
  readonly view: T | null;
  readonly refreshing: boolean;
  readonly error: NovaBridgeError | null;
  readonly generation: number;
  readonly fromCache: boolean;
}

export interface DomainStoreOptions<T> {
  readonly topics: readonly string[];
  readonly transport: BridgeTransport;
  readonly fetchView: (signal: AbortSignal, background: boolean) => Promise<T>;
  readonly getRevision?: (view: T) => string | undefined;
  readonly matchesEvent?: (evt: BridgeEventEnvelope, current: T | null) => boolean;
}

function topicMatches(pattern: string, topic: string): boolean {
  if (pattern === '*' || pattern === topic) return true;
  if (pattern.endsWith('.*')) {
    return topic.startsWith(pattern.slice(0, -1));
  }
  return false;
}

export class DomainStore<T> {
  private snapshot: DomainStoreSnapshot<T> = {
    status: 'idle',
    view: null,
    refreshing: false,
    error: null,
    generation: 0,
    fromCache: false,
  };
  private listeners = new Set<() => void>();
  private inFlight: Promise<T | null> | null = null;
  private activeAbort: AbortController | null = null;
  private rerunRequested = false;
  private hasAuthoritativeView = false;
  private unsubTransport: (() => void) | null = null;
  private disposed = false;

  constructor(private readonly options: DomainStoreOptions<T>) {}

  getSnapshot = (): DomainStoreSnapshot<T> => this.snapshot;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    this.ensureTransportSubscription();
    return () => {
      this.listeners.delete(listener);
    };
  };

  private emit(): void {
    for (const listener of this.listeners) {
      try {
        listener();
      } catch {
        // Isolate React/listener errors.
      }
    }
  }

  private setSnapshot(patch: Partial<DomainStoreSnapshot<T>>): void {
    this.snapshot = { ...this.snapshot, ...patch };
    this.emit();
  }

  private ensureTransportSubscription(): void {
    if (this.unsubTransport || this.disposed) return;
    this.unsubTransport = this.options.transport.subscribe({
      onEvent: evt => {
        if (this.disposed) return;
        const matched = this.options.topics.some(pattern => topicMatches(pattern, evt.topic));
        if (!matched) return;
        if (this.options.matchesEvent && !this.options.matchesEvent(evt, this.snapshot.view)) {
          return;
        }
        // Skip redundant refresh if event revision already matches our folded authoritative view.
        if (this.hasAuthoritativeView && this.snapshot.view && this.options.getRevision && evt.payload && typeof evt.payload === 'object') {
          const evRev = (evt.payload as Record<string, unknown>).revision;
          const curRev = this.options.getRevision(this.snapshot.view);
          if (typeof evRev === 'string' && curRev && evRev === curRev) {
            return;
          }
        }
        void this.refresh({ background: true });
      },
      onResync: (notice: BridgeResyncNotice) => {
        if (this.disposed) return;
        const hit =
          notice.topics.includes('*') ||
          notice.topics.some(t => this.options.topics.some(p => topicMatches(p, t)));
        if (hit && this.snapshot.status !== 'idle') {
          return this.refresh({ background: true }).then(() => undefined);
        }
      },
    });
  }

  /**
   * Pre-warm UI from a non-authoritative cache snapshot (e.g., local/cloud read cache).
   * - Never overwrites an already-loaded live or mutated view, even if cache resolves late.
   * - Does NOT advance `generation`, so an in-flight live `refresh()` still wins when it resolves.
   */
  seedFromCache(cachedView: T): boolean {
    if (this.disposed || this.hasAuthoritativeView || this.snapshot.view !== null) {
      return false;
    }
    this.ensureTransportSubscription();
    this.setSnapshot({
      status: 'ready',
      view: cachedView,
      fromCache: true,
    });
    return true;
  }

  /** Fold a mutation's authoritative returned view immediately and invalidate older in-flight reads. */
  acceptView(nextView: T): void {
    if (this.disposed) return;
    this.ensureTransportSubscription();
    this.hasAuthoritativeView = true;
    this.setSnapshot({
      status: 'ready',
      view: nextView,
      error: null,
      fromCache: false,
      generation: this.snapshot.generation + 1,
    });
  }

  /** Trigger initial authoritative load if never fetched/accepted yet (cache seeds still trigger live refresh). */
  ensureLoaded(): Promise<T | null> {
    this.ensureTransportSubscription();
    if (this.inFlight) {
      return this.inFlight;
    }
    if (!this.hasAuthoritativeView) {
      return this.refresh({ background: this.snapshot.view !== null });
    }
    return Promise.resolve(this.snapshot.view);
  }

  /**
   * Single-flight refresh with microtask-safe rerun:
   * - Concurrent calls coalesce and mark `rerunRequested = true`.
   * - `inFlight` is cleared synchronously inside `finally` before re-checking `rerunRequested`.
   * - Stale responses whose start generation lags behind `acceptView()` are discarded without leaking `refreshing`.
   * - On failure when a previous view exists, keeps `status: 'ready'` and old view (no blank screen).
   */
  refresh(opts?: { background?: boolean }): Promise<T | null> {
    this.ensureTransportSubscription();
    if (this.disposed) return Promise.resolve(this.snapshot.view);
    if (this.inFlight) {
      this.rerunRequested = true;
      return this.inFlight;
    }

    const background = Boolean(opts?.background);
    const startGen = this.snapshot.generation;
    const controller = new AbortController();
    this.activeAbort = controller;

    if (this.snapshot.view === null) {
      this.setSnapshot({ status: 'loading', refreshing: true, error: null });
    } else {
      this.setSnapshot({ refreshing: true });
    }

    const run = (async (): Promise<T | null> => {
      try {
        const nextView = await this.options.fetchView(controller.signal, background);
        if (this.disposed) return this.snapshot.view;
        // Never overwrite a newer authoritative view accepted while this read was in flight.
        if (this.snapshot.generation !== startGen) {
          if (this.snapshot.refreshing) {
            this.setSnapshot({ refreshing: false });
          }
          return this.snapshot.view;
        }
        this.hasAuthoritativeView = true;
        this.setSnapshot({
          status: 'ready',
          view: nextView,
          refreshing: false,
          error: null,
          fromCache: false,
          generation: this.snapshot.generation + 1,
        });
        return nextView;
      } catch (rawErr) {
        if (this.disposed) return this.snapshot.view;
        const err = toNovaBridgeError(rawErr);
        if (err.code === 'bridge/cancelled') {
          this.setSnapshot({ refreshing: false });
          return this.snapshot.view;
        }
        if (this.snapshot.view !== null) {
          // Keep existing view visible on refresh error (anti-blank-screen).
          this.setSnapshot({ status: 'ready', refreshing: false, error: err });
          return this.snapshot.view;
        }
        this.setSnapshot({ status: 'error', refreshing: false, error: err });
        return null;
      } finally {
        if (this.activeAbort === controller) {
          this.activeAbort = null;
        }
        this.inFlight = null;
        if (this.rerunRequested && !this.disposed) {
          this.rerunRequested = false;
          void this.refresh({ background: true });
        }
      }
    })();

    this.inFlight = run;
    return run;
  }

  dispose(): void {
    this.disposed = true;
    this.activeAbort?.abort();
    this.activeAbort = null;
    this.unsubTransport?.();
    this.unsubTransport = null;
    this.listeners.clear();
  }
}

export function useDomainStore<T>(
  store: DomainStore<T>,
  options?: { autoLoad?: boolean },
): DomainStoreSnapshot<T> & { refresh: () => Promise<T | null> } {
  const autoLoad = options?.autoLoad ?? true;
  const snap = useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot);
  useEffect(() => {
    if (autoLoad) {
      void store.ensureLoaded();
    }
  }, [store, autoLoad]);
  return {
    ...snap,
    refresh: () => store.refresh({ background: false }),
  };
}
