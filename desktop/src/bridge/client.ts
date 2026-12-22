/** Strongly-typed, transport-agnostic NOVA Bridge Client SDK. */
import {
  BRIDGE_OPS,
  BRIDGE_REQUIRED_OUTPUT_KEYS,
  type BridgeOpName,
  type BridgeOperations,
} from '../generated/bridgeContract';
import {
  NovaBridgeError,
  type BridgeCallOptions,
  type BridgeSubscriptionHandlers,
  type BridgeTransport,
} from './transport';

type UnaryOpName = {
  [K in BridgeOpName]: BridgeOperations[K]['kind'] extends 'stream' ? never : K;
}[BridgeOpName];

type StreamOpName = {
  [K in BridgeOpName]: BridgeOperations[K]['kind'] extends 'stream' ? K : never;
}[BridgeOpName];

export interface NovaClientOptions {
  /** Validate top-level required output keys against generated contract (default true). */
  readonly validateOutput?: boolean;
}

function assertOutputKeys(op: string, result: unknown): void {
  const required = BRIDGE_REQUIRED_OUTPUT_KEYS[op];
  if (!required || required.length === 0) return;
  if (!result || typeof result !== 'object' || Array.isArray(result)) {
    throw new NovaBridgeError({
      code: 'bridge/output_drift',
      message: `接口 ${op} 返回值不是对象，请检查前后端版本同步`,
      retryable: false,
      details: { op },
    });
  }
  const record = result as Record<string, unknown>;
  const missing = required.filter(key => !(key in record));
  if (missing.length > 0) {
    throw new NovaBridgeError({
      code: 'bridge/output_drift',
      message: `接口 ${op} 缺少契约字段：${missing.join(', ')}`,
      retryable: false,
      details: { op, missing },
    });
  }
}

export interface NovaClient {
  readonly transport: BridgeTransport;
  call<K extends UnaryOpName>(
    op: K,
    args: BridgeOperations[K]['input'],
    options?: BridgeCallOptions,
  ): Promise<BridgeOperations[K]['output']>;
  stream<K extends StreamOpName>(
    op: K,
    args: BridgeOperations[K]['input'],
    options?: BridgeCallOptions,
  ): AsyncIterable<
    BridgeOperations[K] extends { readonly chunk: infer C } ? C : unknown,
    BridgeOperations[K]['output'] | undefined,
    void
  >;
  subscribe(handlers: BridgeSubscriptionHandlers): () => void;
  close(): Promise<void>;
}

export function createNovaClient(
  transport: BridgeTransport,
  options: NovaClientOptions = {},
): NovaClient {
  const validateOutput = options.validateOutput ?? true;

  return {
    transport,
    async call<K extends UnaryOpName>(
      op: K,
      args: BridgeOperations[K]['input'],
      callOptions?: BridgeCallOptions,
    ): Promise<BridgeOperations[K]['output']> {
      const meta = BRIDGE_OPS[op];
      const merged: BridgeCallOptions = {
        ...callOptions,
        timeoutMs: callOptions?.timeoutMs ?? meta?.timeoutMs,
      };
      const result = await transport.call<BridgeOperations[K]['output']>(
        op,
        (args ?? {}) as Record<string, unknown>,
        merged,
      );
      if (validateOutput) {
        assertOutputKeys(op, result);
      }
      return result;
    },

    stream<K extends StreamOpName>(
      op: K,
      args: BridgeOperations[K]['input'],
      callOptions?: BridgeCallOptions,
    ): AsyncIterable<
      BridgeOperations[K] extends { readonly chunk: infer C } ? C : unknown,
      BridgeOperations[K]['output'] | undefined,
      void
    > {
      const meta = BRIDGE_OPS[op];
      const merged: BridgeCallOptions = {
        ...callOptions,
        timeoutMs: callOptions?.timeoutMs ?? meta?.timeoutMs,
      };
      return transport.stream(
        op,
        (args ?? {}) as Record<string, unknown>,
        merged,
      ) as AsyncIterable<
        BridgeOperations[K] extends { readonly chunk: infer C } ? C : unknown,
        BridgeOperations[K]['output'] | undefined,
        void
      >;
    },

    subscribe(handlers: BridgeSubscriptionHandlers): () => void {
      return transport.subscribe(handlers);
    },

    close(): Promise<void> {
      return transport.close();
    },
  };
}
