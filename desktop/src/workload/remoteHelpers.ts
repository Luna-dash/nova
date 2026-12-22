/** Pure display, storage, and formatting helpers for NovaRemoteWorkload. */

export interface ProjectCatalogItem {
  id: string;
  label: string;
}

export interface RemoteModelOption {
  id: string;
  model_id?: string;
  reasoning?: { options?: string[]; default?: string } | null;
}

export function renderMessageText(content: unknown): string {
  if (typeof content === 'string') return content;
  if (Array.isArray(content)) {
    return content
      .map(part => {
        if (typeof part === 'string') return part;
        if (part && typeof part === 'object') {
          const obj = part as Record<string, unknown>;
          if (typeof obj.text === 'string') return obj.text;
          if (typeof obj.content === 'string') return obj.content;
        }
        return '';
      })
      .filter(Boolean)
      .join('\n');
  }
  if (content && typeof content === 'object') {
    const obj = content as Record<string, unknown>;
    if (typeof obj.text === 'string') return obj.text;
    if (typeof obj.content === 'string') return obj.content;
  }
  return '';
}

export function stripSummaryTags(text: string): string {
  return text.replace(/<summary[^>]*>[\s\S]*?<\/summary>/gi, '').trim();
}

export function makeIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `nl-${Date.now().toString(36)}-${Math.random().toString(16).slice(2, 10)}`;
}

function starStorageKey(nodeId: string): string {
  return `nova:remote:stars:v1:${nodeId || 'default'}`;
}

export function readStars(nodeId: string): Set<string> {
  try {
    const raw = localStorage.getItem(starStorageKey(nodeId));
    if (!raw) return new Set();
    const arr = JSON.parse(raw);
    return Array.isArray(arr) ? new Set(arr.filter((x): x is string => typeof x === 'string')) : new Set();
  } catch {
    return new Set();
  }
}

export function writeStars(nodeId: string, stars: Set<string>): void {
  try {
    localStorage.setItem(starStorageKey(nodeId), JSON.stringify([...stars]));
  } catch {
    // Ignore storage quota errors.
  }
}

export function callStateLabel(state: string): string {
  if (state === 'succeeded') return '完成';
  if (state === 'failed') return '失败';
  if (state === 'unknown') return '待核查';
  if (state === 'cancelled') return '已中断';
  if (state === 'dispatch_intent') return '执行中';
  return '准备中';
}
