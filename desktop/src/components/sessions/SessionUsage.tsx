import type { SessionUsage as Usage } from '../../api';
import { cacheRate } from '../../usageHistory';

const exact = (value: number) => value.toLocaleString();
const compact = (value: number) => Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 }).format(value);
const formatCost = (value: number, currency = 'USD') => {
 const symbol = currency === 'USD' ? '$' : currency === 'CNY' || currency === 'RMB' ? '¥' : `${currency} `;
 if (value >= 1) return `${symbol}${value.toFixed(2)}`;
 if (value >= 0.01) return `${symbol}${value.toFixed(3)}`;
 return `${symbol}${value.toFixed(4)}`;
};

export function SessionUsage({ usage }: { usage?: Usage }) {
 const count = (value: number, reported: number) => !usage || (usage.steps > 0 && reported === 0) ? '—' : compact(value);
 const rate = usage ? cacheRate(usage) : null;
 const rows = usage ? [
  { label: '输入（含缓存）', value: usage.prompt_tokens, reported: usage.input_reported_steps },
  { label: '输出', value: usage.completion_tokens, reported: usage.output_reported_steps },
  { label: '缓存读取', value: usage.cached_tokens, reported: usage.cache_reported_steps },
 ] : [];
 const hasCost = typeof usage?.estimated_cost === 'number';
 return <section aria-label="会话 Token 统计" className="border-t border-hairline/70 pt-3.5">
  <div className="flex items-baseline justify-between gap-2">
   <h3 className="text-[12px] font-medium text-ink-soft">会话 Token</h3>
   <span className="text-[11px] text-ink-faint" title="当前会话主代理各轮请求的累计用量，不是上下文占用；不含子代理独立会话。">累计用量</span>
  </div>
  <div className="mt-1.5 text-[22px] font-semibold leading-8 tabular-nums text-ink" title={usage && usage.total_reported_steps ? `${exact(usage.total_tokens)} Token · ${usage.total_reported_steps}/${usage.steps} 次已上报` : undefined}>
   {count(usage?.total_tokens ?? 0, usage?.total_reported_steps ?? 0)}
  </div>
  {usage && <dl className="mt-2 grid grid-cols-2 gap-x-3 gap-y-2 text-[11px]">
   {rows.map(row => <div key={row.label} className="min-w-0">
    <dt className="text-ink-faint">{row.label}</dt>
    <dd className="mt-0.5 tabular-nums text-ink-soft" title={row.reported ? `${exact(row.value)} Token · ${row.reported}/${usage.steps} 次已上报` : '未上报'}>{count(row.value, row.reported)}</dd>
   </div>)}
   <div><dt className="text-ink-faint">缓存命中率</dt><dd className="mt-0.5 tabular-nums text-ink-soft" title="按已上报缓存数据的输入 Token 加权；缓存读取已包含在输入中，不重复计入总量。">{rate === null ? '未上报' : `${(rate * 100).toFixed(1)}%`}</dd></div>
   {hasCost && <div className="col-span-2"><dt className="text-ink-faint">估算费用</dt><dd className="mt-0.5 tabular-nums text-ink-soft" title={`按模型配置单价估算 · ${usage.cost_reported_steps ?? 0}/${usage.steps} 步计入`}>{formatCost(usage.estimated_cost!, usage.cost_currency)}</dd></div>}
  </dl>}
  <p className="mt-2 text-[10px] text-ink-faint">{!usage ? '用量暂不可用' : !usage.steps ? '尚无模型请求' : usage.reported_steps === 0 ? '模型未上报用量' : `用量已上报 ${usage.reported_steps}/${usage.steps} 次${usage.total_reported_steps < usage.steps ? ' · 总量仅含已知部分' : ''}`}</p>
 </section>;
}
