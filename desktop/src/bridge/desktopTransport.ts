/** Desktop Tauri v2 transport over nova-bridge-2 (async invoke + Channel + unified event bus). */
import { Channel, invoke } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';
import {
  NovaBridgeError,
  isNovaErrorShape,
  toNovaBridgeError,
  type BridgeCallOptions,
  type BridgeConnectionState,
  type BridgeEventEnvelope,
  type BridgeResyncNotice,
  type BridgeSubscriptionHandlers,
  type BridgeTransport,
} from './transport';

interface RawBridgeFrame {
  v?: number;
  kind?: string;
  id?: string;
  chunk_seq?: number;
  data?: unknown;
  ok?: boolean;
  result?: unknown;
  error?: unknown;
  epoch?: string;
  seq?: number;
  topic?: string;
  event?: string;
  payload?: unknown;
  topics?: string[];
  reason?: string;
  fatal?: boolean;
  features?: Record<string, boolean>;
}

let reqSeq = 0;
function nextRequestId(prefix: string): string {
  reqSeq += 1;
  return `${prefix}-${Date.now().toString(36)}-${reqSeq}`;
}

export class DesktopStdioTransport implements BridgeTransport {
  readonly surface = 'desktop' as const;
  private subscribers = new Set<BridgeSubscriptionHandlers>();
  private state: BridgeConnectionState = { kind: 'connecting' };
  private fatalReason = '';
  private unlistenPromise: Promise<() => void> | null = null;
  private started = false;
  private onFatalClosed?: (reason: string) => void;

  constructor(options?: { onFatalClosed?: (reason: string) => void }) {
    this.onFatalClosed = options?.onFatalClosed;
  }

  private ensureListening(): void {
    if (this.started) return;
    this.started = true;
    if (typeof window === 'undefined' || !('__TAURI_INTERNALS__' in window)) {
      return;
    }
    this.unlistenPromise = listen<RawBridgeFrame>('nova-bridge-event', ev => {
      this.handleIncomingEvent(ev.payload);
    }).catch(() => () => {});
    void invoke<RawBridgeFrame>('bridge_hello')
      .then(ack => {
        if (ack && ack.kind === 'hello_ack') {
          this.handleIncomingEvent(ack);
        }
      })
      .catch(err => {
        const mapped = toNovaBridgeError(err);
        if (!this.fatalReason) {
          if (mapped.code === 'bridge/transport_closed' || !mapped.retryable) {
            this.markFatalClosed(mapped.message || 'Python 桥接启动失败');
          } else {
            this.publishState({
              kind: 'reconnecting',
              attempt: 1,
              error: mapped.message || 'Python 桥接握手失败',
            });
          }
        }
      });
  }

  private publishState(next: BridgeConnectionState): void {
    this.state = next;
    for (const sub of this.subscribers) {
      try {
        sub.onStateChange?.(next);
      } catch {
        // Isolate subscriber errors.
      }
    }
  }

  private markFatalClosed(reason: string): void {
    if (this.fatalReason) return;
    const normalized = reason.startsWith('bridge_closed:') ? reason : `bridge_closed: ${reason}`;
    this.fatalReason = normalized;
    this.publishState({ kind: 'closed', fatal: true, reason: normalized });
    try {
      this.onFatalClosed?.(normalized);
    } catch {
      // Ignore callback error.
    }
  }

  private handleIncomingEvent(frame: RawBridgeFrame): void {
    if (!frame || typeof frame !== 'object') return;
    if (frame.kind === 'hello_ack') {
      if (!this.fatalReason) {
        this.publishState({
          kind: 'ready',
          epoch: String(frame.epoch || ''),
          features: (frame.features && typeof frame.features === 'object') ? frame.features : {},
        });
      }
      return;
    }
    if (frame.kind === 'bridge_closed') {
      this.markFatalClosed(String(frame.reason || 'Python 服务已退出'));
      return;
    }
    if (frame.kind === 'resync_required') {
      const notice: BridgeResyncNotice = {
        epoch: String(frame.epoch || ''),
        seq: Number(frame.seq || 0),
        topics: Array.isArray(frame.topics) ? frame.topics.map(String) : ['*'],
        reason: (frame.reason as BridgeResyncNotice['reason']) || 'history_gap',
      };
      for (const sub of this.subscribers) {
        try {
          void sub.onResync?.(notice);
        } catch {
          // Isolate subscriber errors.
        }
      }
      return;
    }
    if (frame.kind === 'event' && typeof frame.topic === 'string') {
      const env: BridgeEventEnvelope = {
        epoch: String(frame.epoch || ''),
        seq: Number(frame.seq || 0),
        topic: frame.topic,
        event: String(frame.event || 'updated'),
        payload: frame.payload,
      };
      for (const sub of this.subscribers) {
        try {
          sub.onEvent?.(env);
        } catch {
          // Isolate subscriber errors.
        }
      }
    }
  }

