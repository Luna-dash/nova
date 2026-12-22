/** Transport-agnostic NOVA Bridge v2 SPI and structured NovaBridgeError. */

export type BridgeSurface = 'desktop' | 'remote' | 'memory';

export interface NovaErrorPayload {
  readonly code: string;
  readonly message: string;
  readonly retryable: boolean;
  readonly details?: Readonly<Record<string, unknown>>;
  readonly field_errors?: Readonly<Record<string, string>>;
}

export class NovaBridgeError extends Error {
  readonly code: string;
  readonly retryable: boolean;
  readonly details?: Readonly<Record<string, unknown>>;
  readonly fieldErrors?: Readonly<Record<string, string>>;
  readonly isNovaBridgeError = true as const;

  constructor(payload: NovaErrorPayload) {
    super(payload.message || payload.code || '操作失败');
    this.name = 'NovaBridgeError';
    this.code = payload.code || 'bridge/internal';
    this.retryable = Boolean(payload.retryable);
    this.details = payload.details;
    this.fieldErrors = payload.field_errors;
  }
}

export function isNovaErrorShape(value: unknown): value is NovaErrorPayload {
  if (!value || typeof value !== 'object') return false;
  const obj = value as Record<string, unknown>;
  return typeof obj.code === 'string' && typeof obj.message === 'string' && typeof obj.retryable === 'boolean';
}

export function isNovaBridgeError(error: unknown): error is NovaBridgeError {
  return (
    error instanceof NovaBridgeError ||
    Boolean(
      error &&
      typeof error === 'object' &&
      (error as { isNovaBridgeError?: unknown }).isNovaBridgeError === true &&
      typeof (error as { code?: unknown }).code === 'string',
    )
  );
}

export function toNovaBridgeError(error: unknown, fallbackCode = 'bridge/internal'): NovaBridgeError {
  if (isNovaBridgeError(error)) return error;
  if (isNovaErrorShape(error)) return new NovaBridgeError(error);
  if (error instanceof Error) {
    const msg = error.message || String(error);
    if (msg.startsWith('bridge_closed:')) {
      return new NovaBridgeError({ code: 'bridge/transport_closed', message: msg, retryable: false });
    }
    return new NovaBridgeError({ code: fallbackCode, message: msg, retryable: false });
  }
  const msg = typeof error === 'string' ? error : String(error ?? '操作失败');
  if (msg.startsWith('bridge_closed:')) {
    return new NovaBridgeError({ code: 'bridge/transport_closed', message: msg, retryable: false });
  }
  return new NovaBridgeError({ code: fallbackCode, message: msg, retryable: false });
}

export interface BridgeCallOptions {
  readonly timeoutMs?: number;
  readonly signal?: AbortSignal;
  readonly idempotencyKey?: string;
  readonly background?: boolean;
}

export interface BridgeEventEnvelope {
  readonly epoch: string;
  readonly seq: number;
  readonly topic: string;
  readonly event: string;
  readonly payload: unknown;
}

export interface BridgeResyncNotice {
  readonly epoch: string;
  readonly seq: number;
  readonly topics: readonly string[];
  readonly reason: 'epoch_changed' | 'cursor_ahead' | 'history_gap' | 'queue_overflow' | 'reconnected' | 'retry';
}

export type BridgeConnectionState =
  | { readonly kind: 'connecting' }
  | { readonly kind: 'ready'; readonly epoch: string; readonly features: Record<string, boolean> }
  | { readonly kind: 'reconnecting'; readonly attempt: number; readonly error?: string }
  | { readonly kind: 'closed'; readonly fatal: boolean; readonly reason: string };

export interface BridgeSubscriptionHandlers {
  readonly onEvent?: (evt: BridgeEventEnvelope) => void;
  readonly onResync?: (notice: BridgeResyncNotice) => void | Promise<void>;
  readonly onStateChange?: (state: BridgeConnectionState) => void;
}

export interface BridgeTransport {
  readonly surface: BridgeSurface;
  call<Result = unknown>(
    op: string,
    args: Record<string, unknown>,
    options?: BridgeCallOptions,
  ): Promise<Result>;
  stream<Chunk = unknown, Final = unknown>(
    op: string,
    args: Record<string, unknown>,
    options?: BridgeCallOptions,
  ): AsyncIterable<Chunk, Final | undefined, void>;
  subscribe(handlers: BridgeSubscriptionHandlers): () => void;
  close(): Promise<void>;
}
