/** Kiki page header, capability sections and row-grid presentation. MIT. */
import { Suspense, lazy, useEffect, useRef, useState, type RefObject } from 'react';
import {
 AgentAvatar,
 Button,
 ICON_STROKE_WIDTH,
 IconButton,
 Input,
 Notice,
 PanelLeftOpen,
 RefreshCw,
 SegmentedControl,
 getToolIcon,
 type ToolIconName,
} from '../ui';
import { HelpHint } from '../layout/HelpHint';
import type { DesktopFeatures, ModelSettings, SidebarData } from '../../api';
import { getBridgeClient, PluginErrorBoundary } from '../../bridge';
import { getAutomationStore, getCredentialsStore, getModelsStore } from '../../bridge/stores';
import { getBuiltinFeatureRegistry } from '../../plugins/catalog';
import { UsageChart } from '../sessions/UsageChart';
import { bucketUsage, cacheRate, inRange, localDay, sumUsage, type Granularity, type UsageSample } from '../../usageHistory';
import type { ToolPage as Page } from './SidebarTools';
import { PersonaLibrary } from './ToolLibrary';

const ModelManager = lazy(() => import('../models/ModelManager').then(m => ({ default: m.ModelManager })));
const CredentialToolbox = lazy(() => import('../settings/CredentialToolbox').then(m => ({ default: m.CredentialToolbox })));
const AutomationPanel = lazy(() => import('./AutomationPanel').then(m => ({ default: m.AutomationPanel })));
const WorkbenchPanel = lazy(() => import('./WorkbenchPanel').then(m => ({ default: m.WorkbenchPanel })));
const MemoryManager = lazy(() => import('./ToolLibrary').then(m => ({ default: m.MemoryManager })));
type UsageRun = NonNullable<SidebarData['history']>[number];
type UsageRange = '1' | '7' | '30' | 'all' | 'custom';
const formatUsageCost = (value: number, currency = 'USD') => {
 const symbol = currency === 'USD' ? '$' : currency === 'CNY' || currency === 'RMB' ? '¥' : `${currency} `;
 if (value >= 1) return `${symbol}${value.toFixed(2)}`;
 if (value >= 0.01) return `${symbol}${value.toFixed(3)}`;
 return `${symbol}${value.toFixed(4)}`;
};
function UsageHistory({ runs, samples }: { runs: UsageRun[]; samples: UsageSample[] }) {
 const [range, setRange] = useState<UsageRange>('30');
 const [grain, setGrain] = useState<Granularity>('day');
 const [from, setFrom] = useState(() => localDay(new Date(Date.now() - 29 * 86400000)));
 const [to, setTo] = useState(() => localDay(new Date()));
 const today = new Date();
 const cutoff = new Date(today); cutoff.setDate(today.getDate() - (Number(range) - 1));
 const matches = (date: string) => range === 'all' || inRange(date, range === 'custom' ? from : localDay(cutoff), range === 'custom' ? to : localDay(today));
 const selected = samples.filter(sample => matches(sample.date));
 const selectedRuns = new Set(selected.map(sample => sample.run));
 const filtered = runs.filter(run => selectedRuns.has(run.run) || (!run.reported_steps && matches(run.date)));
 const trend = bucketUsage(selected, grain);
 const totals = sumUsage(selected);
 const rate = cacheRate(totals);
 const costByCurrency = new Map<string, number>();
 for (const sample of selected) {
  if (typeof sample.estimated_cost === 'number') {
   const cur = sample.cost_currency || 'USD';
   costByCurrency.set(cur, (costByCurrency.get(cur) ?? 0) + sample.estimated_cost);
  }
 }
 const costDisplay = costByCurrency.size === 0
  ? null
  : [...costByCurrency.entries()].map(([cur, amt]) => formatUsageCost(amt, cur)).join(' + ');
 const fmt = (value: number) => value.toLocaleString();
 const kpiItems: { label: string; value: string }[] = [
  { label: '请求记录', value: fmt(totals.reported_steps) },
  { label: '输入 Token', value: fmt(totals.prompt_tokens) },
  { label: '输出 Token', value: fmt(totals.completion_tokens) },
  { label: '缓存命中率', value: rate === null ? '未报告' : `${(rate * 100).toFixed(1)}%` },
  ...(costDisplay ? [{ label: '估算费用', value: costDisplay }] : []),
 ];
 return <section data-usage-dashboard className="space-y-4">
  <div className="flex flex-wrap items-center gap-2">
   <SegmentedControl<UsageRange>
    ariaLabel="历史时间范围"
    size="sm"
    value={range}
    onChange={value => { setRange(value); if (value === '1') setGrain('2h'); }}
    choices={[
     { value: '1', label: '今天' },
     { value: '7', label: '7天' },
     { value: '30', label: '30天' },
     { value: 'all', label: '全部' },
     { value: 'custom', label: '自定义' },
    ]}
   />
   {range === 'custom' && <div className="flex flex-wrap items-center gap-2 text-[12px] text-ink-faint"><Input size="sm" aria-label="开始日期" type="date" value={from} onChange={e => setFrom(e.target.value)} className="tabular-nums"/><span>至</span><Input size="sm" aria-label="结束日期" type="date" value={to} onChange={e => setTo(e.target.value)} className="tabular-nums"/></div>}
  </div>
  <div className={`grid grid-cols-2 gap-x-6 gap-y-3 ${costDisplay ? 'lg:grid-cols-5' : 'lg:grid-cols-4'}`} aria-label="所选范围用量">
   {kpiItems.map(item => <section key={item.label} className="flex min-w-0 flex-col py-2">
    <p className="text-[11.5px] text-ink-faint">{item.label}</p>
    <p className="mt-2 truncate font-mono text-[26px] leading-none tracking-tight text-ink tabular-nums">{item.value}</p>
   </section>)}
  </div>
  <p className="text-[12px] text-ink-faint">所选时间范围 · 全部会话 · 仅已报告用量{costDisplay ? ' · 费用按模型单价估算' : ''}</p>
  <section className="space-y-3 border-t border-hairline pt-3" aria-label="用量趋势">
  <div className="flex flex-wrap items-center justify-between gap-3">
   <h2 className="text-[13px] font-semibold text-ink">用量趋势</h2>
   <SegmentedControl<Granularity>
    ariaLabel="统计粒度"
    size="sm"
    className="ml-auto"
    value={grain}
    onChange={setGrain}
    choices={[
     { value: '2h', label: '2h' },
     { value: 'day', label: '日' },
     { value: 'week', label: '周' },
    ]}
   />
  </div>
  {trend.length ? <UsageChart key={grain + range + from + to} buckets={trend}/> : <p className="py-5 text-[13px] text-ink-faint">此时间范围内没有已报告用量</p>}
  <div className="flex flex-wrap gap-4 text-[11px] text-ink-faint"><span><i className="mr-1 inline-block h-2 w-2 bg-usage-input"/>输入 Token</span><span><i className="mr-1 inline-block h-2 w-2 bg-usage-output"/>输出 Token</span><span><i className="mr-1 inline-block h-0.5 w-4 bg-usage-cache align-middle"/>缓存命中率</span></div>
  <p className="text-[11px] text-ink-faint tabular-nums">缓存已报告 {fmt(totals.cache_reported_steps)} / {fmt(totals.reported_steps)} 次请求。</p>
  </section>
  <section className="border-t border-hairline pt-4" aria-label="运行明细">
   <div className="flex items-baseline gap-3"><h2 className="text-[13px] font-semibold text-ink">运行明细</h2><span className="text-[11px] text-ink-faint tabular-nums">{filtered.length.toLocaleString()} 次运行</span></div>
  <div className="divide-y divide-hairline">{filtered.length ? filtered.map(run => <div key={run.run} className="flex flex-wrap items-start justify-between gap-x-6 gap-y-1 py-3"><div className="min-w-0"><div className="text-[13px] font-medium text-ink">{run.workspace.split(/[\\/]/).filter(Boolean).at(-1) || run.workspace}</div><div className="mt-1 text-[11px] text-ink-faint tabular-nums">{new Date(run.date).toLocaleString()} · 会话 {run.session.slice(0, 8)} · {run.steps} 次请求</div></div><div className="shrink-0 text-right text-[12px] tabular-nums text-ink-faint"><div>输入 {fmt(run.prompt_tokens)} · 输出 {fmt(run.completion_tokens)}</div><div className="mt-1">合计 {fmt(run.total_tokens)} · 缓存 {run.cache_reported_steps ? fmt(run.cached_tokens) : '未报告'}{typeof run.estimated_cost === 'number' ? ` · 约 ${formatUsageCost(run.estimated_cost, run.cost_currency)}` : ''}</div></div></div>) : <p className="py-4 text-[13px] text-ink-faint">暂无历史明细</p>}</div>
  </section>
 </section>;
}

