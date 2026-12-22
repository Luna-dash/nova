/** Kiki hover/focus presentation; see LICENSE-KIKI. */
import { memo, useSyncExternalStore } from 'react';

function clock(intervalMs: number) {
  let current = Date.now();
  let timer: ReturnType<typeof setInterval> | undefined;
  const listeners = new Set<() => void>();
  return {
    subscribe(listener: () => void): () => void {
      listeners.add(listener);
      if (timer === undefined) {
        current = Date.now();
        timer = setInterval(() => {
          current = Date.now();
          for (const active of listeners) active();
        }, intervalMs);
      }
      return () => {
        listeners.delete(listener);
        if (listeners.size === 0 && timer !== undefined) {
          clearInterval(timer);
          timer = undefined;
        }
      };
    },
    getSnapshot: () => current,
  };
}

const seconds = clock(1_000);
const minutes = clock(60_000);
const secondsSubscribe = (listener: () => void): (() => void) => seconds.subscribe(listener);
const secondsSnapshot = (): number => seconds.getSnapshot();
const minutesSubscribe = (listener: () => void): (() => void) => minutes.subscribe(listener);
const minutesSnapshot = (): number => minutes.getSnapshot();

const FULL_TIME_CACHE_LIMIT = 4096;
const fullTimeCache = new Map<string, string>();
const zhDateFormatter = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
});

function formatFullTime(at: string, parsedMs: number): string {
  const cached = fullTimeCache.get(at);
  if (cached !== undefined) return cached;
  const formatted = zhDateFormatter.format(parsedMs);
  if (fullTimeCache.size >= FULL_TIME_CACHE_LIMIT) {
    fullTimeCache.clear();
  }
  fullTimeCache.set(at, formatted);
  return formatted;
}

function RelativeTime({parsedMs}: {parsedMs: number}) {
 const recent = Date.now() - parsedMs < 60_000;
 const now = useSyncExternalStore(
  recent ? secondsSubscribe : minutesSubscribe,
  recent ? secondsSnapshot : minutesSnapshot,
  recent ? secondsSnapshot : minutesSnapshot,
 );
 const secondsAgo = Math.max(0, Math.floor((now - parsedMs) / 1000));
 const label = secondsAgo < 60 ? '刚刚'
  : secondsAgo < 3600 ? `${Math.floor(secondsAgo / 60)} 分钟前`
  : secondsAgo < 86400 ? `${Math.floor(secondsAgo / 3600)} 小时前`
  : `${Math.floor(secondsAgo / 86400)} 天前`;
 return <>{label}</>;
}

export const MessageTime = memo(function MessageTime({at}: {at?: string | null}) {
 if (!at) return null;
 const parsedMs = Date.parse(at);
 if (!Number.isFinite(parsedMs)) return null;
 const full = formatFullTime(at, parsedMs);
 return <time dateTime={at} title={full} aria-label={full} className="inline-block shrink-0 text-[12px] leading-5 text-ink-faint tabular-nums opacity-0 transition-opacity duration-[var(--kiki-motion-quick)] motion-reduce:transition-none group-hover/msg:opacity-100 group-focus-within/msg:opacity-100 [@media(hover:none)]:opacity-100"><RelativeTime parsedMs={parsedMs}/> · {full}</time>;
});
