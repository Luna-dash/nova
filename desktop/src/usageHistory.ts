/** Local-calendar buckets; cache rate is weighted by reported input, never request averages. */
export type Granularity = '2h' | 'day' | 'week';
export interface UsageCounts {
 prompt_tokens: number; completion_tokens: number; total_tokens: number; reported_steps: number;
 cached_tokens: number; cache_input_tokens: number; cache_reported_steps: number;
}
export interface UsageSample extends UsageCounts { run: string; date: string; estimated_cost?: number; cost_currency?: string }
export interface UsageBucket extends UsageCounts { time: number; label: string }
export const localDay = (date: Date) => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
export function cacheRate(value: Pick<UsageCounts, 'cache_input_tokens' | 'cached_tokens'>): number | null {
 return value.cache_input_tokens > 0 ? value.cached_tokens / value.cache_input_tokens : null;
}
export const emptyCounts = (): UsageCounts => ({ prompt_tokens: 0, completion_tokens: 0, total_tokens: 0, reported_steps: 0, cached_tokens: 0, cache_input_tokens: 0, cache_reported_steps: 0 });
export function sumUsage(samples: UsageCounts[]): UsageCounts {
 const total = emptyCounts();
 for (const sample of samples) for (const key of Object.keys(total) as (keyof UsageCounts)[]) total[key] += sample[key] ?? 0;
 return total;
}
export function inRange(date: string, from: string, to: string): boolean {
 const parsed = new Date(date);
 if (!Number.isFinite(+parsed)) return false;
 const day = localDay(parsed);
 return day >= from && day <= to;
}
function bucketDate(date: Date, grain: Granularity): Date {
 const value = new Date(date);
 value.setMinutes(0, 0, 0);
 value.setHours(grain === '2h' ? Math.floor(value.getHours() / 2) * 2 : 0);
 if (grain === 'week') value.setDate(value.getDate() - (value.getDay() + 6) % 7);
 return value;
}
function nextBucket(time: number, grain: Granularity): number {
 const date = new Date(time);
 if (grain === '2h') date.setHours(date.getHours() + 2);
 else date.setDate(date.getDate() + (grain === 'week' ? 7 : 1));
 return +date;
}
export function bucketUsage(samples: UsageSample[], grain: Granularity): UsageBucket[] {
 const groups = new Map<number, UsageCounts[]>();
 for (const sample of samples) {
  const date = new Date(sample.date);
  if (!Number.isFinite(+date)) continue;
  const key = +bucketDate(date, grain);
  const group = groups.get(key) ?? [];
  group.push(sample); groups.set(key, group);
 }
 const times = [...groups.keys()].sort((a, b) => a - b);
 if (!times.length) return [];
 // Include idle buckets so unknown cache coverage breaks the line instead of implying hits.
 const result: UsageBucket[] = [];
 for (let time = times[0]; time <= times[times.length - 1]; time = nextBucket(time, grain)) {
  const date = new Date(time);
  result.push({ time, label: `${localDay(date)}${grain === '2h' ? ` ${String(date.getHours()).padStart(2, '0')}:00` : grain === 'week' ? ' 周' : ''}`, ...sumUsage(groups.get(time) ?? []) });
 }
 return result;
}
