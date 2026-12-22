import { useState } from 'react';
import type { UsageBucket } from '../../usageHistory';
import { cacheRate } from '../../usageHistory';
const fmt = (n: number) => n.toLocaleString();
const compact = (n: number) => Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 }).format(n);
export function UsageChart({ buckets }: { buckets: UsageBucket[] }) {
 const [hover, setHover] = useState<number | null>(null);
 const width = Math.max(660, buckets.length * 24 + 112), left = 60, right = width - 54, top = 24, bottom = 212;
 const step = (right - left) / Math.max(1, buckets.length);
 const max = Math.max(1, ...buckets.map(b => b.prompt_tokens + b.completion_tokens));
 const x = (i: number) => left + step * (i + .5);
 const y = (n: number) => bottom - n / max * (bottom - top);
 let previous = false;
 const path = buckets.map((b, i) => {
  const rate = cacheRate(b);
  if (rate === null) { previous = false; return ''; }
  const point = `${previous ? 'L' : 'M'}${x(i)},${bottom - rate * (bottom - top)}`;
  previous = true; return point;
 }).join(' ');
 const selected = hover === null ? null : buckets[hover];
 return <div>
  <div className="overflow-x-auto rounded-[10px] border border-hairline bg-well/35 shadow-[var(--shadow-well)]" data-usage-chart>
   <svg role="img" aria-label="输入输出 Token 与缓存命中率双坐标趋势" viewBox={`0 0 ${width} 252`} style={{ width: '100%', minWidth: width, height: 252 }} onMouseLeave={() => setHover(null)}>
    <text x={left} y={14} fill="var(--color-ink-faint)" fontFamily="var(--font-sans)" fontSize={10}>Token</text><text x={right} y={14} textAnchor="end" fill="var(--color-usage-cache)" fontFamily="var(--font-sans)" fontSize={10}>缓存命中率</text>
    {[0, .25, .5, .75, 1].map(r => <g key={r}><line x1={left} x2={right} y1={bottom - r * (bottom - top)} y2={bottom - r * (bottom - top)} stroke="var(--color-hairline)"/><text x={left - 8} y={bottom - r * (bottom - top) + 4} textAnchor="end" fill="var(--color-ink-faint)" fontFamily="var(--font-mono)" style={{ fontVariantNumeric: 'tabular-nums' }} fontSize={10}>{compact(max * r)}</text><text x={right + 8} y={bottom - r * (bottom - top) + 4} fill="var(--color-usage-cache)" fontFamily="var(--font-mono)" style={{ fontVariantNumeric: 'tabular-nums' }} fontSize={10}>{r * 100}%</text></g>)}
    {buckets.map((b, i) => <g key={b.time}>
     <rect x={x(i) - step * .32} y={y(b.prompt_tokens)} width={step * .64} height={bottom - y(b.prompt_tokens)} fill="var(--color-usage-input)"/>
     <rect x={x(i) - step * .32} y={y(b.prompt_tokens + b.completion_tokens)} width={step * .64} height={b.completion_tokens / max * (bottom - top)} fill="var(--color-usage-output)"/>
     {(i % Math.max(1, Math.ceil(90 / step)) === 0 || i === buckets.length - 1) && <text x={x(i)} y={232} textAnchor="middle" fill="var(--color-ink-faint)" fontFamily="var(--font-mono)" style={{ fontVariantNumeric: 'tabular-nums' }} fontSize={10}>{b.label.slice(5)}</text>}
    </g>)}
    <path d={path} fill="none" stroke="var(--color-usage-cache)" strokeWidth={2} pointerEvents="none"/>
    {buckets.map((b, i) => { const rate = cacheRate(b); return <g key={b.time}>
     {rate !== null && <circle cx={x(i)} cy={bottom - rate * (bottom - top)} r={3} fill="var(--color-usage-cache)"/>}
     <rect x={left + step * i} y={top} width={step} height={bottom - top} fill="transparent" tabIndex={0} onFocus={() => setHover(i)} onBlur={() => setHover(null)} onMouseEnter={() => setHover(i)} aria-label={`${b.label} 输入 ${fmt(b.prompt_tokens)} 输出 ${fmt(b.completion_tokens)} 缓存命中率 ${rate === null ? '未报告' : (rate * 100).toFixed(1) + '%'}`}><title>{`${b.label}\n输入 ${fmt(b.prompt_tokens)} · 输出 ${fmt(b.completion_tokens)}\n缓存命中 ${fmt(b.cached_tokens)} · 命中率 ${rate === null ? '未报告' : (rate * 100).toFixed(1) + '%'}`}</title></rect>
    </g>; })}
   </svg>
  </div>
  <div className="mt-2 min-h-5 text-[11px] tabular-nums text-ink-faint" aria-live="polite">{selected ? `${selected.label} · 输入 ${fmt(selected.prompt_tokens)} · 输出 ${fmt(selected.completion_tokens)} · 缓存命中 ${fmt(selected.cached_tokens)} · 命中率 ${cacheRate(selected) === null ? '未报告' : (cacheRate(selected)! * 100).toFixed(1) + '%'}` : '悬停或聚焦查看明细；左轴 Token，右轴缓存命中率。'}</div>
 </div>;
}
