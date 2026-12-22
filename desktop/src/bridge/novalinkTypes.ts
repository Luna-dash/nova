/** Standalone TypeScript mirror of @novalink/client types.d.ts (verified against NovaLink in tests). */

export interface DirectRouteSpec {
  kind: 'lan' | 'tailscale';
  url: string;
  public_key?: string;
}

export interface WorkloadSpec {
  id: string;
  title: string;
  kind: string;
  ui_package?: string;
  ui_entry?: string;
  capabilities: string[];
  blob_prefixes?: string[];
  default?: boolean;
}

export interface HostManifest {
  schema: number;
  host_kind: string;
  host_version: string;
  transport_features: string[];
  workloads: WorkloadSpec[];
  direct_routes: DirectRouteSpec[];
}

export interface RequestOptions {
  method?: string;
  headers?: Record<string, string>;
  body?: BodyInit | Record<string, unknown> | null;
  responseType?: 'auto' | 'json' | 'text' | 'blob' | 'arraybuffer' | 'raw';
  signal?: AbortSignal;
  timeoutMs?: number;
  background?: boolean;
  channelKey?: string;
  channelLabel?: string;
  cacheKey?: string;
  retryDelayMs?: number;
  noDedupe?: boolean;
}

export interface SnapshotEntry<T = unknown> {
  data: T;
  etag?: string | null;
  at: number;
  source?: 'local' | 'cloud';
}

export interface StreamHandlers {
  mode?: 'snapshot' | 'ordered_log';
  share?: boolean;
  getCursor?: () => number;
  getEpoch?: () => string;
  isEnabled?: () => boolean;
  onMessage: (data: string | Blob | ArrayBuffer) => void;
  onState?: (state: string) => void;
  onDisconnect?: () => void;
  channelKey?: string;
}

export interface StreamSubscription {
  readonly connected: boolean;
  open(subpath?: string): void;
  send(text: string): void;
  sendBinary(data: Blob | ArrayBuffer | ArrayBufferView): void;
  probe(timeoutMs?: number): void;
  close(): void;
}

export interface SseEvent {
  event: string;
  data: string;
  id?: string;
}

export interface SseHandlers {
  headers?: Record<string, string>;
  signal?: AbortSignal;
  isEnabled?: () => boolean;
  channelKey?: string;
  channelLabel?: string;
  onOpen?: () => void;
  onEvent: (evt: SseEvent) => void;
  onError?: (err: unknown) => void;
}

export interface SseSubscription {
  readonly active: boolean;
  close(): void;
}

export interface UploadProgress {
  loaded: number;
  total: number;
  offset: number;
  uploadId?: string;
}

export interface ResumableUploadOptions {
  mode?: 'auto' | 'multipart' | 'chunked';
  endpoint?: string;
  chunkedBase?: string;
  fieldName?: string;
  filename?: string;
  chunkThreshold?: number;
  signal?: AbortSignal;
  resumeUploadId?: string;
  channelLabel?: string;
  onProgress?: (progress: UploadProgress) => void;
}

export interface StagedUploadResult {
  upload_id: string;
  name: string;
  size: number;
  expires_at?: number;
}

export interface WorkloadTransport {
  readonly nodeId: string;
  readonly workloadId: string;
  readonly manifest: HostManifest | null;
  readonly workload: WorkloadSpec | null;
  assetUrl(subpath: string): string;
  peekCache<T = unknown>(path: string): SnapshotEntry<T> | null;
  readSnapshot<T = unknown>(
    path: string,
    options?: { timeoutMs?: number; signal?: AbortSignal; preferCloud?: boolean },
  ): Promise<SnapshotEntry<T> | null>;
  invalidateCache(pathOrPrefix?: string): void;
  request<T = unknown>(path: string, options?: RequestOptions): Promise<T>;
  get<T = unknown>(path: string, options?: Omit<RequestOptions, 'method' | 'body'>): Promise<T>;
  post<T = unknown>(path: string, body?: unknown, options?: Omit<RequestOptions, 'method' | 'body'>): Promise<T>;
  put<T = unknown>(path: string, body?: unknown, options?: Omit<RequestOptions, 'method' | 'body'>): Promise<T>;
  patch<T = unknown>(path: string, body?: unknown, options?: Omit<RequestOptions, 'method' | 'body'>): Promise<T>;
  del<T = unknown>(path: string, options?: Omit<RequestOptions, 'method'>): Promise<T>;
  openStream(subpath: string, handlers: StreamHandlers): StreamSubscription;
  openSSE(subpath: string, handlers: SseHandlers): SseSubscription;
  createOrderedLogConsumer?<
    T extends { seq: number; epoch?: string } = { seq: number; epoch?: string; [k: string]: unknown },
  >(options: {
    fetchSnapshot: (opts: {
      after: number;
      epoch: string;
      signal?: AbortSignal;
      reason?: unknown;
    }) => Promise<{ entries?: T[]; latest_seq?: number; epoch?: string }>;
    onUpdate?: (entries: T[], meta: { epoch: string; cursor: number; recovering: boolean }) => void;
    onError?: (err: unknown) => void;
    maxEntries?: number;
    maxPending?: number;
  }): {
    readonly cursor: number;
    readonly epoch: string;
    readonly entries: T[];
    readonly recovering: boolean;
    reset(): void;
    recover(reasonInfo?: unknown): Promise<void>;
    handleMessage(msg: unknown): void;
    dispose(): void;
  };
  uploadResumable(file: File | Blob, options?: ResumableUploadOptions): Promise<StagedUploadResult>;
  abortBackgroundReads(): void;
}

export interface ConfirmOptions {
  title: string;
  message: string;
  confirmLabel?: string;
  danger?: boolean;
}

export interface ResyncInfo {
  reason: 'epoch_changed' | 'cursor_ahead' | 'history_gap' | 'queue_overflow' | string;
  requested_epoch: string | null;
  requested_seq: number | null;
  current_epoch: string;
  current_seq: number;
  oldest_seq: number | null;
}

export interface WorkloadEvent {
  event: string;
  topic?: string;
  workload?: string;
  seq?: number;
  event_seq?: number;
  event_epoch?: string;
  data?: unknown;
}

export interface WorkloadContext {
  nodeId: string;
  workload: WorkloadSpec;
  manifest: HostManifest;
  transport: WorkloadTransport;
  onEvent(handler: (evt: WorkloadEvent) => void): () => void;
  onResync(handler: (info: ResyncInfo) => void | Promise<void>): () => void;
  shell: {
    notify(message: unknown): void;
    confirm(opts: ConfirmOptions): Promise<boolean>;
    navigateWorkload(workloadId: string): void;
    getTheme(): 'light' | 'dark';
    onThemeChange(cb: (theme: 'light' | 'dark') => void): () => void;
  };
}

export interface WorkloadPlugin {
  mount(container: HTMLElement, ctx: WorkloadContext): void | (() => void) | Promise<void | (() => void)>;
}