  async call<Result = unknown>(
    op: string,
    args: Record<string, unknown>,
    options?: BridgeCallOptions,
  ): Promise<Result> {
    this.ensureListening();
    if (this.fatalReason) {
      throw new NovaBridgeError({ code: 'bridge/transport_closed', message: this.fatalReason, retryable: false });
    }
    if (options?.signal?.aborted) {
      throw new NovaBridgeError({ code: 'bridge/cancelled', message: '操作已取消', retryable: false });
    }

    const id = nextRequestId('call');
    const onAbort = () => {
      void invoke('bridge_cancel', { id, reason: 'user_aborted' }).catch(() => {});
    };
    options?.signal?.addEventListener('abort', onAbort, { once: true });

    try {
      return await invoke<Result>('bridge_call', {
        id,
        op,
        args: args ?? {},
        timeoutMs: options?.timeoutMs ?? null,
        idempotencyKey: options?.idempotencyKey ?? null,
      });
    } catch (rawError) {
      const err = toNovaBridgeError(rawError);
      if (err.code === 'bridge/transport_closed') {
        this.markFatalClosed(err.message);
      }
      throw err;
    } finally {
      options?.signal?.removeEventListener('abort', onAbort);
    }
  }

  stream<Chunk = unknown, Final = unknown>(
    op: string,
    args: Record<string, unknown>,
    options?: BridgeCallOptions,
  ): AsyncIterable<Chunk, Final | undefined, void> {
    this.ensureListening();
    const self = this;
    return {
      [Symbol.asyncIterator](): AsyncIterator<Chunk, Final | undefined, void> {
        const queue: RawBridgeFrame[] = [];
        let wake: (() => void) | null = null;
        let ended = false;
        let settledByRemote = false;
        let cancelReason = 'user_aborted';
        let streamError: NovaBridgeError | null = null;
        let finalResult: Final | undefined;
        let started = false;
        const id = nextRequestId('stream');

        const notify = () => {
          const fn = wake;
          wake = null;
          fn?.();
        };

        const cancelRemote = (reason: string) => {
          void invoke('bridge_cancel', { id, reason }).catch(() => {});
        };

        const onAbort = () => {
          if (!ended) {
            ended = true;
            cancelReason = 'user_aborted';
            streamError = new NovaBridgeError({ code: 'bridge/cancelled', message: '操作已取消', retryable: false });
            cancelRemote(cancelReason);
            notify();
          }
        };

        const startStream = () => {
          if (started) return;
          started = true;
          if (self.fatalReason) {
            ended = true;
            streamError = new NovaBridgeError({
              code: 'bridge/transport_closed',
              message: self.fatalReason,
              retryable: false,
            });
            return;
          }
          if (options?.signal?.aborted) {
            ended = true;
            streamError = new NovaBridgeError({ code: 'bridge/cancelled', message: '操作已取消', retryable: false });
            return;
          }
          options?.signal?.addEventListener('abort', onAbort, { once: true });

          const channel = new Channel<RawBridgeFrame>();
          channel.onmessage = frame => {
            if (ended) return;
            if (frame.kind === 'stream_chunk') {
              queue.push(frame);
              notify();
            } else if (frame.kind === 'stream_end') {
              ended = true;
              settledByRemote = true;
              options?.signal?.removeEventListener('abort', onAbort);
              if (frame.ok) {
                finalResult = frame.result as Final | undefined;
              } else {
                const err = isNovaErrorShape(frame.error)
                  ? new NovaBridgeError(frame.error)
                  : toNovaBridgeError(frame.error);
                if (err.code === 'bridge/transport_closed') {
                  self.markFatalClosed(err.message);
                }
                streamError = err;
              }
              notify();
            }
          };

          void invoke<string>('bridge_stream', {
            id,
            op,
            args: args ?? {},
            timeoutMs: options?.timeoutMs ?? null,
            onFrame: channel,
          }).then(() => {
            if (ended && !settledByRemote) {
              cancelRemote(cancelReason);
            }
          }).catch(rawError => {
            if (ended) return;
            ended = true;
            settledByRemote = true;
            options?.signal?.removeEventListener('abort', onAbort);
            const err = toNovaBridgeError(rawError);
            if (err.code === 'bridge/transport_closed') {
              self.markFatalClosed(err.message);
            }
            streamError = err;
            notify();
          });
        };

        return {
          async next(): Promise<IteratorResult<Chunk, Final | undefined>> {
            startStream();
            while (true) {
              if (queue.length > 0) {
                const frame = queue.shift()!;
                return { done: false, value: frame.data as Chunk };
              }
              if (ended) {
                if (streamError) throw streamError;
                return { done: true, value: finalResult };
              }
              await new Promise<void>(resolve => {
                wake = resolve;
              });
            }
          },
          async return(): Promise<IteratorResult<Chunk, Final | undefined>> {
            if (!ended) {
              ended = true;
              cancelReason = 'consumer_closed';
              options?.signal?.removeEventListener('abort', onAbort);
              cancelRemote(cancelReason);
              notify();
            }
            return { done: true, value: undefined };
          },
        };
      },
    };
  }

  subscribe(handlers: BridgeSubscriptionHandlers): () => void {
    this.ensureListening();
    this.subscribers.add(handlers);
    try {
      handlers.onStateChange?.(this.state);
    } catch {
      // Isolate subscriber errors.
    }
    return () => {
      this.subscribers.delete(handlers);
    };
  }

  async close(): Promise<void> {
    const p = this.unlistenPromise;
    this.unlistenPromise = null;
    if (p) {
      const unlisten = await p;
      unlisten();
    }
    this.subscribers.clear();
  }
}