export function ToolPage({ page, session, features, catalog, onMemoryTidy, onSelectSession, openNavigation, narrow, navigationButton }: {
 page: Page; session: string; features?: DesktopFeatures; catalog?: ModelSettings | null; onMemoryTidy?: () => Promise<void>; onSelectSession?: (sessionId: string) => void; onBack: () => void; openNavigation: () => void; narrow: boolean; navigationButton: RefObject<HTMLButtonElement | null>;
}) {
 const [data, setData] = useState<SidebarData | null>(null);
 const [error, setError] = useState('');
 const [revision, setRevision] = useState(0);
 const [loading, setLoading] = useState(true);
 const [refreshing, setRefreshing] = useState(false);
 const heading = useRef<HTMLHeadingElement>(null);
 const plugin = getBuiltinFeatureRegistry().get(page);
 const pageTitle = plugin?.toolPage?.title ?? page;
 const pageDescription = plugin?.toolPage?.description ?? '';
 const Icon = getToolIcon((plugin?.navEntry?.icon ?? page) as ToolIconName);
 useEffect(() => { heading.current?.focus(); }, [page]);
 useEffect(() => {
  if (page === 'credentials' || page === 'cron' || page === 'workbench' || page === 'memories' || page === 'capabilities') { setLoading(false); setError(''); return; }
  let alive = true; setLoading(true); setData(null); setError('');
  void (async () => {
   try {
    const result = await getBridgeClient().call('sessions.sidebar', {
     section: page === 'personas' ? 'capabilities' : (page as 'memories' | 'usage' | 'capabilities'),
     session: session || null,
    });
    if (alive) { setData(result as unknown as SidebarData); }
   } catch (e) { if (alive) setError(String(e)); }
   finally { if (alive) setLoading(false); }
  })(); return () => { alive = false; };
 }, [page, session, revision]);

 async function handleRefresh() {
  if (loading || refreshing) return;
  if (page === 'usage' || page === 'personas' || page === 'memories' || page === 'workbench') {
   setRevision(v => v + 1);
   return;
  }
  setRefreshing(true);
  try {
   if (page === 'capabilities') {
    await Promise.all([
     getModelsStore().refresh({ background: false }),
     getCredentialsStore().refresh({ background: true }).catch(() => null),
    ]);
   } else if (page === 'credentials') {
    await getCredentialsStore().refresh({ background: false });
   } else if (page === 'cron') {
    await getAutomationStore().refresh({ background: false });
   }
  } catch (e) {
   setError(String(e));
  } finally {
   setRefreshing(false);
  }
 }

 return <div data-tool-page={page} className="tool-page flex min-h-0 min-w-0 flex-1 flex-col">
  <main className="tool-page-scroll" aria-busy={loading || refreshing}>
   <div className="tool-page-content">
    <header className="tool-page-hero">
     {narrow && <IconButton ref={navigationButton} variant="ghost" size="md" aria-label="展开侧栏" onClick={openNavigation} icon={<PanelLeftOpen size={16} strokeWidth={ICON_STROKE_WIDTH} />} />}
     <Icon size={20} strokeWidth={ICON_STROKE_WIDTH} className="shrink-0 text-ink-faint" aria-hidden="true"/>
     <h1 ref={heading} tabIndex={-1}>{pageTitle}</h1>
     <HelpHint label={`${pageTitle}说明`}>{pageDescription}</HelpHint>
     <IconButton variant="ghost" size="md" aria-label="刷新" disabled={loading || refreshing} onClick={() => void handleRefresh()} className="ml-auto" icon={<RefreshCw size={16} strokeWidth={ICON_STROKE_WIDTH} className={loading || refreshing ? 'animate-spin motion-reduce:animate-none' : ''} />} />
    </header>
    {loading && <div role="status" className="tool-loading"><span/>正在载入{pageTitle}…</div>}
    {error && <Notice tone="warning" role="alert" className="mb-4" action={<Button variant="secondary" size="sm" onClick={() => void handleRefresh()}>重新加载</Button>}>暂时无法载入内容：{error}</Notice>}
    <PluginErrorBoundary pluginId={page} key={page}>
     <Suspense fallback={<div role="status" className="tool-loading"><span/>正在载入{pageTitle}…</div>}>
      {page === 'credentials' && <CredentialToolbox/>}
      {page === 'cron' && (features?.automation ? <AutomationPanel session={session} catalog={catalog} onOpenSession={onSelectSession} headerAvatar={<AgentAvatar role="automation" size={32} />} /> : <Notice tone="info">{plugin?.toolPage?.disabledNotice ?? '定时任务与文件监控默认关闭，可在设置 → 权限与运行中开启。'}</Notice>)}
      {page === 'workbench' && (features?.workbench ? <WorkbenchPanel refreshNonce={revision}/> : <Notice tone="info">{plugin?.toolPage?.disabledNotice ?? '协作工作台默认关闭，可在设置 → 权限与运行中开启。'}</Notice>)}
      {page === 'memories' && <MemoryManager session={session} onTidy={onMemoryTidy} refreshNonce={revision}/>}
      {data && page === 'usage' && <div className="tool-card tool-usage"><UsageHistory runs={data.history ?? []} samples={data.samples ?? []}/></div>}
      {data && page === 'personas' && <PersonaLibrary personas={data.personas ?? []}/>}
      {page === 'capabilities' && <ModelManager/>}
     </Suspense>
    </PluginErrorBoundary>
   </div>
  </main>
 </div>;
}
