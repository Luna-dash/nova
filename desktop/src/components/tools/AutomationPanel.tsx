import { useEffect, useState, type ReactNode } from 'react';
import type { AutomationData, AutomationInstance, AutomationInstanceSnapshot, AutomationSpec, AutomationTask, ModelSettings } from '../../api';
import { getBridgeClient, useDomainStore } from '../../bridge';
import { getAutomationStore } from '../../bridge/stores';

const DAY_LABELS = ['一', '二', '三', '四', '五', '六', '日'];
const CRON_PRESETS = [
 { label: '工作日 9:00', value: '0 9 * * 1-5' },
 { label: '每 30 分钟', value: '*/30 * * * *' },
 { label: '每月 1 日 9:00', value: '0 9 1 * *' },
];
const initial = (): AutomationSpec => ({
 name: '', prompt: '', kind: 'interval', mode: 'remind', enabled: false,
 max_steps: 24, time_budget: 300, interval: 120, time: '09:00',
 timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
 weekday: 0, weekdays: [0], cron: '0 9 * * 1-5',
 session_policy: 'reuse', keep_sessions: 5, permission_profile: 'inherit',
 notify_on: 'never', notify_desktop: false, notify_webhook: '', suppress_noop: false,
});
const field = 'tool-field';
const when = (stamp: number | null | undefined) => stamp === null || stamp === undefined ? '无下一次' : new Date(stamp * 1000).toLocaleString();
const ACTIONABLE_STATUSES = new Set(['reminder', 'queued', 'running', 'waiting_user', 'waiting_approval', 'stopping', 'needs_review']);
const STOPPABLE_STATUSES = new Set(['running', 'waiting_user', 'waiting_approval']);
const ATTENTION_STATUSES = new Set(['waiting_user', 'waiting_approval', 'needs_review']);
const READABLE_TERMINAL = new Set(['completed', 'failed', 'interrupted', 'needs_review']);
const PERMISSION_LABELS: Record<string, string> = { inherit: '继承护栏', readonly: '只读分析', trusted: '护栏放权' };
const NOTIFY_LABELS: Record<string, string> = { never: '关闭', failed: '仅失败通知', completed: '完成通知', always: '全部通知' };

function formatDuration(seconds: number | null | undefined): string {
 if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return '';
 if (seconds < 60) return `${seconds.toFixed(seconds < 10 ? 1 : 0)}s`;
 const mins = Math.floor(seconds / 60);
 const rem = Math.round(seconds % 60);
 return rem > 0 ? `${mins}m${rem}s` : `${mins}m`;
}

interface SchedulePreview {
 valid: boolean;
 next_runs: number[];
 error: string;
}

interface PagedSlice {
 key: string;
 items: AutomationInstance[];
 hasMore: boolean | null;
}

function pageKey(items: AutomationInstance[]): string {
 return items.map(item => `${item.id}:${item.created}`).join('|');
}

function isActionableItem(item: AutomationInstance): boolean {
 return ACTIONABLE_STATUSES.has(item.status) || item.callback === 'failed';
}

function getWeekdays(spec: AutomationSpec): number[] {
 if (Array.isArray(spec.weekdays) && spec.weekdays.length > 0) {
  return Array.from(new Set(spec.weekdays)).sort((a, b) => a - b);
 }
 return [spec.weekday ?? 0];
}

function describeSchedule(spec: AutomationSpec): string {
 if (spec.kind === 'once') return '单次';
 if (spec.kind === 'interval') return `每 ${spec.interval ?? 120} 秒`;
 if (spec.kind === 'daily') return `每天 ${spec.time ?? '09:00'}`;
 if (spec.kind === 'weekly') {
  const days = getWeekdays(spec);
  const dayText = days.join(',') === '0,1,2,3,4'
   ? '工作日'
   : days.join(',') === '5,6'
    ? '周末'
    : `每周${days.map(d => DAY_LABELS[d] ?? String(d)).join('、')}`;
  return `${dayText} ${spec.time ?? '09:00'}`;
 }
 if (spec.kind === 'cron') return `Cron ${spec.cron ?? ''}`.trim();
 if (spec.kind === 'file') return `文件监控（${spec.interval ?? 120}s）`;
 if (spec.kind === 'script') return `脚本观察（${spec.interval ?? 120}s）`;
 return spec.kind;
}

function instanceSnapshot(item: AutomationInstance): AutomationInstanceSnapshot | null {
 if (item.snapshot) return item.snapshot;
 if (typeof item.spec === 'string' && item.spec) {
  try {
   const parsed = JSON.parse(item.spec) as Partial<AutomationSpec> & { trigger?: string };
   if (parsed && typeof parsed === 'object') {
    return {
     name: parsed.name ?? '',
     prompt: parsed.prompt ?? '',
     kind: parsed.kind ?? '',
     mode: parsed.mode ?? '',
     max_steps: parsed.max_steps,
     time_budget: parsed.time_budget,
     trigger: parsed.trigger ?? null,
     model_profile: parsed.model_profile ?? null,
     model_effort: parsed.model_effort ?? null,
    };
   }
  } catch { /* ignore malformed snapshot */ }
 }
 return null;
}

function summarizePrompt(text: string, limit = 200): string {
 const trimmed = text.trim();
 return trimmed.length > limit ? `${trimmed.slice(0, limit)}…` : trimmed;
}

