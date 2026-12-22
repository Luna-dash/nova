/** Remote NovaLink v3 BridgeTransport implementing NOVA Bridge v2 over zero-mod NovaLink relays. */
import { BRIDGE_OPS } from '../generated/bridgeContract';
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
import type {
  ResyncInfo,
  SnapshotEntry,
  StreamSubscription,
  WorkloadContext,
  WorkloadEvent,
} from './novalinkTypes';

export const MAX_GET_QUERY_PATH_LEN = 2048;
export const MAX_SNAPSHOT_PATH_LEN = 320;
export const MAX_POST_QUERY_BODY_BYTES = 1_500_000;
export const MAX_WS_UPSTREAM_FRAME_CHARS = 60_000;
export const MIN_REMOTE_TIMEOUT_MS = 1_000;
export const MAX_REMOTE_TIMEOUT_MS = 115_000;
const WS_CONNECT_TIMEOUT_MS = 15_000;
const POST_QUERY_RETRY_DELAY_MS = 600;

interface RawBridgeRpcEnvelope {
  ok?: unknown;
  result?: unknown;
  error?: unknown;
}

interface RawWsStreamFrame {
  v?: number;
  kind?: string;
  id?: string;
  chunk_seq?: number;
  data?: unknown;
  ok?: boolean;
  result?: unknown;
  error?: unknown;
}

interface ActiveRemoteStream {
  readonly id: string;
  push: (frame: RawWsStreamFrame) => void;
  fail: (err: NovaBridgeError) => void;
}

let streamSeq = 0;
function nextStreamId(): string {
  streamSeq += 1;
  return `nl-stream-${Date.now().toString(36)}-${streamSeq}`;
}

