/**
 * Browser development BridgeTransport talking to Vite's `/__nova_dev_bridge` middleware.
 * Only active in `vite serve` when running outside Tauri (never bundled into production builds
 * and never fabricates `__TAURI_INTERNALS__`).
 */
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

export interface DevHttpTransportOptions {
  readonly baseUrl?: string;
  readonly onFatalClosed?: (reason: string) => void;
  readonly fetchImpl?: typeof fetch;
  readonly eventSourceCtor?: new (url: string) => EventSource;
}

let reqSeq = 0;
function nextRequestId(prefix: string): string {
  reqSeq += 1;
  return `${prefix}-${Date.now().toString(36)}-${reqSeq}`;
}

export class DevHttpBridgeTransport implements BridgeTransport {
  readonly surface = 'desktop' as const;
  private readonly baseUrl: string;
  private readonly onFatalClosed?: (reason: string) => void;
  private readonly fetchFn: typeof fetch;
  private readonly eventSourceCtor?: new (url: string) => EventSource;
  private readonly subscribers = new Set<BridgeSubscriptionHandlers>();
  private state: BridgeConnectionState = { kind: 'connecting' };
  private fatalReason = '';
  private started = false;
  private eventSource: EventSource | null = null;

  constructor(options?: DevHttpTransportOptions) {
    this.baseUrl = (options?.baseUrl || '/__nova_dev_bridge').replace(/\/+$/, '');
    this.onFatalClosed = options?.onFatalClosed;
    this.fetchFn = options?.fetchImpl ?? ((...args) => fetch(...args));
    this.eventSourceCtor =
      options?.eventSourceCtor ?? (typeof EventSource !== 'undefined' ? EventSource : undefined);
  }

  private ensureListening(): void {
    if (this.started) return;
    this.started = true;
    if (!this.eventSourceCtor) return;
    const es = new this.eventSourceCtor(`${this.baseUrl}/events`);
    this.eventSource = es;
    es.onmessage = ev => {
      try {
        const frame = JSON.parse(String(ev.data)) as RawBridgeFrame;
        this.handleIncomingFrame(frame);
      } catch {
        // Ignore malformed SSE frames.
      }
    };
    es.onerror = () => {
      if (!this.fatalReason && this.state.kind !== 'closed') {
        this.publishState({ kind: 'reconnecting', attempt: 1, error: '开发桥接事件流正在重连…' });
      }
    };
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
    this.eventSource?.close();
    this.eventSource = null;
    this.publishState({ kind: 'closed', fatal: true, reason: normalized });
    try {
      this.onFatalClosed?.(normalized);
    } catch {
      // Ignore callback error.
    }
  }

  private handleIncomingFrame(frame: RawBridgeFrame): void {
    if (!frame || typeof frame !== 'object') return;
    if (frame.kind === 'hello_ack') {
      if (!this.fatalReason) {
        this.publishState({
          kind: 'ready',
          epoch: String(frame.epoch || ''),
          features: frame.features && typeof frame.features === 'object' ? frame.features : {},
        });
      }
      return;
    }
    if (frame.kind === 'bridge_closed') {
      this.markFatalClosed(String(frame.reason || 'Python 开发桥接已退出'));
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

  private sendCancel(id: string, reason: string): void {
    void this.fetchFn(`${this.baseUrl}/cancel`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id, reason }),
    }).catch(() => {});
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

    const id = nextRequestId('devcall');
    const onAbort = () => {
      this.sendCancel(id, 'user_aborted');
    };
    options?.signal?.addEventListener('abort', onAbort, { once: true });

