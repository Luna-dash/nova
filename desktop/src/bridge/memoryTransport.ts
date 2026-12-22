/** In-memory BridgeTransport for zero-Tauri full-chain frontend & contract tests. */
import {
  NovaBridgeError,
  toNovaBridgeError,
  type BridgeCallOptions,
  type BridgeConnectionState,
  type BridgeEventEnvelope,
  type BridgeResyncNotice,
  type BridgeSubscriptionHandlers,
  type BridgeTransport,
} from './transport';

export type MemoryUnaryHandler = (
  args: Record<string, unknown>,
  options: BridgeCallOptions,
) => Promise<unknown> | unknown;

export type MemoryStreamHandler = (
  args: Record<string, unknown>,
  options: BridgeCallOptions,
) => AsyncIterable<unknown, unknown, void>;

export class MemoryTransport implements BridgeTransport {
  readonly surface = 'memory' as const;
  readonly calls: { op: string; args: Record<string, unknown>; options: BridgeCallOptions }[] = [];
  private unaryHandlers = new Map<string, MemoryUnaryHandler>();
  private streamHandlers = new Map<string, MemoryStreamHandler>();
  private subscribers = new Set<BridgeSubscriptionHandlers>();
  private epoch = 'mem-epoch';
  private seq = 0;
  private state: BridgeConnectionState = { kind: 'ready', epoch: 'mem-epoch', features: {} };

  onCall(op: string, handler: MemoryUnaryHandler): this {
    this.unaryHandlers.set(op, handler);
    return this;
  }

  onStream(op: string, handler: MemoryStreamHandler): this {
    this.streamHandlers.set(op, handler);
    return this;
  }

  emitEvent(topic: string, event: string, payload: unknown): BridgeEventEnvelope {
    this.seq += 1;
    const envelope: BridgeEventEnvelope = {
      epoch: this.epoch,
      seq: this.seq,
      topic,
      event,
      payload,
    };
    for (const sub of this.subscribers) {
      sub.onEvent?.(envelope);
    }
    return envelope;
  }

  async emitResync(
    topics: readonly string[] = ['*'],
    reason: BridgeResyncNotice['reason'] = 'history_gap',
  ): Promise<void> {
    const notice: BridgeResyncNotice = { epoch: this.epoch, seq: this.seq, topics, reason };
    const results = await Promise.allSettled(
      [...this.subscribers].map(sub => Promise.resolve(sub.onResync?.(notice))),
    );
    const rejected = results.find((r): r is PromiseRejectedResult => r.status === 'rejected');
    if (rejected) throw rejected.reason;
  }

  setState(next: BridgeConnectionState): void {
    this.state = next;
    for (const sub of this.subscribers) {
      sub.onStateChange?.(next);
    }
  }

  async call<Result = unknown>(
    op: string,
    args: Record<string, unknown>,
    options: BridgeCallOptions = {},
  ): Promise<Result> {
    this.calls.push({ op, args, options });
    if (options.signal?.aborted) {
      throw new NovaBridgeError({ code: 'bridge/cancelled', message: '操作已取消', retryable: false });
    }
    const handler = this.unaryHandlers.get(op);
    if (!handler) {
      throw new NovaBridgeError({ code: 'bridge/unknown_op', message: `未知操作：${op}`, retryable: false });
    }
    try {
      return (await handler(args, options)) as Result;
    } catch (error) {
      throw toNovaBridgeError(error);
    }
  }

  stream<Chunk = unknown, Final = unknown>(
    op: string,
    args: Record<string, unknown>,
    options: BridgeCallOptions = {},
  ): AsyncIterable<Chunk, Final | undefined, void> {
    this.calls.push({ op, args, options });
    const handler = this.streamHandlers.get(op);
    if (!handler) {
      return {
        [Symbol.asyncIterator]() {
          return {
            async next() {
              throw new NovaBridgeError({ code: 'bridge/unknown_op', message: `未知流式操作：${op}`, retryable: false });
            },
          };
        },
      };
    }
    return handler(args, options) as AsyncIterable<Chunk, Final | undefined, void>;
  }

  subscribe(handlers: BridgeSubscriptionHandlers): () => void {
    this.subscribers.add(handlers);
    handlers.onStateChange?.(this.state);
    return () => {
      this.subscribers.delete(handlers);
    };
  }

  async close(): Promise<void> {
    this.setState({ kind: 'closed', fatal: false, reason: 'closed' });
    this.subscribers.clear();
  }
}