/** Deterministic canonical JSON serialization for stable GET query cache keys & ETags. */
export function canonicalStringify(value: unknown): string {
  if (value === null || typeof value !== 'object') {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map(item => (item === undefined ? 'null' : canonicalStringify(item))).join(',')}]`;
  }
  const obj = value as Record<string, unknown>;
  const keys = Object.keys(obj)
    .filter(k => obj[k] !== undefined)
    .sort();
  const entries = keys.map(k => `${JSON.stringify(k)}:${canonicalStringify(obj[k])}`);
  return `{${entries.join(',')}}`;
}

const B64_ALPHABET = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';

/** UTF-8 safe URL-safe base64 encoder without padding (pure JS, zero Node Buffer dependency). */
export function toBase64Url(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let out = '';
  for (let i = 0; i < bytes.length; i += 3) {
    const b0 = bytes[i];
    const has1 = i + 1 < bytes.length;
    const has2 = i + 2 < bytes.length;
    const b1 = has1 ? bytes[i + 1] : 0;
    const b2 = has2 ? bytes[i + 2] : 0;
    const n = (b0 << 16) | (b1 << 8) | b2;
    out += B64_ALPHABET[(n >> 18) & 63];
    out += B64_ALPHABET[(n >> 12) & 63];
    if (has1) out += B64_ALPHABET[(n >> 6) & 63];
    if (has2) out += B64_ALPHABET[n & 63];
  }
  return out;
}

function utf8ByteLength(text: string): number {
  return new TextEncoder().encode(text).length;
}

function clampRemoteTimeout(timeoutMs: number | undefined, fallbackMs: number): number {
  const raw = typeof timeoutMs === 'number' && Number.isFinite(timeoutMs) ? timeoutMs : fallbackMs;
  return Math.max(MIN_REMOTE_TIMEOUT_MS, Math.min(Math.floor(raw), MAX_REMOTE_TIMEOUT_MS));
}

function isPlainEmptyObject(args: Record<string, unknown> | undefined | null): boolean {
  if (!args) return true;
  for (const key of Object.keys(args)) {
    if (args[key] !== undefined) return false;
  }
  return true;
}

export function buildBridgeQueryPath(op: string, args?: Record<string, unknown>): string {
  const base = `/bridge/query/${op}`;
  if (isPlainEmptyObject(args)) return base;
  const b64 = toBase64Url(canonicalStringify(args));
  return `${base}?args=${b64}`;
}

function unwrapBridgeEnvelope<Result>(raw: unknown, op: string): Result {
  if (!raw || typeof raw !== 'object') {
    throw new NovaBridgeError({
      code: 'bridge/output_drift',
      message: `远程接口 ${op} 返回了非对象信封`,
      retryable: false,
    });
  }
  const env = raw as RawBridgeRpcEnvelope;
  if (env.ok === true && 'result' in env) {
    return env.result as Result;
  }
  if (env.ok === false && isNovaErrorShape(env.error)) {
    throw new NovaBridgeError(env.error);
  }
  throw new NovaBridgeError({
    code: 'bridge/output_drift',
    message: `远程接口 ${op} 返回格式不符合 NOVA Bridge v2 契约`,
    retryable: false,
  });
}

function waitAbortable(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new NovaBridgeError({ code: 'bridge/cancelled', message: '操作已取消', retryable: false }));
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(new NovaBridgeError({ code: 'bridge/cancelled', message: '操作已取消', retryable: false }));
    };
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

function isTransientTransportError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  const e = err as { status?: unknown; name?: unknown };
  return e.status === 502 || e.status === 503 || e.status === 504 || err instanceof TypeError;
}

function mapRemoteHttpError(
  rawError: unknown,
  opts: {
    signal?: AbortSignal;
    background: boolean;
    timeoutMs: number;
    elapsedMs: number;
  },
): NovaBridgeError {
  if (rawError instanceof NovaBridgeError) return rawError;
  if (rawError && typeof rawError === 'object') {
    const errObj = rawError as {
      name?: unknown;
      status?: unknown;
      message?: unknown;
      syncRead?: unknown;
      payload?: { error?: unknown };
    };
    // 1. Always prefer structured NovaError payload over transport.js "[object Object]" message.
    if (errObj.payload && isNovaErrorShape(errObj.payload.error)) {
      return new NovaBridgeError(errObj.payload.error);
    }
    // 2. Explicit caller cancellation.
    if (opts.signal?.aborted) {
      return new NovaBridgeError({ code: 'bridge/cancelled', message: '操作已取消', retryable: false });
    }
    // 3. Distinguish background tab-switch abort from true deadline timeout.
    if (errObj.name === 'AbortError') {
      if (opts.background && errObj.syncRead === true && opts.elapsedMs < opts.timeoutMs * 0.85) {
        return new NovaBridgeError({
          code: 'bridge/cancelled',
          message: '后台读取因切换页面已取消',
          retryable: true,
        });
      }
      return new NovaBridgeError({
        code: 'bridge/timeout',
        message: '远程请求超时，请核查状态后再重试',
        retryable: true,
      });
    }
    // 4. Relay/network transient errors.
    if (isTransientTransportError(rawError)) {
      return new NovaBridgeError({
        code: 'bridge/timeout',
        message: typeof errObj.message === 'string' && errObj.message ? errObj.message : '远程服务暂时不可用',
        retryable: true,
      });
    }
  }
  return toNovaBridgeError(rawError);
}

function mapResyncReason(reason: string | undefined): BridgeResyncNotice['reason'] {
  switch (reason) {
    case 'epoch_changed':
    case 'cursor_ahead':
    case 'history_gap':
    case 'queue_overflow':
    case 'reconnected':
    case 'retry':
      return reason;
    default:
      return 'history_gap';
  }
}

export interface NovaLinkBridgeTransportOptions {
  readonly documentRef?: { readonly hidden?: boolean };
  readonly clock?: () => number;
}

export class NovaLinkBridgeTransport implements BridgeTransport {
  readonly surface = 'remote' as const;
  private readonly ctx: WorkloadContext;
  private readonly documentRef: { readonly hidden?: boolean };
  private readonly clock: () => number;
  private readonly subscribers = new Set<BridgeSubscriptionHandlers>();
  private unsubShellEvent: (() => void) | null = null;
  private unsubShellResync: (() => void) | null = null;
  private rpcSub: StreamSubscription | null = null;
  private rpcConnecting: Array<{ resolve: () => void; reject: (err: NovaBridgeError) => void }> = [];
  private readonly activeStreams = new Map<string, ActiveRemoteStream>();
  private closed = false;
  private currentState: BridgeConnectionState;

  constructor(ctx: WorkloadContext, options?: NovaLinkBridgeTransportOptions) {
    this.ctx = ctx;
    this.documentRef = options?.documentRef ?? (typeof document !== 'undefined' ? document : { hidden: false });
    this.clock = options?.clock ?? (() => Date.now());
    this.currentState = { kind: 'ready', epoch: '', features: {} };
  }

  private ensureShellSubscriptions(): void {
    if (this.unsubShellEvent || this.closed) return;
    const expectedWorkload = this.ctx.workload?.id || this.ctx.transport.workloadId || 'nova';

    this.unsubShellEvent = this.ctx.onEvent((evt: WorkloadEvent) => {
      if (!evt || typeof evt !== 'object') return;
      if (evt.workload && evt.workload !== expectedWorkload) return;
      const envelopes = this.normalizeShellEvent(evt);
      for (const env of envelopes) {
        for (const sub of this.subscribers) {
          try {
            sub.onEvent?.(env);
          } catch {
            // Isolate individual subscriber errors.
          }
        }
      }
    });

    this.unsubShellResync = this.ctx.onResync(async (info: ResyncInfo) => {
      const notice: BridgeResyncNotice = {
        epoch: String(info?.current_epoch || ''),
        seq: Number(info?.current_seq || 0),
        topics: ['*'],
        reason: mapResyncReason(info?.reason),
      };
      const tasks: Promise<unknown>[] = [];
      for (const sub of this.subscribers) {
        if (!sub.onResync) continue;
        tasks.push(Promise.resolve().then(() => sub.onResync!(notice)));
      }
      if (!tasks.length) return;
      const settled = await Promise.allSettled(tasks);
      const firstRejected = settled.find((r): r is PromiseRejectedResult => r.status === 'rejected');
      if (firstRejected) {
        throw firstRejected.reason;
      }
    });
  }

  private normalizeShellEvent(evt: WorkloadEvent): BridgeEventEnvelope[] {
    const epoch = String(evt.event_epoch || '');
    const seq = Number(evt.event_seq ?? evt.seq ?? 0);
    const data = evt.data && typeof evt.data === 'object' ? (evt.data as Record<string, unknown>) : {};
    const sid = typeof data.session_id === 'string' && data.session_id
      ? data.session_id
      : (typeof data.session === 'string' && data.session ? data.session : '');
    const rawTopic = typeof evt.topic === 'string' ? evt.topic : '';
    const rawEvent = typeof evt.event === 'string' ? evt.event : 'updated';

    // Runtime events invalidate both views: a run can finish without a separate session.changed.
    if (rawTopic === 'sessions' || rawEvent === 'session.changed' || rawEvent === 'session.runtime') {
      const out: BridgeEventEnvelope[] = [
        { epoch, seq, topic: 'sessions.list', event: rawEvent, payload: data },
      ];
      if (sid) {
        out.push({ epoch, seq, topic: `session.${sid}`, event: rawEvent, payload: data });
      }
      return out;
    }
    if (rawTopic === 'session') {
      const targetTopic = sid ? `session.${sid}` : 'session';
      return [{ epoch, seq, topic: targetTopic, event: rawEvent, payload: data }];
    }
    const bridgeTopic = typeof data.bridge_topic === 'string' && data.bridge_topic
      ? data.bridge_topic
      : (rawTopic || rawEvent.split('.')[0] || 'runtime');
    return [{ epoch, seq, topic: bridgeTopic, event: rawEvent, payload: data }];
  }

  /**
   * Read local/cloud cached snapshot for a cacheable Bridge query.
   * Respects NovaLink server's 320-char snapshot path cap (/n/:id/w/:w/snapshot?path=...).
   */
  async readQuerySnapshot<Result = unknown>(
    op: string,
    args: Record<string, unknown> = {},
    options?: { timeoutMs?: number; signal?: AbortSignal; preferCloud?: boolean },
  ): Promise<SnapshotEntry<Result> | null> {
    const apiPath = buildBridgeQueryPath(op, args);
    // NovaLink app.py:1179 rejects snapshot path > 320 chars (with /api prefix -> 316 chars without /api).
    const fullApiPathLen = apiPath.startsWith('/api/') ? apiPath.length : apiPath.length + 4;
    if (fullApiPathLen > MAX_SNAPSHOT_PATH_LEN) {
      return null;
    }
    const snap = await this.ctx.transport.readSnapshot<RawBridgeRpcEnvelope>(apiPath, options);
    if (!snap || !snap.data) return null;
    try {
      const unwrapped = unwrapBridgeEnvelope<Result>(snap.data, op);
      return { ...snap, data: unwrapped };
    } catch {
      return null;
    }
  }

  async call<Result = unknown>(
    op: string,
    args: Record<string, unknown>,
    options?: BridgeCallOptions,
  ): Promise<Result> {
    if (this.closed) {
      throw new NovaBridgeError({ code: 'bridge/transport_closed', message: '远程连接已关闭', retryable: false });
    }
    if (options?.signal?.aborted) {
      throw new NovaBridgeError({ code: 'bridge/cancelled', message: '操作已取消', retryable: false });
    }

    const meta = (BRIDGE_OPS as Record<string, { kind: string; timeoutMs: number }>)[op];
    const kind = meta?.kind ?? 'query';
    if (kind === 'stream') {
      throw new NovaBridgeError({
        code: 'bridge/invalid_args',
        message: `流式操作 ${op} 必须通过 stream() 调用`,
        retryable: false,
      });
    }

    const timeoutMs = clampRemoteTimeout(options?.timeoutMs, meta?.timeoutMs ?? 30_000);
    const payloadArgs = args ?? {};

    if (kind === 'query') {
      const apiPath = buildBridgeQueryPath(op, payloadArgs);
      const background = options?.background ?? true;

      if (apiPath.length <= MAX_GET_QUERY_PATH_LEN) {
        const started = this.clock();
        try {
          const raw = await this.ctx.transport.get<RawBridgeRpcEnvelope>(apiPath, {
            timeoutMs,
            signal: options?.signal,
            background,
            channelKey: `bridge:${op}`,
            channelLabel: op,
          });
          return unwrapBridgeEnvelope<Result>(raw, op);
        } catch (rawError) {
          throw mapRemoteHttpError(rawError, {
            signal: options?.signal,
            background,
            timeoutMs,
            elapsedMs: this.clock() - started,
          });
        }
      }

      // Long-args read fallback -> POST /bridge/query/<op> (backend always emits X-NovaLink-Invalidate: noop).
      const serialized = JSON.stringify(payloadArgs);
      if (utf8ByteLength(serialized) > MAX_POST_QUERY_BODY_BYTES) {
        throw new NovaBridgeError({
          code: 'bridge/invalid_args',
          message: '查询参数体积超过 1.5MB 上限',
          retryable: false,
        });
      }

      const deadline = this.clock() + timeoutMs;
      let lastError: NovaBridgeError | null = null;
      for (let attempt = 0; attempt < 2; attempt += 1) {
        const remaining = deadline - this.clock();
        if (remaining < MIN_REMOTE_TIMEOUT_MS && attempt > 0) break;
        const attemptTimeout = clampRemoteTimeout(remaining, timeoutMs);
        const attemptStart = this.clock();
        try {
          const raw = await this.ctx.transport.post<RawBridgeRpcEnvelope>(`/bridge/query/${op}`, payloadArgs, {
            timeoutMs: attemptTimeout,
            signal: options?.signal,
            background,
            channelKey: `bridge:${op}`,
            channelLabel: op,
          });
          return unwrapBridgeEnvelope<Result>(raw, op);
        } catch (rawError) {
          const mapped = mapRemoteHttpError(rawError, {
            signal: options?.signal,
            background,
            timeoutMs: attemptTimeout,
            elapsedMs: this.clock() - attemptStart,
          });
          lastError = mapped;
          const canRetry =
            attempt === 0 &&
            isTransientTransportError(rawError) &&
            !options?.signal?.aborted &&
            !this.documentRef.hidden &&
            deadline - this.clock() > POST_QUERY_RETRY_DELAY_MS + MIN_REMOTE_TIMEOUT_MS;
          if (!canRetry) {
            throw mapped;
          }
          await waitAbortable(POST_QUERY_RETRY_DELAY_MS, options?.signal);
        }
      }
      throw lastError ?? new NovaBridgeError({ code: 'bridge/internal', message: '查询失败', retryable: true });
    }

    // Mutation -> POST /bridge/call/<op> with standard Idempotency-Key header.
    const serialized = JSON.stringify(payloadArgs);
    if (utf8ByteLength(serialized) > MAX_POST_QUERY_BODY_BYTES) {
      throw new NovaBridgeError({
        code: 'bridge/invalid_args',
        message: '请求体超过 1.5MB 上限',
        retryable: false,
      });
    }
    const headers: Record<string, string> = {};
    if (options?.idempotencyKey) {
      if (options.idempotencyKey.length > 128) {
        throw new NovaBridgeError({
          code: 'bridge/invalid_args',
          message: 'Idempotency-Key 长度超过 128 字符上限',
          retryable: false,
        });
      }
      headers['Idempotency-Key'] = options.idempotencyKey;
    }

    const started = this.clock();
    try {
      const raw = await this.ctx.transport.post<RawBridgeRpcEnvelope>(`/bridge/call/${op}`, payloadArgs, {
        headers: Object.keys(headers).length ? headers : undefined,
        timeoutMs,
        signal: options?.signal,
        background: false,
        channelKey: `bridge:${op}`,
        channelLabel: op,
      });
      return unwrapBridgeEnvelope<Result>(raw, op);
    } catch (rawError) {
      throw mapRemoteHttpError(rawError, {
        signal: options?.signal,
        background: false,
        timeoutMs,
        elapsedMs: this.clock() - started,
      });
    }
  }

  private rejectAllStreams(reason: string): void {
    const err = new NovaBridgeError({
      code: 'bridge/transport_closed',
      message: reason,
      retryable: true,
    });
    const waiters = this.rpcConnecting.splice(0);
    for (const waiter of waiters) {
      waiter.reject(err);
    }
    const streams = [...this.activeStreams.values()];
    this.activeStreams.clear();
    for (const st of streams) {
      st.fail(err);
    }
  }

  private handleRpcWsMessage(raw: string | Blob | ArrayBuffer): void {
    if (typeof raw !== 'string') return;
    let frame: RawWsStreamFrame;
    try {
      frame = JSON.parse(raw) as RawWsStreamFrame;
    } catch {
      return;
    }
    if (!frame || typeof frame !== 'object' || frame.v !== 2 || typeof frame.id !== 'string') {
      return;
    }
    const stream = this.activeStreams.get(frame.id);
    if (!stream) return;
    if (frame.kind === 'stream_end') {
      this.activeStreams.delete(frame.id);
    }
    stream.push(frame);
  }

  private ensureRpcSocket(signal?: AbortSignal): Promise<StreamSubscription> {
    if (this.closed) {
      return Promise.reject(
        new NovaBridgeError({ code: 'bridge/transport_closed', message: '远程连接已关闭', retryable: false }),
      );
    }
    if (this.documentRef.hidden) {
      return Promise.reject(
        new NovaBridgeError({ code: 'bridge/cancelled', message: '页面处于后台，已暂停流式连接', retryable: true }),
      );
    }
    if (signal?.aborted) {
      return Promise.reject(
        new NovaBridgeError({ code: 'bridge/cancelled', message: '操作已取消', retryable: false }),
      );
    }
    if (this.rpcSub?.connected) {
      return Promise.resolve(this.rpcSub);
    }

    if (!this.rpcSub) {
      const sub = this.ctx.transport.openStream('/bridge-rpc', {
        share: false,
        channelKey: 'bridge:rpc-stream',
        onMessage: data => this.handleRpcWsMessage(data),
        onState: () => {
          // Readiness strictly relies on sub.connected, NEVER on localized text labels!
          if (this.rpcSub === sub && sub.connected) {
            const waiters = this.rpcConnecting.splice(0);
            for (const w of waiters) w.resolve();
          }
        },
        onDisconnect: () => {
          if (this.rpcSub === sub) {
            this.rpcSub = null;
          }
          // Stop futile reconnect loop and synchronously reject every waiter & active stream.
          try {
            sub.close();
          } catch {
            // Ignore close error.
          }
          this.rejectAllStreams('远程流式通道已断开');
        },
      });
      this.rpcSub = sub;
      sub.open('/bridge-rpc');
      if (sub.connected) {
        return Promise.resolve(sub);
      }
    }

    const activeSub = this.rpcSub!;
    return new Promise<StreamSubscription>((resolve, reject) => {
      let settled = false;
      const timer = setTimeout(() => {
        if (settled) return;
        settled = true;
        cleanup();
        reject(new NovaBridgeError({ code: 'bridge/timeout', message: '远程流式通道建连超时', retryable: true }));
      }, WS_CONNECT_TIMEOUT_MS);

      const onAbort = () => {
        if (settled) return;
        settled = true;
        cleanup();
        reject(new NovaBridgeError({ code: 'bridge/cancelled', message: '操作已取消', retryable: false }));
      };

      const waiter = {
        resolve: () => {
          if (settled) return;
          settled = true;
          cleanup();
          resolve(activeSub);
        },
        reject: (err: NovaBridgeError) => {
          if (settled) return;
          settled = true;
          cleanup();
          reject(err);
        },
      };

      const cleanup = () => {
        clearTimeout(timer);
        signal?.removeEventListener('abort', onAbort);
        const idx = this.rpcConnecting.indexOf(waiter);
        if (idx >= 0) this.rpcConnecting.splice(idx, 1);
      };

      signal?.addEventListener('abort', onAbort, { once: true });
      this.rpcConnecting.push(waiter);
      if (activeSub.connected) {
        waiter.resolve();
      }
    });
  }

  stream<Chunk = unknown, Final = unknown>(
    op: string,
    args: Record<string, unknown>,
    options?: BridgeCallOptions,
  ): AsyncIterable<Chunk, Final | undefined, void> {
    const self = this;
    const meta = (BRIDGE_OPS as Record<string, { kind: string; timeoutMs: number }>)[op];
    const timeoutMs = clampRemoteTimeout(options?.timeoutMs, meta?.timeoutMs ?? 90_000);

    return {
      [Symbol.asyncIterator](): AsyncIterator<Chunk, Final | undefined, void> {
        const id = nextStreamId();
        const queue: RawWsStreamFrame[] = [];
        let wake: (() => void) | null = null;
        let ended = false;
        let streamError: NovaBridgeError | null = null;
        let finalResult: Final | undefined;
        let started = false;
        let subRef: StreamSubscription | null = null;

        const notify = () => {
          const fn = wake;
          wake = null;
          fn?.();
        };

        const sendCancel = (reason: string) => {
          self.activeStreams.delete(id);
          if (subRef?.connected) {
            try {
              subRef.send(JSON.stringify({ v: 2, kind: 'stream_cancel', id, reason }));
            } catch {
              // Ignore send error during teardown.
            }
          }
        };

        const onAbort = () => {
          if (!ended) {
            ended = true;
            streamError = new NovaBridgeError({ code: 'bridge/cancelled', message: '操作已取消', retryable: false });
            sendCancel('user_aborted');
            notify();
          }
        };

        const start = () => {
          if (started) return;
          started = true;
          if (self.documentRef.hidden) {
            ended = true;
            streamError = new NovaBridgeError({
              code: 'bridge/cancelled',
              message: '页面处于后台，已暂停流式连接',
              retryable: true,
            });
            return;
          }
          if (options?.signal?.aborted) {
            ended = true;
            streamError = new NovaBridgeError({ code: 'bridge/cancelled', message: '操作已取消', retryable: false });
            return;
          }

          const openFrame = JSON.stringify({
            v: 2,
            kind: 'stream_open',
            id,
            op,
            args: args ?? {},
            timeout_ms: timeoutMs,
          });
          if (openFrame.length > MAX_WS_UPSTREAM_FRAME_CHARS) {
            ended = true;
            streamError = new NovaBridgeError({
              code: 'bridge/invalid_args',
              message: '流式请求帧超过 60,000 字符上限',
              retryable: false,
            });
            return;
          }

          options?.signal?.addEventListener('abort', onAbort, { once: true });

          self.activeStreams.set(id, {
            id,
            push(frame) {
              if (ended) return;
              if (frame.kind === 'stream_end') {
                ended = true;
                if (frame.ok) {
                  finalResult = frame.result as Final;
                } else {
                  streamError = toNovaBridgeError(frame.error);
                }
                options?.signal?.removeEventListener('abort', onAbort);
              } else {
                queue.push(frame);
              }
              notify();
            },
            fail(err) {
              if (ended) return;
              ended = true;
              streamError = err;
              options?.signal?.removeEventListener('abort', onAbort);
              notify();
            },
          });

          void self
            .ensureRpcSocket(options?.signal)
            .then(sub => {
              if (ended) return;
              subRef = sub;
              if (!sub.connected) {
                throw new NovaBridgeError({
                  code: 'bridge/transport_closed',
                  message: '远程流式通道未连接',
                  retryable: true,
                });
              }
              sub.send(openFrame);
            })
            .catch(err => {
              self.activeStreams.delete(id);
              if (!ended) {
                ended = true;
                streamError = toNovaBridgeError(err);
                options?.signal?.removeEventListener('abort', onAbort);
                notify();
              }
            });
        };

        return {
          async next(): Promise<IteratorResult<Chunk, Final | undefined>> {
            start();
            while (queue.length === 0 && !ended) {
              await new Promise<void>(resolve => {
                wake = resolve;
              });
            }
            if (queue.length > 0) {
              const frame = queue.shift()!;
              return { value: frame.data as Chunk, done: false };
            }
            if (streamError) {
              throw streamError;
            }
            return { value: finalResult, done: true };
          },
          async return(): Promise<IteratorResult<Chunk, Final | undefined>> {
            if (!ended) {
              ended = true;
              options?.signal?.removeEventListener('abort', onAbort);
              sendCancel('consumer_closed');
              notify();
            }
            return { value: undefined, done: true };
          },
        };
      },
    };
  }

  subscribe(handlers: BridgeSubscriptionHandlers): () => void {
    this.ensureShellSubscriptions();
    this.subscribers.add(handlers);
    try {
      handlers.onStateChange?.(this.currentState);
    } catch {
      // Isolate callback error.
    }
    return () => {
      this.subscribers.delete(handlers);
    };
  }

  async close(): Promise<void> {
    if (this.closed) return;
    this.closed = true;
    this.currentState = { kind: 'closed', fatal: false, reason: 'closed' };
    try {
      this.unsubShellEvent?.();
    } catch {
      // Ignore unsubscribe error.
    }
    this.unsubShellEvent = null;
    try {
      this.unsubShellResync?.();
    } catch {
      // Ignore unsubscribe error.
    }
    this.unsubShellResync = null;

    const sub = this.rpcSub;
    this.rpcSub = null;
    if (sub) {
      try {
        sub.close();
      } catch {
        // Ignore close error.
      }
    }
    this.rejectAllStreams('远程连接已关闭');
    for (const listener of this.subscribers) {
      try {
        listener.onStateChange?.(this.currentState);
      } catch {
        // Ignore callback error.
      }
    }
    this.subscribers.clear();
  }
}