function buildStartConfirm(
 item: AutomationInstance,
 snapSpec: AutomationInstanceSnapshot | null,
 task: AutomationTask | undefined,
 title: string,
 isStale: boolean,
): string {
 const lines: string[] = [`任务：${title}${item.revision !== undefined ? `（v${item.revision}）` : ''}`];
 if (isStale) {
  const curVer = task?.revision ?? item.task_revision;
  const curName = task ? `「${task.spec.name}」${task.spec.enabled ? '' : '（已暂停）'}` : '';
  lines.push(`注意：这是旧版本快照，当前任务已更新至 v${curVer ?? '?'}${curName}，启动后仍按此旧版本内容执行。`);
 }
 if (snapSpec?.max_steps !== undefined && snapSpec?.time_budget !== undefined) {
  lines.push(`执行限额：${snapSpec.max_steps} 步 / ${snapSpec.time_budget} 秒`);
 }
 if (snapSpec?.prompt) {
  lines.push(`实际执行内容：\n${summarizePrompt(snapSpec.prompt, 240)}`);
 }
 lines.push('确认启动这次任务并调用模型？');
 return lines.join('\n\n');
}

const DELIVERY_CHANNEL_LABELS: Record<string, string> = {
 script: '脚本回调',
 webhook: 'Webhook 推送',
 desktop: '桌面通知',
};

function buildRetryConfirm(item: AutomationInstance): string {
 const delivery = item.delivery;
 if (delivery) {
  const entries = Object.entries(delivery).filter(([, state]) => Boolean(state));
  const pendingOrFailed = entries
   .filter(([, state]) => state && state.status !== 'done')
   .map(([ch]) => DELIVERY_CHANNEL_LABELS[ch] ?? ch);
  const completed = entries
   .filter(([, state]) => state && state.status === 'done')
   .map(([ch]) => DELIVERY_CHANNEL_LABELS[ch] ?? ch);
  if (pendingOrFailed.length) {
   const lines = [`将仅重试未完成的交付渠道：${pendingOrFailed.join('、')}。`];
   if (completed.length) {
    lines.push(`已完成的渠道（${completed.join('、')}）不会重复执行。`);
   }
   lines.push('本次重试不会重新执行 Agent 任务，但失败渠道可能已产生部分副作用。确认重试？');
   return lines.join('\n\n');
  }
 }
 return '不会重新执行 Agent 任务，但失败渠道可能已产生部分副作用，确认重试交付？';
}

function buildRunNowConfirm(task: AutomationTask): string {
 const lines: string[] = [`任务：「${task.spec.name}」（v${task.revision}）`];
 if (task.effective_model?.profile) {
  const eff = task.effective_model.effort ? `（思考深度：${task.effective_model.effort}）` : '';
  lines.push(`执行模型：${task.effective_model.profile}${eff}`);
 }
 lines.push(`执行限额：${task.spec.max_steps} 步 / ${task.spec.time_budget} 秒`);
 lines.push('将立即入队试跑一次并可能调用模型与工具、产生费用，不会改动原有定时计划。确认立即试跑？');
 return lines.join('\n\n');
}