    try {
      const resp = await this.fetchFn(`${this.baseUrl}/call`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          id,
          op,
          args: args ?? {},
          timeoutMs: options?.timeoutMs ?? null,
          idempotencyKey: options?.idempotencyKey ?? null,
        }),
        signal: options?.signal,
      });
      const frame = (await resp.json()) as RawBridgeFrame;
      if (frame && frame.ok === true) {
        return frame.result as Result;
      }
      const err = isNovaErrorShape(frame?.error)
        ? new NovaBridgeError(frame.error)
        : toNovaBridgeError(frame?.error ?? `HTTP ${resp.status}`);
      if (err.code === 'bridge/transport_closed') {
        this.markFatalClosed(err.message);
      }
      throw err;
    } catch (rawError) {
      if (options?.signal?.aborted) {
        throw new NovaBridgeError({ code: 'bridge/cancelled', message: '操作已取消', retryable: false });
      }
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
        const id = nextRequestId('devstream');
        const fetchController = new AbortController();
        const queue: Chunk[] = [];
        let wake: (() => void) | null = null;
        let ended = false;
        let streamError: NovaBridgeError | null = null;
        let finalResult: Final | undefined;
        let started = false;

        const notify = () => {
          const fn = wake;
          wake = null;
          fn?.();
        };

        const onAbort = () => {
          if (!ended) {
            ended = true;
            streamError = new NovaBridgeError({ code: 'bridge/cancelled', message: '操作已取消', retryable: false });
            self.sendCancel(id, 'user_aborted');
            fetchController.abort();
            notify();
          }
        };

        const processFrame = (frame: RawBridgeFrame) => {
          if (ended) return;
          if (frame.kind === 'stream_chunk') {
            queue.push(frame.data as Chunk);
            notify();
          } else if (frame.kind === 'stream_end') {
            ended = true;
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

          void (async () => {
            try {
              const resp = await self.fetchFn(`${self.baseUrl}/stream`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                  id,
                  op,
                  args: args ?? {},
                  timeoutMs: options?.timeoutMs ?? null,
                }),
                signal: fetchController.signal,
              });
              if (!resp.ok || !resp.body) {
                throw new NovaBridgeError({
                  code: 'bridge/internal',
                  message: `开发流式桥接请求失败 (HTTP ${resp.status})`,
                  retryable: true,
                });
              }
              const reader = resp.body.getReader();
              const decoder = new TextDecoder();
              let buffer = '';
              const consumeLine = (raw: string) => {
                const rawLine = raw.trim();
                if (!rawLine.startsWith('data:')) return;
                const jsonText = rawLine.slice(5).trim();
                if (!jsonText) return;
                let frame: RawBridgeFrame;
                try {
                  frame = JSON.parse(jsonText) as RawBridgeFrame;
                } catch {
                  throw new NovaBridgeError({
                    code: 'bridge/internal',
                    message: '开发流式桥接收到损坏的 SSE 协议帧',
                    retryable: true,
                  });
                }
                processFrame(frame);
              };
              while (!ended) {
                const { done, value } = await reader.read();
                if (done) {
                  buffer += decoder.decode();
                  if (buffer.trim()) {
                    consumeLine(buffer);
                    buffer = '';
                  }
                  break;
                }
                buffer += decoder.decode(value, { stream: true });
                let idx = buffer.indexOf('\n');
                while (idx !== -1 && !ended) {
                  consumeLine(buffer.slice(0, idx));
                  buffer = buffer.slice(idx + 1);
                  idx = buffer.indexOf('\n');
                }
              }
              if (!ended) {
                ended = true;
                options?.signal?.removeEventListener('abort', onAbort);
                streamError = new NovaBridgeError({
                  code: 'bridge/transport_closed',
                  message: '开发流式桥接连接在收到结束帧前意外中断',
                  retryable: true,
                });
                notify();
              }
            } catch (rawError) {
              if (ended) return;
              ended = true;
              options?.signal?.removeEventListener('abort', onAbort);
              const err = options?.signal?.aborted
                ? new NovaBridgeError({ code: 'bridge/cancelled', message: '操作已取消', retryable: false })
                : toNovaBridgeError(rawError);
              if (err.code === 'bridge/transport_closed' && !err.retryable) {
                self.markFatalClosed(err.message);
              }
              streamError = err;
              notify();
            }
          })();
        };

        return {
          async next(): Promise<IteratorResult<Chunk, Final | undefined>> {
            startStream();
            while (true) {
              if (queue.length > 0) {
                return { done: false, value: queue.shift()! };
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
              options?.signal?.removeEventListener('abort', onAbort);
              self.sendCancel(id, 'consumer_closed');
              fetchController.abort();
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
    this.eventSource?.close();
    this.eventSource = null;
    this.subscribers.clear();
  }
}