export function AutomationPanel({ session, catalog, onOpenSession, headerAvatar }: { session: string; catalog?: ModelSettings | null; onOpenSession?: (sessionId: string) => void; headerAvatar?: ReactNode }) {
 const store = getAutomationStore();
 const snap = useDomainStore(store);
 const data = snap.view;
 const [spec, setSpec] = useState(initial);
 const [editing, setEditing] = useState<AutomationTask | null>(null);
 const [busy, setBusy] = useState(false);
 const [loadingMore, setLoadingMore] = useState(false);
 const [loadingMoreActionable, setLoadingMoreActionable] = useState(false);
 const [error, setError] = useState('');
 const [expanded, setExpanded] = useState<Record<string, boolean>>({});
 const [extraActionable, setExtraActionable] = useState<PagedSlice>(() => ({ key: '', items: [], hasMore: null }));
 const [extraHistory, setExtraHistory] = useState<PagedSlice>(() => ({ key: '', items: [], hasMore: null }));
 const [pagingGuard] = useState(() => ({ actionableKey: '', historyKey: '', actionableReq: 0, historyReq: 0 }));
 const [preview, setPreview] = useState<SchedulePreview | null>(null);
 const client = getBridgeClient();

 const baseActionable = data?.actionable ?? (data?.instances ?? []).filter(isActionableItem);
 const actionablePageKey = `${data?.actionable_total ?? ''}:${Boolean(data?.actionable_has_more)}:${pageKey(baseActionable)}`;
 const baseHistory = data?.history ?? (data?.instances ?? []).filter(item => !isActionableItem(item));
 const historyPageKey = `${Boolean(data?.history_has_more)}:${pageKey(baseHistory)}`;
 pagingGuard.actionableKey = actionablePageKey;
 pagingGuard.historyKey = historyPageKey;

 useEffect(() => {
  pagingGuard.actionableReq += 1;
  setLoadingMoreActionable(false);
  setExtraActionable(prev => (prev.key === actionablePageKey ? prev : { key: actionablePageKey, items: [], hasMore: null }));
 }, [actionablePageKey]);

 useEffect(() => {
  pagingGuard.historyReq += 1;
  setLoadingMore(false);
  setExtraHistory(prev => (prev.key === historyPageKey ? prev : { key: historyPageKey, items: [], hasMore: null }));
 }, [historyPageKey]);

 const weekdaysKey = getWeekdays(spec).join(',');
 useEffect(() => {
  if (spec.kind === 'once' && (spec.at === undefined || !Number.isFinite(spec.at))) {
   setPreview(null);
   return;
  }
  let alive = true;
  const schedulePayload: Record<string, unknown> = { kind: spec.kind };
  if (spec.kind === 'once') schedulePayload.at = spec.at;
  if (['interval', 'file', 'script'].includes(spec.kind)) schedulePayload.interval = spec.interval ?? 120;
  if (['daily', 'weekly', 'cron'].includes(spec.kind)) schedulePayload.timezone = spec.timezone ?? 'UTC';
  if (['daily', 'weekly'].includes(spec.kind)) schedulePayload.time = spec.time ?? '09:00';
  if (spec.kind === 'weekly') {
   const days = getWeekdays(spec);
   schedulePayload.weekdays = days;
   schedulePayload.weekday = days[0];
  }
  if (spec.kind === 'cron') schedulePayload.cron = spec.cron ?? '';
  const timer = setTimeout(() => {
   void client.call('automation.preview', { spec: schedulePayload, count: 3 })
    .then(res => {
     if (!alive) return;
     const out = res as unknown as SchedulePreview;
     if (out && typeof out.valid === 'boolean') setPreview(out);
    })
    .catch(() => {
     if (alive) setPreview(null);
    });
  }, 150);
  return () => { alive = false; clearTimeout(timer); };
 }, [spec.kind, spec.at, spec.interval, spec.time, spec.timezone, weekdaysKey, spec.cron]);

 const refresh = async () => {
  pagingGuard.actionableReq += 1;
  pagingGuard.historyReq += 1;
  setLoadingMoreActionable(false);
  setLoadingMore(false);
  setExtraActionable({ key: actionablePageKey, items: [], hasMore: null });
  setExtraHistory({ key: historyPageKey, items: [], hasMore: null });
  await store.refresh({ background: false });
 };
 const act = async (operation: () => Promise<unknown>) => {
  setBusy(true); setError('');
  try { await operation(); await refresh(); return true; }
  catch (e) { setError(String(e)); return false; }
  finally { setBusy(false); }
 };
 const edit = (task: AutomationTask) => {
  const days = task.spec.kind === 'weekly' ? getWeekdays(task.spec) : [task.spec.weekday ?? 0];
  setEditing(task);
  setSpec({
   ...initial(),
   ...task.spec,
   weekday: days[0],
   weekdays: days,
   cron: task.spec.cron ?? '0 9 * * 1-5',
   model_profile: task.spec.model_profile ?? '',
   model_effort: task.spec.model_effort ?? '',
   session_policy: task.spec.session_policy ?? 'reuse',
   keep_sessions: task.spec.keep_sessions ?? 5,
   permission_profile: task.spec.permission_profile ?? 'inherit',
   notify_on: task.spec.notify_on ?? 'never',
   notify_desktop: Boolean(task.spec.notify_desktop),
   notify_webhook: task.spec.notify_webhook ?? '',
   suppress_noop: Boolean(task.spec.suppress_noop),
  });
 };
 const toggleWeekday = (day: number) => {
  const current = getWeekdays(spec);
  const exists = current.includes(day);
  if (exists && current.length <= 1) return;
  const next = exists ? current.filter(d => d !== day) : [...current, day].sort((a, b) => a - b);
  setSpec({ ...spec, weekdays: next, weekday: next[0] });
 };
 const save = async () => {
  if (!session && !editing) { setError('请先创建一个会话，任务将继承该会话的工作区与主模型。'); return; }
  const payloadSpec: Record<string, unknown> = { ...spec, enabled: false };
  if (spec.kind === 'weekly') {
   const days = getWeekdays(spec);
   payloadSpec.weekdays = days;
   payloadSpec.weekday = days[0];
  } else {
   delete payloadSpec.weekdays;
  }
  if (spec.kind !== 'cron') delete payloadSpec.cron;
  if (!spec.model_profile) {
   delete payloadSpec.model_profile;
   delete payloadSpec.model_effort;
  } else if (!spec.model_effort) {
   delete payloadSpec.model_effort;
  }
  if ((spec.session_policy ?? 'reuse') === 'reuse') {
   delete payloadSpec.session_policy;
   delete payloadSpec.keep_sessions;
  }
  if ((spec.permission_profile ?? 'inherit') === 'inherit') {
   delete payloadSpec.permission_profile;
  }
  if (!spec.notify_on || spec.notify_on === 'never') {
   delete payloadSpec.notify_on;
   delete payloadSpec.notify_desktop;
   delete payloadSpec.notify_webhook;
   delete payloadSpec.suppress_noop;
  } else {
   if (!spec.notify_desktop) delete payloadSpec.notify_desktop;
   if (!spec.notify_webhook?.trim()) delete payloadSpec.notify_webhook;
   if (!spec.suppress_noop) delete payloadSpec.suppress_noop;
  }
  if (await act(() => client.call('automation.save', { session: editing?.source ?? session, spec: payloadSpec, ...(editing ? { task: editing.id, revision: editing.revision } : {}) }))) {
   setEditing(null);
   setSpec(initial());
  }
 };
 const modelOptions = (() => {
  if (!catalog?.models?.length) return [];
  const pool = catalog.session_models?.length ? new Set(catalog.session_models) : null;
  const filtered = pool ? catalog.models.filter(m => pool.has(m.id) || m.id === spec.model_profile) : catalog.models;
  return filtered.length ? filtered : catalog.models;
 })();
 const selectedModelMeta = spec.model_profile ? modelOptions.find(m => m.id === spec.model_profile) : undefined;
 const taskMap = new Map((data?.tasks ?? []).map(task => [task.id, task]));
 const activeExtraActionable = extraActionable.key === actionablePageKey ? extraActionable.items : [];
 const activeActionableHasMore = extraActionable.key === actionablePageKey ? extraActionable.hasMore : null;
 const seenActionable = new Set(baseActionable.map(item => item.id));
 const actionable = [...baseActionable, ...activeExtraActionable.filter(item => !seenActionable.has(item.id))];
 const actionableTotal = data?.actionable_total ?? actionable.length;
 const actionableHasMore = activeActionableHasMore ?? Boolean(data?.actionable_has_more ?? (actionableTotal > actionable.length));
 const activeExtraHistory = extraHistory.key === historyPageKey ? extraHistory.items : [];
 const activeHistoryHasMore = extraHistory.key === historyPageKey ? extraHistory.hasMore : null;
 const seenHistory = new Set(baseHistory.map(item => item.id));
 const historyItems = [...baseHistory, ...activeExtraHistory.filter(item => !seenHistory.has(item.id))];
 const historyHasMore = activeHistoryHasMore ?? Boolean(data?.history_has_more);
 const loadMoreActionable = async () => {
  const oldest = actionable[actionable.length - 1];
  if (!oldest || loadingMoreActionable) return;
  const reqKey = actionablePageKey;
  const reqId = ++pagingGuard.actionableReq;
  setLoadingMoreActionable(true); setError('');
  try {
   const page = (await client.call('automation.list', {
    actionable_before: oldest.created,
    actionable_before_id: oldest.id,
    actionable_limit: 200,
    history_limit: 1,
   })) as unknown as AutomationData;
   if (pagingGuard.actionableReq !== reqId || pagingGuard.actionableKey !== reqKey) return;
   const nextRows = page.actionable ?? [];
   setExtraActionable(prev => {
    const existing = prev.key === reqKey ? prev.items : [];
    const ids = new Set([...baseActionable.map(x => x.id), ...existing.map(x => x.id)]);
    return {
     key: reqKey,
     items: [...existing, ...nextRows.filter(x => !ids.has(x.id))],
     hasMore: Boolean(page.actionable_has_more),
    };
   });
  } catch (e) {
   if (pagingGuard.actionableReq === reqId && pagingGuard.actionableKey === reqKey) setError(String(e));
  }
  finally {
   if (pagingGuard.actionableReq === reqId) setLoadingMoreActionable(false);
  }
 };
 const loadMoreHistory = async () => {
  const oldest = historyItems[historyItems.length - 1];
  if (!oldest || loadingMore) return;
  const reqKey = historyPageKey;
  const reqId = ++pagingGuard.historyReq;
  setLoadingMore(true); setError('');
  try {
   const page = (await client.call('automation.list', {
    history_before: oldest.created,
    history_before_id: oldest.id,
    history_limit: 100,
    actionable_limit: 1,
   })) as unknown as AutomationData;
   if (pagingGuard.historyReq !== reqId || pagingGuard.historyKey !== reqKey) return;
   const nextRows = page.history ?? [];
   setExtraHistory(prev => {
    const existing = prev.key === reqKey ? prev.items : [];
    const ids = new Set([...baseHistory.map(x => x.id), ...existing.map(x => x.id)]);
    return {
     key: reqKey,
     items: [...existing, ...nextRows.filter(x => !ids.has(x.id))],
     hasMore: Boolean(page.history_has_more),
    };
   });
  } catch (e) {
   if (pagingGuard.historyReq === reqId && pagingGuard.historyKey === reqKey) setError(String(e));
  }
  finally {
   if (pagingGuard.historyReq === reqId) setLoadingMore(false);
  }
 };
 const renderInstance = (item: AutomationInstance) => {
  const task = taskMap.get(item.task);
  const snapSpec = instanceSnapshot(item);
  const title = snapSpec?.name || task?.spec.name || item.task;
  const isStale = item.stale ?? (task !== undefined && item.revision !== undefined && item.revision !== task.revision);
  const isManual = snapSpec?.trigger === 'manual';
  const isUnseen = item.seen === false && READABLE_TERMINAL.has(item.status);
  const coalescedMissed = snapSpec?.coalesced_missed ?? 0;
  const promptText = snapSpec?.prompt ?? '';
  const isExpanded = !!expanded[item.id];
  const needsExpand = promptText.trim().length > 240;
  const displayPrompt = isExpanded ? promptText : summarizePrompt(promptText, 240);
  const needsAttention = ATTENTION_STATUSES.has(item.status);
  const durationLabel = formatDuration(item.duration_s);
  const usageLabel = item.usage && item.usage.total_tokens > 0
   ? `${item.usage.total_tokens.toLocaleString()} tokens${item.usage.steps ? ` · ${item.usage.steps} 步` : ''}`
   : (item.usage?.steps ? `${item.usage.steps} 步` : '');
  const openSession = () => {
   if (!onOpenSession || !item.session) return;
   if (isUnseen) void client.call('automation.mark_seen', { instance: item.id }).catch(() => {});
   onOpenSession(item.session);
  };
  return <article className="tool-card space-y-2 p-4" key={item.id} data-automation-instance={item.id}>
   <div className="flex flex-wrap items-center gap-2">
    <p className="text-sm font-medium text-ink tabular-nums">{title}{item.revision !== undefined ? ` · v${item.revision}` : ''} · {item.status} · {when(item.created)} · 回调 {item.callback}</p>
    {isUnseen && <span data-unseen-instance className="rounded-full bg-accent-soft px-2 py-0.5 text-[11px] font-medium text-accent-ink">未读</span>}
    {isManual && <span data-manual-instance className="rounded-full bg-well px-2 py-0.5 text-[11px] font-medium text-ink-soft">手动试跑</span>}
    {coalescedMissed > 0 && <span data-coalesced-missed className="rounded-full bg-well px-2 py-0.5 text-[11px] font-medium text-ink-soft">合并 {coalescedMissed} 次离线周期</span>}
    {isStale && <span data-stale-instance className="rounded-full bg-attention-soft px-2 py-0.5 text-[11px] font-medium text-attention">旧版本快照</span>}
   </div>
   {isStale && <p role="note" className="tool-notice tool-notice-warning mb-0">当前任务已更新为 v{task?.revision ?? item.task_revision ?? '?'}{task ? `「${task.spec.name}」${task.spec.enabled ? '' : '（已暂停）'}` : ''}；启动将仍按此 v{item.revision ?? '?'} 快照内容执行。</p>}
   {snapSpec?.max_steps !== undefined && snapSpec?.time_budget !== undefined && <p className="text-xs text-ink-faint tabular-nums">快照限额：{snapSpec.max_steps} 步 / {snapSpec.time_budget} 秒{snapSpec.mode ? ` · ${snapSpec.mode === 'auto' ? '自动执行' : '提醒'}` : ''}{snapSpec.permission_profile && snapSpec.permission_profile !== 'inherit' ? ` · ${PERMISSION_LABELS[snapSpec.permission_profile] ?? snapSpec.permission_profile}` : ''}{snapSpec.session_policy === 'fresh' ? ' · 独立会话' : ''}{snapSpec.model_profile ? ` · 模型 ${snapSpec.model_profile}${snapSpec.model_effort ? ` (${snapSpec.model_effort})` : ''}` : ''}</p>}
   {item.summary && <div data-instance-summary className="rounded-md border border-hairline bg-well px-3 py-2 text-xs text-ink">
    <div className="mb-1 flex flex-wrap items-center gap-2 text-[11px] text-ink-faint tabular-nums">
     <span className="font-medium text-ink-soft">执行摘要</span>
     {durationLabel && <span>耗时 {durationLabel}</span>}
     {usageLabel && <span>{usageLabel}</span>}
    </div>
    <p className="whitespace-pre-wrap leading-relaxed text-ink-soft">{item.summary}</p>
   </div>}
   {promptText && <div className="space-y-1">
    <p data-instance-prompt className="whitespace-pre-wrap text-sm text-ink-soft">{displayPrompt}</p>
    {needsExpand && <button type="button" className="text-xs text-accent-ink hover:underline" onClick={() => setExpanded(prev => ({ ...prev, [item.id]: !prev[item.id] }))}>{isExpanded ? '收起内容' : '展开全文'}</button>}
   </div>}
   <p className="break-all font-mono text-xs text-ink-faint">执行会话：{item.session}</p>
   {item.callback === 'failed' && item.delivery && Object.keys(item.delivery).length > 0 && <p data-delivery-status className="text-xs text-ink-faint">交付进度：{Object.entries(item.delivery).map(([ch, st]) => `${DELIVERY_CHANNEL_LABELS[ch] ?? ch}（${st?.status === 'done' ? '已成功' : st?.status === 'failed' ? '失败' : '待执行'}）`).join(' · ')}</p>}
   {item.error && <p role="alert" className="tool-notice tool-notice-danger mb-0">{item.error}</p>}
   <div className="flex flex-wrap gap-2">
    {item.status === 'reminder' && <button type="button" className="btn btn-primary tool-btn-sm" disabled={busy} onClick={() => { if (window.confirm(buildStartConfirm(item, snapSpec, task, title, isStale))) void act(() => client.call('automation.start', { instance: item.id })); }}>启动这次</button>}
    {['reminder', 'queued'].includes(item.status) && <button type="button" className="btn tool-btn-danger-outline tool-btn-sm" disabled={busy} onClick={() => void act(() => client.call('automation.cancel', { instance: item.id }))}>取消这次</button>}
    {STOPPABLE_STATUSES.has(item.status) && <button type="button" className="btn tool-btn-danger-outline tool-btn-sm" disabled={busy} onClick={() => { if (window.confirm('确认停止这次正在执行或等待中的任务？')) void act(() => client.call('automation.cancel', { instance: item.id })); }}>停止这次</button>}
    {item.callback === 'failed' && <>
     <button type="button" className="btn btn-secondary tool-btn-sm" disabled={busy} onClick={() => { if (window.confirm(buildRetryConfirm(item))) void act(() => client.call('automation.retry_callback', { instance: item.id })); }}>重试完成回调</button>
     <button type="button" className="btn btn-secondary tool-btn-sm" disabled={busy} onClick={() => { if (window.confirm('确认忽略这次失败回调？忽略后将移出待处理列表且不再重试。')) void act(() => client.call('automation.dismiss_callback', { instance: item.id })); }}>忽略回调</button>
    </>}
    {isUnseen && <button type="button" className="btn btn-secondary tool-btn-sm" disabled={busy} onClick={() => void act(() => client.call('automation.mark_seen', { instance: item.id }))}>标为已读</button>}
    {onOpenSession && item.session && <button type="button" className={`btn tool-btn-sm ${needsAttention ? 'btn-primary' : 'btn-secondary'}`} disabled={busy} onClick={openSession}>{needsAttention ? '前往处理' : '查看会话'}</button>}
   </div>
  </article>;
 };
 const shownError = error || snap.error?.message || data?.error || '';
 const maxConcurrent = data?.max_concurrent ?? 1;
 const unseenCount = data?.unseen_count ?? 0;
 const activeDays = getWeekdays(spec);
 return <section data-automation-panel className="space-y-5">
  <div className="flex items-center gap-3">{headerAvatar}<p className="text-xs text-ink-faint">{maxConcurrent <= 1 ? '新建或修改后暂停，检查后再启用；自动化任务按顺序排队执行，不抢占正在运行的对话。' : `新建或修改后暂停，检查后再启用；最多同时运行 ${maxConcurrent} 个任务，超出自动排队。`}</p></div>
  {shownError && <p role="alert" className="tool-notice tool-notice-warning">{shownError}</p>}
  <form className="tool-card space-y-3 p-4" onSubmit={e => { e.preventDefault(); void save(); }}>
   <h2 className="font-medium text-ink">{editing ? '修改任务' : '新建任务'}</h2>
   <div className="grid gap-3 sm:grid-cols-2">
    <label className="grid gap-1.5 text-sm text-ink-soft">名称<input className={field} required maxLength={120} value={spec.name} onChange={e => setSpec({ ...spec, name: e.target.value })}/></label>
    <label className="grid gap-1.5 text-sm text-ink-soft">触发方式<select className={field} value={spec.kind} onChange={e => setSpec({ ...spec, kind: e.target.value as AutomationSpec['kind'], trusted_script: false })}>
     <option value="once">指定时间</option><option value="interval">固定间隔</option><option value="daily">每天</option><option value="weekly">每周（可多选）</option><option value="cron">Cron 表达式（5 字段）</option><option value="file">Reflect：文件变化</option><option value="script">Reflect：自定义 check / on_done</option>
    </select></label>
    {spec.kind === 'once' && <label className="grid gap-1.5 text-sm text-ink-soft">执行时间<input type="datetime-local" required className={field} onChange={e => setSpec({ ...spec, at: new Date(e.target.value).getTime() / 1000 })}/>{spec.at ? when(spec.at) : ''}</label>}
    {['interval', 'file', 'script'].includes(spec.kind) && <label className="grid gap-1.5 text-sm text-ink-soft">检查间隔（秒）<input type="number" required min={10} max={31536000} className={`${field} tabular-nums`} value={spec.interval ?? 120} onChange={e => setSpec({ ...spec, interval: Number(e.target.value) })}/></label>}
    {['daily', 'weekly'].includes(spec.kind) && <label className="grid gap-1.5 text-sm text-ink-soft">当地时间<input type="time" required className={`${field} tabular-nums`} value={spec.time ?? '09:00'} onChange={e => setSpec({ ...spec, time: e.target.value })}/></label>}
    {spec.kind === 'cron' && <div className="grid gap-1.5 text-sm text-ink-soft">
     <label className="grid gap-1.5">Cron（分 时 日 月 周）<input required maxLength={120} placeholder="0 9 * * 1-5" className={`${field} font-mono`} value={spec.cron ?? ''} onChange={e => setSpec({ ...spec, cron: e.target.value })}/></label>
     <div className="flex flex-wrap gap-1.5">
      {CRON_PRESETS.map(p => <button key={p.value} type="button" className="rounded border border-hairline bg-well px-2 py-0.5 text-[11px] text-ink-soft hover:text-ink" onClick={() => setSpec({ ...spec, cron: p.value })}>{p.label}</button>)}
     </div>
    </div>}
    {['daily', 'weekly', 'cron'].includes(spec.kind) && <label className="grid gap-1.5 text-sm text-ink-soft">IANA 时区<input required className={field} value={spec.timezone ?? 'UTC'} onChange={e => setSpec({ ...spec, timezone: e.target.value })}/></label>}
    {spec.kind === 'weekly' && <div className="grid gap-1.5 text-sm text-ink-soft sm:col-span-2" data-weekdays-picker>
     <span>重复星期</span>
     <div className="flex flex-wrap items-center gap-1.5">
      {DAY_LABELS.map((day, i) => {
       const active = activeDays.includes(i);
       return <button key={i} type="button" aria-pressed={active} data-weekday-btn={i} onClick={() => toggleWeekday(i)}
        className={`rounded-md border px-2.5 py-1 text-xs font-medium transition-colors ${active ? 'border-accent bg-accent-soft text-accent-ink' : 'border-hairline bg-well text-ink-soft hover:text-ink'}`}>
        周{day}
       </button>;
      })}
      <button type="button" className="ml-1 rounded border border-hairline px-2 py-1 text-[11px] text-ink-soft hover:text-ink" onClick={() => setSpec({ ...spec, weekdays: [0, 1, 2, 3, 4], weekday: 0 })}>工作日</button>
      <button type="button" className="rounded border border-hairline px-2 py-1 text-[11px] text-ink-soft hover:text-ink" onClick={() => setSpec({ ...spec, weekdays: [5, 6], weekday: 5 })}>周末</button>
     </div>
    </div>}
    {['file', 'script'].includes(spec.kind) && <label className="grid gap-1.5 text-sm text-ink-soft">工作区内相对路径<input required className={`${field} font-mono`} value={spec.path ?? ''} onChange={e => setSpec({ ...spec, path: e.target.value })}/></label>}
    <label className="grid gap-1.5 text-sm text-ink-soft">运行模式<select className={field} value={spec.mode} onChange={e => setSpec({ ...spec, mode: e.target.value as AutomationSpec['mode'] })}><option value="remind">提醒 / 手动启动</option><option value="auto">自动执行（禁用提问，可能产生费用）</option></select></label>
    <label className="grid gap-1.5 text-sm text-ink-soft">会话策略<select data-session-policy-select className={field} value={spec.session_policy ?? 'reuse'} onChange={e => setSpec({ ...spec, session_policy: e.target.value as 'reuse' | 'fresh' })}>
     <option value="reuse">复用专用会话（累积上下文）</option>
     <option value="fresh">每次新建隔离会话（防上下文污染）</option>
    </select></label>
    {spec.session_policy === 'fresh' && <label className="grid gap-1.5 text-sm text-ink-soft">保留隔离会话数<input data-keep-sessions-input type="number" required min={1} max={50} className={`${field} tabular-nums`} value={spec.keep_sessions ?? 5} onChange={e => setSpec({ ...spec, keep_sessions: Number(e.target.value) })}/></label>}
    <label className="grid gap-1.5 text-sm text-ink-soft">无人值守权限档位<select data-permission-profile-select className={field} value={spec.permission_profile ?? 'inherit'} onChange={e => setSpec({ ...spec, permission_profile: e.target.value as 'inherit' | 'readonly' | 'trusted' })}>
     <option value="inherit">继承源会话护栏</option>
     <option value="readonly">仅只读分析（禁止写入与执行工具）</option>
     <option value="trusted">护栏放权（允许常规工作区编辑）</option>
    </select></label>
    {modelOptions.length > 0 && <label className="grid gap-1.5 text-sm text-ink-soft">执行模型<select data-task-model-select className={field} value={spec.model_profile ?? ''} onChange={e => setSpec({ ...spec, model_profile: e.target.value || undefined, model_effort: undefined })}>
     <option value="">继承源会话模型</option>
     {modelOptions.map(m => <option key={m.id} value={m.id}>{m.id}{m.model && m.model !== m.id ? `（${m.model}）` : ''}</option>)}
    </select></label>}
    {selectedModelMeta && selectedModelMeta.efforts.length > 0 && <label className="grid gap-1.5 text-sm text-ink-soft">思考深度<select data-task-effort-select className={field} value={spec.model_effort ?? ''} onChange={e => setSpec({ ...spec, model_effort: e.target.value || undefined })}>
     <option value="">模型默认{selectedModelMeta.default_effort ? `（${selectedModelMeta.default_effort}）` : ''}</option>
     {selectedModelMeta.efforts.map(eff => <option key={eff} value={eff}>{eff}</option>)}
    </select></label>}
    <label className="grid gap-1.5 text-sm text-ink-soft">结果通知<select data-notify-on-select className={field} value={spec.notify_on ?? 'never'} onChange={e => {
     const nextMode = e.target.value as NonNullable<AutomationSpec['notify_on']>;
     setSpec({ ...spec, notify_on: nextMode, notify_desktop: nextMode !== 'never' ? (spec.notify_desktop || !spec.notify_webhook) : false });
    }}>
     <option value="never">不发送通知</option>
     <option value="failed">仅失败 / 需复核时通知</option>
     <option value="completed">仅完成时通知</option>
     <option value="always">每次结束均通知</option>
    </select></label>
    <label className="grid gap-1.5 text-sm text-ink-soft">每次最大步数<input required type="number" min={1} max={100} className={`${field} tabular-nums`} value={spec.max_steps} onChange={e => setSpec({ ...spec, max_steps: Number(e.target.value) })}/></label>
    <label className="grid gap-1.5 text-sm text-ink-soft">每次时限（秒）<input required type="number" min={10} max={1800} className={`${field} tabular-nums`} value={spec.time_budget} onChange={e => setSpec({ ...spec, time_budget: Number(e.target.value) })}/></label>
    {spec.notify_on && spec.notify_on !== 'never' && <div className="space-y-2 rounded-md border border-hairline bg-well p-3 text-xs text-ink sm:col-span-2" data-notify-options>
     <div className="flex flex-wrap gap-4">
      <label className="flex cursor-pointer items-center gap-2"><input type="checkbox" className="tool-checkbox" checked={!!spec.notify_desktop} onChange={e => setSpec({ ...spec, notify_desktop: e.target.checked })}/><span>发送桌面提示通知</span></label>
      <label className="flex cursor-pointer items-center gap-2"><input type="checkbox" className="tool-checkbox" checked={!!spec.suppress_noop} onChange={e => setSpec({ ...spec, suppress_noop: e.target.checked })}/><span>无异常静默（含 [NOOP] 或 HEARTBEAT_OK 时不打扰）</span></label>
     </div>
     <label className="grid gap-1 text-ink-soft">Webhook 推送地址（可选，POST JSON；失败可单独重试）<input data-notify-webhook-input type="url" maxLength={512} placeholder="https://example.com/webhook" className={`${field} font-mono`} value={spec.notify_webhook ?? ''} onChange={e => setSpec({ ...spec, notify_webhook: e.target.value })}/></label>
    </div>}
   </div>
   {preview && <div data-schedule-preview className={`rounded-md border px-3 py-2 text-xs tabular-nums ${preview.valid ? 'border-hairline bg-well text-ink-soft' : 'border-attention/60 bg-attention-soft text-attention'}`}>
    {preview.valid
     ? (preview.next_runs.length
       ? <>预计接下来 {preview.next_runs.length} 次触发：{preview.next_runs.map(ts => when(ts)).join(' · ')}</>
       : '该触发时间早于当前时刻，保存后不会再触发。')
     : <>时间规则无效：{preview.error}</>}
   </div>}
   <label className="grid gap-1.5 text-sm text-ink-soft">任务说明<textarea required maxLength={16000} rows={3} className={field} value={spec.prompt} onChange={e => setSpec({ ...spec, prompt: e.target.value })}/></label>
   {spec.kind === 'script' && <label className="flex cursor-pointer items-start gap-2.5 text-sm text-ink"><input type="checkbox" className="tool-checkbox mt-0.5" checked={!!spec.trusted_script} required onChange={e => setSpec({ ...spec, trusted_script: e.target.checked })}/><span>我信任此 Python 文件：它以当前用户权限执行，不是安全沙箱；check 应无副作用，on_done 可能重试。</span></label>}
   <div className="flex gap-2"><button type="submit" className="btn btn-primary" disabled={busy}>保存为暂停任务</button>{editing && <button type="button" className="btn btn-secondary" onClick={() => { setEditing(null); setSpec(initial()); }}>取消编辑</button>}</div>
  </form>
  <div className="space-y-3">{data?.tasks.map(task => {
   const targetInvalid = task.target_valid === false;
   const modelLabel = task.effective_model?.profile
    ? `${task.effective_model.profile}${task.effective_model.effort ? ` (${task.effective_model.effort})` : ''}`
    : null;
   const policyTags: string[] = [];
   if (task.spec.session_policy === 'fresh') policyTags.push(`每次新会话（留 ${task.spec.keep_sessions ?? 5}）`);
   if (task.spec.permission_profile && task.spec.permission_profile !== 'inherit') {
    policyTags.push(PERMISSION_LABELS[task.spec.permission_profile] ?? task.spec.permission_profile);
   }
   if (task.spec.notify_on && task.spec.notify_on !== 'never') {
    const ch: string[] = [];
    if (task.spec.notify_desktop) ch.push('桌面');
    if (task.spec.notify_webhook) ch.push('Webhook');
    policyTags.push(`${NOTIFY_LABELS[task.spec.notify_on] ?? task.spec.notify_on}${ch.length ? `(${ch.join('+')})` : ''}`);
   }
   const hasSkipOrMiss = Boolean(task.last_skipped_at || (task.missed_count && task.missed_count > 0));
   return <article key={task.id} className="tool-card space-y-2 p-4" data-automation-task={task.id}>
    <div className="flex flex-wrap items-center gap-2">
     <h3 className="font-medium text-ink">{task.spec.name} · {task.spec.enabled ? '已启用' : '已暂停'}</h3>
     {targetInvalid && <span data-target-invalid className="rounded-full bg-danger-soft px-2 py-0.5 text-[11px] font-medium text-danger">目标失效</span>}
    </div>
    <p className="text-sm text-ink-soft tabular-nums">{describeSchedule(task.spec)} · {task.spec.mode === 'auto' ? '自动执行' : '提醒'}{modelLabel ? ` · 模型 ${modelLabel}` : ''}{policyTags.length ? ` · ${policyTags.join(' · ')}` : ''} · {task.spec.max_steps} 步 / {task.spec.time_budget} 秒 · 下次：{when(task.due)}</p>
    {hasSkipOrMiss && <p data-task-observability className="text-xs text-ink-faint tabular-nums">
     {task.last_skipped_at ? `最近忙时跳过：${when(task.last_skipped_at)}` : ''}
     {task.last_skipped_at && task.missed_count ? ' · ' : ''}
     {task.missed_count ? `累计合并错过 ${task.missed_count} 次离线周期` : ''}
    </p>}
    <p className="whitespace-pre-wrap text-sm text-ink-soft">{task.spec.prompt}</p>
    {(task.error || task.target_issue) && <p role="alert" className="tool-notice tool-notice-danger mb-0">{task.error || task.target_issue}</p>}
    <div className="flex flex-wrap gap-2">
     <button type="button" className="btn btn-secondary tool-btn-sm" disabled={busy || targetInvalid} onClick={() => { if (window.confirm(buildRunNowConfirm(task))) void act(() => client.call('automation.run_now', { task: task.id, revision: task.revision })); }}>立即试跑</button>
     <button type="button" className="btn btn-secondary tool-btn-sm" disabled={busy} onClick={() => edit(task)}>编辑</button>
     <button type="button" className={`btn tool-btn-sm ${task.spec.enabled ? 'btn-secondary' : 'btn-primary'}`} disabled={busy || (!task.spec.enabled && targetInvalid)} onClick={() => { if (!task.spec.enabled && task.spec.mode === 'auto' && !window.confirm('启用后将自动调用模型并可能执行工具、产生费用。确认按卡片限额启用？')) return; void act(() => client.call('automation.enable', { task: task.id, revision: task.revision, enabled: !task.spec.enabled })); }}>{task.spec.enabled ? '暂停新触发' : '启用'}</button>
     <button type="button" className="btn tool-btn-danger-outline tool-btn-sm" disabled={busy} onClick={() => { if (!window.confirm(`确认删除自动化任务「${task.spec.name}」？空闲专用会话也将一并归档隐藏。`)) return; void act(async () => { await client.call('automation.delete', { task: task.id, revision: task.revision }); if (editing?.id === task.id) { setEditing(null); setSpec(initial()); } }); }}>删除</button>
    </div>
   </article>;
  })}</div>
  <section data-automation-actionable className="space-y-3">
   <div className="flex flex-wrap items-baseline justify-between gap-2">
    <h2 className="font-medium text-ink tabular-nums">待处理与进行中（{actionableTotal}）</h2>
    {actionable.length < actionableTotal && <span className="text-xs text-ink-faint tabular-nums">已加载 {actionable.length} / {actionableTotal} 条</span>}
   </div>
   {actionable.length ? actionable.map(renderInstance) : <p className="text-sm text-ink-faint">当前没有待处理提醒、运行中任务或失败回调。</p>}
   {actionableHasMore && <div><button type="button" className="btn btn-secondary tool-btn-sm" disabled={loadingMoreActionable || busy} onClick={() => void loadMoreActionable()}>{loadingMoreActionable ? '正在加载…' : '加载更多待处理'}</button></div>}
  </section>
  <section data-automation-history className="space-y-3">
   <div className="flex flex-wrap items-center justify-between gap-2">
    <div className="flex items-center gap-2">
     <h2 className="font-medium text-ink tabular-nums">最近历史（{historyItems.length}{historyHasMore ? '+' : ''}）</h2>
     {unseenCount > 0 && <span data-unseen-count className="rounded-full bg-accent-soft px-2 py-0.5 text-[11px] font-medium text-accent-ink tabular-nums">{unseenCount} 条未读</span>}
    </div>
    {unseenCount > 0 && <button type="button" className="btn btn-secondary tool-btn-sm" disabled={busy} onClick={() => void act(() => client.call('automation.mark_seen', {}))}>全部标为已读</button>}
   </div>
   {historyItems.length ? historyItems.map(renderInstance) : <p className="text-sm text-ink-faint">暂无已完成历史记录。</p>}
   {historyHasMore && <div><button type="button" className="btn btn-secondary tool-btn-sm" disabled={loadingMore || busy} onClick={() => void loadMoreHistory()}>{loadingMore ? '正在加载…' : '加载更早历史'}</button></div>}
  </section>
 </section>;
}
