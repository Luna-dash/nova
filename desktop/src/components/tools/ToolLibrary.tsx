import { useCallback, useEffect, useRef, useState } from 'react';
import type {
 MemoryEntryDetail,
 MemoryEntrySummary,
 MemoryHealth,
 MemoryJournalItem,
 MemoryMigrateResult,
 MemorySimilarItem,
 SidebarData,
} from '../../api';
import { getBridgeClient } from '../../bridge';
import {
 AgentAvatar,
 ArrowUpRight,
 Badge,
 Brain,
 Button,
 Check,
 Checkbox,
 ChevronRight,
 Clock3,
 EmptyState,
 ICON_STROKE_WIDTH,
 Input,
 Notice,
 Pencil,
 Plus,
 RefreshCw,
 Search,
 SegmentedControl,
 Select,
 Sparkles,
 Textarea,
 Trash2,
 X,
 resolveAgentAvatarRole,
} from '../ui';

export { EmptyState };

export function SearchField({
 value,
 onChange,
 placeholder,
 className = '',
}: {
 value: string;
 onChange: (value: string) => void;
 placeholder: string;
 className?: string;
}) {
 return <Input
  size="sm"
  type="search"
  aria-label={placeholder}
  placeholder={placeholder}
  value={value}
  onChange={e => onChange(e.target.value)}
  leadingIcon={<Search size={14} strokeWidth={ICON_STROKE_WIDTH} />}
  wrapperClassName={className}
  className="w-full"
 />;
}
const includes = (query: string, ...values: (string | undefined)[]) => values.join(' ').toLocaleLowerCase().includes(query.trim().toLocaleLowerCase());

export function PersonaLibrary({ personas }: { personas: NonNullable<SidebarData['personas']> }) {
 const [query, setQuery] = useState('');
 const [selected, setSelected] = useState('');
 const filtered = personas.filter(p => includes(query, p.name, p.description, p.id, p.source));
 const current = filtered.find(p => p.id === selected) ?? filtered[0];
 return <section className="tool-card tool-library" aria-label="角色库">
  <div className="tool-library-list">
   <div className="tool-library-search"><SearchField value={query} onChange={setQuery} placeholder="搜索角色名称、描述"/><p className="tool-caption">{filtered.length} / {personas.length} 个角色 · 只读预览</p></div>
   <div className="tool-resource-list">{filtered.map(p => <Button variant={current?.id === p.id ? 'secondary' : 'ghost'} key={p.id} aria-pressed={current?.id === p.id} onClick={() => setSelected(p.id)} className="tool-resource-row h-auto w-full justify-start px-2.5 py-2.5 text-left font-normal">
    <AgentAvatar role={resolveAgentAvatarRole(p.id)} size={34} status={p.error ? 'error' : 'idle'} />
    <span className="min-w-0 flex-1"><strong>{p.name}</strong><small>{p.error ? '配置异常' : p.description || p.id}</small></span>
    <ChevronRight size={14} strokeWidth={ICON_STROKE_WIDTH} />
   </Button>)}</div>
   {!filtered.length && <EmptyState className="tool-empty m-3" compact title={query ? '未找到匹配角色' : '角色库还是空的'}>{query ? '试试其他关键词。' : '配置角色后，可在这里预览它们的职责。'}</EmptyState>}
  </div>
  <article className="tool-library-detail" aria-label="角色详情">
   {current ? <><div className="tool-detail-heading"><AgentAvatar role={resolveAgentAvatarRole(current.id)} size={54} status={current.error ? 'error' : 'idle'} label={current.name} /><Badge tone={current.error ? 'warning' : 'success'} dot>{current.error ? '需要检查' : '已载入'}</Badge></div>
    <h2>{current.name}</h2><code className="tool-caption break-all">{current.id}</code>
    <h3>角色职责</h3><p className="tool-prose">{current.description || '此角色尚未提供描述。'}</p>
    {current.error && <Notice tone="warning" role="alert" className="mt-4">{current.error}</Notice>}
    <div className="tool-detail-meta"><span>配置来源</span><code>{current.source || '未提供'}</code></div>

   </> : <EmptyState className="tool-empty" title="暂无可预览的角色">角色描述与来源将在这里展示。</EmptyState>}
  </article>
 </section>;
}

const KIND_LABELS: Record<string, string> = {
 all: '全部',
 preference: '偏好',
 fact: '事实',
 playbook: '操作手册',
 project: '项目',
};
const BASIS_LABELS: Record<string, string> = {
 user: '用户明确',
 verified: '已验证',
 inferred: '推断',
};
const BODY_LIMITS: Record<string, number> = {
 fact: 3000,
 preference: 2000,
 project: 5000,
 playbook: 5000,
};
const SOFT_TOKEN_TARGETS: Record<string, number> = {
 fact: 900,
 preference: 600,
 project: 1500,
 playbook: 1500,
};
const PINNED_BODY_LIMIT = 300;
const PINNED_SOFT_TOKEN_TARGET = 250;

function estimateBodyTokens(text: string): number {
 if (!text) return 0;
 let ascii = 0;
 let nonAscii = 0;
 for (const ch of text) {
  if ((ch.codePointAt(0) ?? 0) < 128) ascii += 1;
  else nonAscii += 1;
 }
 return Math.max(1, Math.round(nonAscii * 1.3 + ascii * 0.3));
}
const ACTION_LABELS: Record<string, string> = {
 create: '新建',
 update: '更新',
 archive: '归档',
 restore: '恢复',
 delete: '删除',
 undo: '撤销',
};

function scopeDisplay(entry: { scope: string; workspace_name?: string }, workspaces?: Record<string, string>): string {
 if (entry.scope === 'global') return '全局';
 const name = entry.workspace_name || workspaces?.[entry.scope];
 return name ? `项目 · ${name}` : entry.scope;
}

type MemoryDraft = {
 mode: 'create' | 'edit';
 id: string;
 expectedSha256: string;
 kind: 'preference' | 'fact' | 'playbook' | 'project';
 scope: string;
 basis: 'user' | 'verified' | 'inferred';
 pinned: boolean;
 title: string;
 summary: string;
 tagsText: string;
 aliasesText: string;
 basisNote: string;
 validityCheck: string;
 validUntil: string;
 body: string;
};

function emptyDraft(): MemoryDraft {
 return {
  mode: 'create', id: '', expectedSha256: '',
  kind: 'preference', scope: 'global', basis: 'user', pinned: false,
  title: '', summary: '', tagsText: '', aliasesText: '',
  basisNote: '', validityCheck: '', validUntil: '', body: '',
 };
}

function draftFromDetail(entry: MemoryEntryDetail): MemoryDraft {
 return {
  mode: 'edit',
  id: entry.id,
  expectedSha256: entry.sha256,
  kind: entry.kind,
  scope: entry.scope,
  basis: entry.basis,
  pinned: Boolean(entry.pinned),
  title: entry.title,
  summary: entry.summary,
  tagsText: entry.tags.join(', '),
  aliasesText: (entry.aliases ?? []).join(', '),
  basisNote: entry.basis_note ?? '',
  validityCheck: entry.validity_check ?? '',
  validUntil: entry.valid_until ? entry.valid_until.slice(0, 10) : '',
  body: entry.body,
 };
}

export function MemoryManager({ session, onTidy, refreshNonce = 0 }: { session: string; onTidy?: () => Promise<void>; refreshNonce?: number }) {
 const [query, setQuery] = useState('');
 const [debouncedQuery, setDebouncedQuery] = useState('');
 const [kind, setKind] = useState<'all' | 'preference' | 'fact' | 'playbook' | 'project'>('all');
 const [scopeFilter, setScopeFilter] = useState<'all' | 'global' | 'project' | 'projects'>('all');
 const [includeArchived, setIncludeArchived] = useState(false);
 const [entries, setEntries] = useState<MemoryEntrySummary[]>([]);
 const [health, setHealth] = useState<MemoryHealth | null>(null);
 const [workspace, setWorkspace] = useState<string | null>(null);
 const [warning, setWarning] = useState('');
 const [loading, setLoading] = useState(true);
 const [error, setError] = useState('');

 const [selectedId, setSelectedId] = useState('');
 const [detailNonce, setDetailNonce] = useState(0);
 const [detail, setDetail] = useState<MemoryEntryDetail | null>(null);
 const [detailLoading, setDetailLoading] = useState(false);
 const workspaceRef = useRef<string | null>(null);
 const mountedRef = useRef(true);
 const listReqRef = useRef(0);
 const historyReqRef = useRef(0);

 const [draft, setDraft] = useState<MemoryDraft | null>(null);
 const draftInitialRef = useRef<string>('');
 const [similar, setSimilar] = useState<MemorySimilarItem[]>([]);
 const [saving, setSaving] = useState(false);
 const [formError, setFormError] = useState('');
 const [confirmArchive, setConfirmArchive] = useState(false);
 const [archiveReason, setArchiveReason] = useState('');
 const [archiveSupersededBy, setArchiveSupersededBy] = useState('');
 const [confirmDelete, setConfirmDelete] = useState(false);

 const [showHistory, setShowHistory] = useState(false);
 const [historyItems, setHistoryItems] = useState<MemoryJournalItem[]>([]);
 const [historyLoading, setHistoryLoading] = useState(false);

 const [migrationPreview, setMigrationPreview] = useState<MemoryMigrateResult | null>(null);
 const [migrating, setMigrating] = useState(false);
 const [tidying, setTidying] = useState(false);

 useEffect(() => {
  mountedRef.current = true;
  return () => { mountedRef.current = false; };
 }, []);

 useEffect(() => {
  if (!query.trim()) { setDebouncedQuery(''); return; }
  const timer = window.setTimeout(() => setDebouncedQuery(query), 220);
  return () => window.clearTimeout(timer);
 }, [query]);

 const openDraft = useCallback((next: MemoryDraft) => {
  draftInitialRef.current = JSON.stringify(next);
  setDraft(next);
 }, []);

 const confirmDiscardDraft = useCallback((): boolean => {
  if (!draft) return true;
  if (JSON.stringify(draft) === draftInitialRef.current) return true;
  return typeof window === 'undefined' || window.confirm('当前记忆编辑有未保存内容，确定放弃吗？');
 }, [draft]);

 const loadList = useCallback(async (keepId?: string) => {
  const reqId = ++listReqRef.current;
  setLoading(true);
  setError('');
  try {
   const effectiveScope = scopeFilter === 'project' && !workspaceRef.current ? 'projects' : scopeFilter;
   const res = await getBridgeClient().call('memory.list', {
    session: session || null,
    query: debouncedQuery.trim() || null,
    kind: kind === 'all' ? null : kind,
    scope: effectiveScope,
    include_archived: includeArchived,
    limit: 50,
   });
   if (!mountedRef.current || reqId !== listReqRef.current) return;
   const entriesList = res.entries as unknown as MemoryEntrySummary[];
   setEntries(entriesList);
   setHealth((res.health as unknown as MemoryHealth | null) ?? null);
   workspaceRef.current = res.workspace;
   setWorkspace(res.workspace);
   if (!res.workspace && scopeFilter === 'project') {
    setScopeFilter('all');
   }
   setWarning(res.warning);
   setSelectedId(prev => {
    const target = keepId ?? prev;
    if (target && entriesList.some(e => e.id === target)) return target;
    return entriesList[0]?.id ?? '';
   });
  } catch (e) {
   if (!mountedRef.current || reqId !== listReqRef.current) return;
   setError(String(e));
  } finally {
   if (mountedRef.current && reqId === listReqRef.current) setLoading(false);
  }
 }, [session, debouncedQuery, kind, scopeFilter, includeArchived]);

 const loadHistory = useCallback(async () => {
  const reqId = ++historyReqRef.current;
  setHistoryLoading(true);
  try {
   const res = await getBridgeClient().call('memory.history', { limit: 40, session: session || null });
   if (!mountedRef.current || reqId !== historyReqRef.current) return;
   setHistoryItems(res.history as unknown as MemoryJournalItem[]);
  } catch (e) {
   if (!mountedRef.current || reqId !== historyReqRef.current) return;
   setError(String(e));
  } finally {
   if (mountedRef.current && reqId === historyReqRef.current) setHistoryLoading(false);
  }
 }, [session]);

 const loadListRef = useRef(loadList);
 loadListRef.current = loadList;
 const loadHistoryRef = useRef(loadHistory);
 loadHistoryRef.current = loadHistory;
 const showHistoryRef = useRef(showHistory);
 showHistoryRef.current = showHistory;

 useEffect(() => { void loadList(); }, [loadList, refreshNonce]);
 useEffect(() => { if (showHistory) void loadHistory(); }, [showHistory, loadHistory, refreshNonce]);
 useEffect(() => {
  return getBridgeClient().subscribe({
   onEvent: evt => {
    if (evt.topic === 'memory') {
     void loadListRef.current();
     setDetailNonce(n => n + 1);
     if (showHistoryRef.current) void loadHistoryRef.current();
    }
   },
   onResync: () => {
    void loadListRef.current();
    setDetailNonce(n => n + 1);
    if (showHistoryRef.current) void loadHistoryRef.current();
   },
  });
 }, []);

 useEffect(() => {
  setConfirmArchive(false);
  setArchiveReason('');
  setArchiveSupersededBy('');
  setConfirmDelete(false);
  if (!selectedId) { setDetail(null); return; }
  let alive = true;
  setDetailLoading(true);
  void (async () => {
   try {
    const res = await getBridgeClient().call('memory.get', { id: selectedId, session: session || null });
    if (alive) setDetail(res.entry as unknown as MemoryEntryDetail);
   } catch (e) {
    if (alive) { setDetail(null); setError(String(e)); }
   } finally {
    if (alive) setDetailLoading(false);
   }
  })();
  return () => { alive = false; };
 }, [selectedId, session, detailNonce]);

 useEffect(() => {
  if (!draft || draft.title.trim().length < 2) { setSimilar([]); return; }
  let alive = true;
  const timer = window.setTimeout(() => {
   const tags = draft.tagsText.split(/[,，]/).map(t => t.trim()).filter(Boolean).slice(0, 6);
   const aliases = draft.aliasesText.split(/[,，]/).map(t => t.trim()).filter(Boolean).slice(0, 6);
   void getBridgeClient().call('memory.similar', {
    title: draft.title.trim(),
    summary: draft.summary.trim(),
    tags,
    aliases,
    exclude_id: draft.mode === 'edit' ? draft.id : null,
    session: session || null,
   }).then(res => { if (alive) setSimilar(res.similar as unknown as MemorySimilarItem[]); }).catch(() => { if (alive) setSimilar([]); });
  }, 280);
  return () => { alive = false; window.clearTimeout(timer); };
 }, [draft?.title, draft?.summary, draft?.tagsText, draft?.aliasesText, draft?.mode, draft?.id, session]);

 async function handleSave() {
  if (!draft || saving) return;
  setFormError('');
  const tags = draft.tagsText.split(/[,，]/).map(t => t.trim()).filter(Boolean).slice(0, 6);
  const aliases = draft.aliasesText.split(/[,，]/).map(t => t.trim()).filter(Boolean).slice(0, 6);
  if (!draft.title.trim()) { setFormError('请填写标题'); return; }
  if (!draft.summary.trim()) { setFormError('请填写摘要'); return; }
  if (!draft.body.trim()) { setFormError('请填写正文'); return; }
  if (draft.pinned && draft.body.trim().length > PINNED_BODY_LIMIT) {
   setFormError(`置顶条目正文不能超过 ${PINNED_BODY_LIMIT} 字`);
   return;
  }
  setSaving(true);
  try {
   const res = await getBridgeClient().call('memory.save', {
    action: draft.mode === 'create' ? 'create' : 'update',
    id: draft.id.trim() || null,
    expected_sha256: draft.mode === 'edit' ? draft.expectedSha256 : null,
    kind: draft.kind,
    scope: draft.scope,
    basis: draft.basis,
    pinned: draft.pinned,
    title: draft.title.trim(),
    summary: draft.summary.trim(),
    tags,
    aliases,
    basis_note: draft.basisNote.trim(),
    validity_check: draft.validityCheck.trim(),
    valid_until: draft.validUntil.trim(),
    body: draft.body,
    session: session || null,
   });
   const savedEntry = res.entry as unknown as MemoryEntryDetail;
   setDraft(null);
   setSimilar([]);
   setShowHistory(false);
   setDetail(savedEntry);
   setHealth(res.health as unknown as MemoryHealth);
   await loadList(savedEntry.id);
  } catch (e) {
   setFormError(String(e));
  } finally {
   setSaving(false);
  }
 }

 async function handleTogglePin() {
  if (!detail || detail.archived || saving) return;
  const nextPinned = !detail.pinned;
  if (nextPinned && detail.body.length > PINNED_BODY_LIMIT) {
   setFormError(`置顶条目正文不能超过 ${PINNED_BODY_LIMIT} 字（当前 ${detail.body.length} 字），请先编辑精简后再置顶。`);
   return;
  }
  setSaving(true);
  setFormError('');
  try {
   const res = await getBridgeClient().call('memory.save', {
    action: 'update',
    id: detail.id,
    expected_sha256: detail.sha256,
    pinned: nextPinned,
    session: session || null,
   });
   const savedEntry = res.entry as unknown as MemoryEntryDetail;
   setDetail(savedEntry);
   setHealth(res.health as unknown as MemoryHealth);
   await loadList(savedEntry.id);
  } catch (e) {
   setFormError(String(e));
  } finally {
   setSaving(false);
  }
 }

 async function handleArchive() {
  if (!detail || saving) return;
  setSaving(true);
  setFormError('');
  try {
   await getBridgeClient().call('memory.archive', {
    id: detail.id,
    expected_sha256: detail.sha256,
    reason: archiveReason.trim() || null,
    superseded_by: archiveSupersededBy || null,
    session: session || null,
   });
   setConfirmArchive(false);
   setArchiveReason('');
   setArchiveSupersededBy('');
   setDetail(null);
   await loadList();
   setDetailNonce(n => n + 1);
  } catch (e) {
   setFormError(String(e));
  } finally {
   setSaving(false);
  }
 }

 async function handleRestore() {
  if (!detail || !detail.archived || saving) return;
  setSaving(true);
  setFormError('');
  try {
   const res = await getBridgeClient().call('memory.restore', {
    id: detail.id,
    expected_sha256: detail.sha256,
    session: session || null,
   });
   const restoredEntry = res.entry as unknown as MemoryEntryDetail;
   setDetail(restoredEntry);
   setHealth(res.health as unknown as MemoryHealth);
   await loadList(restoredEntry.id);
  } catch (e) {
   setFormError(String(e));
  } finally {
   setSaving(false);
  }
 }

 async function handleDelete() {
  if (!detail || saving) return;
  setSaving(true);
  setFormError('');
  try {
   await getBridgeClient().call('memory.delete', {
    id: detail.id,
    expected_sha256: detail.sha256,
    confirmed: true,
    session: session || null,
   });
   setConfirmDelete(false);
   setDetail(null);
   await loadList();
   setDetailNonce(n => n + 1);
  } catch (e) {
   setFormError(String(e));
  } finally {
   setSaving(false);
  }
 }

 async function handleUndo(opId: string) {
  if (saving) return;
  setSaving(true);
  setError('');
  try {
   await getBridgeClient().call('memory.undo', { op_id: opId, session: session || null });
   await loadList();
   setDetailNonce(n => n + 1);
   await loadHistory();
  } catch (e) {
   setError(String(e));
  } finally {
   setSaving(false);
  }
 }

 async function handleTidyClick() {
  if (!onTidy || tidying) return;
  setTidying(true);
  setError('');
  try {
   await onTidy();
  } catch (e) {
   setError(String(e));
  } finally {
   setTidying(false);
  }
 }

 async function handleMigrate(apply: boolean) {
  if (migrating) return;
  setMigrating(true);
  setError('');
  try {
   const res = await getBridgeClient().call('memory.migrate', { apply, session: session || null });
   setHealth(res.health as unknown as MemoryHealth);
   if (apply) {
    setMigrationPreview(null);
    await loadList();
   } else {
    setMigrationPreview(res.migration as unknown as MemoryMigrateResult);
   }
  } catch (e) {
   setError(String(e));
  } finally {
   setMigrating(false);
  }
 }

 const bodyLimit = draft ? (draft.pinned ? PINNED_BODY_LIMIT : (health?.body_limits?.[draft.kind] ?? BODY_LIMITS[draft.kind] ?? 3000)) : 3000;
 const softTokenTarget = draft ? (draft.pinned ? (health?.soft_pinned_token_target ?? PINNED_SOFT_TOKEN_TARGET) : (health?.soft_token_targets?.[draft.kind] ?? SOFT_TOKEN_TARGETS[draft.kind] ?? 900)) : 900;
 const bodyTokens = draft ? estimateBodyTokens(draft.body) : 0;
 const expiredCount = health?.expired_entries?.length ?? 0;
 const overSoftCount = health?.over_soft_target?.length ?? 0;
 const staleCount = health?.stale_unused?.length ?? 0;
 const healthHint = health && (health.consider_tidy || overSoftCount > 0 || health.near_limit.length > 0 || health.possible_duplicates.length > 0 || expiredCount > 0 || staleCount > 0)
  ? [
     health.consider_tidy ? `活跃记忆 ${health.active_count} 条（建议上限 ${health.soft_limit} 条）` : '',
     expiredCount ? `${expiredCount} 条已过期需核对` : '',
     overSoftCount ? `${overSoftCount} 条超软目标建议精简` : '',
     health.near_limit.length ? `${health.near_limit.length} 条接近硬上限` : '',
     health.possible_duplicates.length ? `${health.possible_duplicates.length} 组疑似重复` : '',
     staleCount ? `${staleCount} 条长期未命中` : '',
    ].filter(Boolean).join(' · ')
  : '';
 const activeTargets = entries.filter(e => !e.archived && e.id !== detail?.id);

 return <section className="space-y-4" aria-label="个人记忆管理">
  <div className="tool-toolbar">
   <SegmentedControl<'all' | 'preference' | 'fact' | 'playbook' | 'project'>
    ariaLabel="记忆分类筛选"
    size="sm"
    value={kind}
    onChange={setKind}
    choices={[
     { value: 'all', label: '全部' },
     { value: 'preference', label: '偏好' },
     { value: 'fact', label: '事实' },
     { value: 'playbook', label: '手册' },
     { value: 'project', label: '项目' },
    ]}
   />
   <div className="flex flex-wrap items-center gap-2 ml-auto">
    <Select aria-label="作用域筛选" size="sm" value={scopeFilter} onChange={e => setScopeFilter(e.target.value as 'all' | 'global' | 'project' | 'projects')}>
     <option value="all">全部作用域</option>
     <option value="global">仅全局</option>
     {workspace && <option value="project">当前项目</option>}
     <option value="projects">所有项目</option>
    </Select>
    <SearchField value={query} onChange={setQuery} placeholder="搜索标题、别名、标签或正文" className="w-full sm:w-[220px]"/>
    <Checkbox checked={includeArchived} onChange={setIncludeArchived} label="含归档"/>
    <Button variant={showHistory ? 'secondary' : 'ghost'} size="sm" onClick={() => { if (!confirmDiscardDraft()) return; setDraft(null); setShowHistory(v => !v); }}>
     <Clock3 size={14} strokeWidth={ICON_STROKE_WIDTH}/>改动历史
    </Button>
    {onTidy && <Button variant="secondary" size="sm" disabled={tidying} onClick={() => void handleTidyClick()}>
     <Sparkles size={14} strokeWidth={ICON_STROKE_WIDTH}/>{tidying ? '发起中…' : '协同整理'}
    </Button>}
    <Button variant="primary" size="sm" onClick={() => { if (!confirmDiscardDraft()) return; setShowHistory(false); setFormError(''); openDraft(emptyDraft()); }}>
     <Plus size={14} strokeWidth={ICON_STROKE_WIDTH}/>新建记忆
    </Button>
   </div>
  </div>

  {error && <Notice tone="warning" role="alert">{error}</Notice>}
  {warning && health && health.legacy_files.length > 0 && <Notice
   tone="warning"
   role="status"
   action={migrationPreview
    ? <div className="flex items-center gap-2">
       <Button variant="primary" size="sm" disabled={migrating} onClick={() => void handleMigrate(true)}>确认备份并迁移（{migrationPreview.planned.length} 条）</Button>
       <Button variant="ghost" size="sm" disabled={migrating} onClick={() => setMigrationPreview(null)}>取消</Button>
      </div>
    : <Button variant="secondary" size="sm" disabled={migrating} onClick={() => void handleMigrate(false)}>预览无损迁移</Button>}
  >
   {warning}
   {migrationPreview && <p className="mt-1 text-[12px] opacity-85">将备份 {migrationPreview.legacy_files.length} 个旧文件至 `_legacy_backup/`，并生成 {migrationPreview.planned.length} 条原子记忆。</p>}
  </Notice>}
  {warning && (!health || !health.legacy_files.length) && <Notice tone="warning" role="status">{warning}</Notice>}
  {healthHint && <Notice
   tone="info"
   role="status"
   action={onTidy ? <Button variant="secondary" size="sm" disabled={tidying} onClick={() => void handleTidyClick()}>发起协同整理</Button> : undefined}
  >健康提示：{healthHint}。{!onTidy && '请先选择会话以发起协同整理，或在终端执行 `/memory tidy`。'}</Notice>}

  <section className="tool-card tool-library" aria-label="记忆列表与详情">
   <div className="tool-library-list">
    <div className="tool-library-search">
     <p className="tool-caption flex items-center justify-between gap-2">
      <span><Brain size={13} strokeWidth={ICON_STROKE_WIDTH} className="inline mr-1 align-text-bottom"/>{entries.length} 条结果{health ? ` · 活跃 ${health.active_count} / 置顶 ${health.pinned_count ?? 0} / 归档 ${health.archived_count}` : ''}</span>
      {loading && <span>加载中…</span>}
     </p>
    </div>
    <div className="tool-resource-list">
     {entries.map(item => <Button
      key={item.id}
      variant={!draft && !showHistory && selectedId === item.id ? 'secondary' : 'ghost'}
      aria-pressed={!draft && !showHistory && selectedId === item.id}
      onClick={() => { if (!confirmDiscardDraft()) return; setShowHistory(false); setDraft(null); setFormError(''); setSelectedId(item.id); }}
      className="tool-resource-row h-auto w-full justify-start px-3 py-2.5 text-left font-normal"
     >
      <span className="min-w-0 flex-1">
       <span className="flex items-center gap-1.5 flex-wrap">
        <strong className="truncate">{item.title}</strong>
        {item.pinned && <Badge tone="selected">置顶</Badge>}
        <Badge tone="neutral">{KIND_LABELS[item.kind] ?? item.kind}</Badge>
        {item.scope !== 'global' && <Badge tone="selected">{scopeDisplay(item, health?.workspaces)}</Badge>}
        {item.applicability === 'expired' && <Badge tone="warning">已过期</Badge>}
        {item.applicability === 'recheck' && <Badge tone="neutral">用前核对</Badge>}
        {item.archived && <Badge tone="warning">已归档</Badge>}
       </span>
       <small className="mt-0.5 block truncate">{item.snippet || item.summary}</small>
      </span>
      <ChevronRight size={14} strokeWidth={ICON_STROKE_WIDTH}/>
     </Button>)}
    </div>
    {!loading && !entries.length && <EmptyState className="tool-empty m-3" compact title={query || kind !== 'all' || scopeFilter !== 'all' ? '没有匹配的记忆' : '还没有个人记忆'}>
     {query || kind !== 'all' || scopeFilter !== 'all' ? '试试清空关键词或切换筛选条件。' : '点击右上角“新建记忆”录入长期偏好与事实。'}
    </EmptyState>}
   </div>

   <article className="tool-library-detail" aria-label="记忆详情">
    {showHistory ? <div className="space-y-4">
     <div className="flex items-center justify-between gap-2">
      <h2>改动历史与撤销</h2>
      <div className="flex items-center gap-2">
       <Button variant="ghost" size="sm" disabled={historyLoading} onClick={() => void loadHistory()}><RefreshCw size={13} strokeWidth={ICON_STROKE_WIDTH}/>刷新</Button>
       <Button variant="ghost" size="sm" onClick={() => setShowHistory(false)}><X size={14} strokeWidth={ICON_STROKE_WIDTH}/>关闭</Button>
      </div>
     </div>
     {historyLoading ? <div role="status" className="tool-loading"><span/>正在载入改动历史…</div>
      : historyItems.length ? <div className="divide-y divide-hairline">
       {historyItems.map(op => <div key={op.op_id} className="py-3 space-y-1.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
         <div className="flex flex-wrap items-center gap-1.5 min-w-0">
          <Badge tone={op.action === 'delete' || op.action === 'archive' ? 'warning' : op.action === 'undo' ? 'selected' : 'neutral'}>{ACTION_LABELS[op.action] ?? op.action}</Badge>
          <strong className="text-[13px] truncate">{op.title || op.id}</strong>
          <code className="tool-caption">{op.id}</code>
          <span className="tool-caption">· {op.actor === 'user' ? '用户' : '助手'} · {op.timestamp}</span>
         </div>
         {op.can_undo && <Button variant="secondary" size="sm" disabled={saving} onClick={() => void handleUndo(op.op_id)}>撤销此改动</Button>}
        </div>
        {op.reason && <p className="text-[12px] text-ink-faint">原因：{op.reason}</p>}
        {op.diff && <details className="text-[11.5px] text-ink-faint">
         <summary className="cursor-pointer select-none">查看变更 Diff</summary>
         <pre className="mt-1 max-h-48 overflow-auto rounded border border-hairline p-2 font-mono text-[11px] whitespace-pre-wrap">{op.diff}</pre>
        </details>}
       </div>)}
      </div>
      : <EmptyState className="tool-empty" title="还没有改动记录">之后每次新建、编辑、归档、恢复或删除都会自动留档，并支持单步撤销。</EmptyState>}
    </div>
    : draft ? <form className="space-y-4" onSubmit={e => { e.preventDefault(); void handleSave(); }}>
     <div className="flex items-center justify-between gap-2">
      <h2>{draft.mode === 'create' ? '新建记忆' : '编辑记忆'}</h2>
      <Button type="button" variant="ghost" size="sm" onClick={() => { if (!confirmDiscardDraft()) return; setDraft(null); setSimilar([]); setFormError(''); }}><X size={14} strokeWidth={ICON_STROKE_WIDTH}/>取消</Button>
     </div>
     {formError && <Notice tone="warning" role="alert">{formError}</Notice>}
     {similar.length > 0 && <Notice tone="info" role="status">
      发现相似已有记忆，建议优先更新已有条目：
      <div className="mt-1 flex flex-wrap gap-1.5">
       {similar.map(item => <Button key={item.id} type="button" variant="ghost" size="sm" onClick={() => { if (!confirmDiscardDraft()) return; setDraft(null); setSimilar([]); setSelectedId(item.id); }}>
        {item.title} <ArrowUpRight size={12} strokeWidth={ICON_STROKE_WIDTH}/>
       </Button>)}
      </div>
     </Notice>}
     <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
      <label className="block space-y-1 text-[12px] text-ink-faint">
       <span>标题 *</span>
       <Input size="sm" value={draft.title} maxLength={120} placeholder="简明标题" onChange={e => setDraft({...draft, title: e.target.value})}/>
      </label>
      <label className="block space-y-1 text-[12px] text-ink-faint">
       <span>类型</span>
       <Select size="sm" value={draft.kind} onChange={e => {
        const nextKind = e.target.value as MemoryDraft['kind'];
        const nextScope = draft.mode === 'create' && nextKind === 'project' && workspace ? 'project' : draft.scope;
        setDraft({...draft, kind: nextKind, scope: nextScope});
       }}>
        <option value="preference">偏好 (preference)</option>
        <option value="fact">事实 (fact)</option>
        <option value="playbook">操作手册 (playbook)</option>
        <option value="project">项目 (project)</option>
       </Select>
      </label>
      <label className="block space-y-1 text-[12px] text-ink-faint">
       <span>作用域</span>
       <Select size="sm" disabled={draft.mode === 'edit'} value={draft.scope} onChange={e => setDraft({...draft, scope: e.target.value})}>
        <option value="global">全局 (global)</option>
        {draft.scope.startsWith('project:') && <option value={draft.scope}>{scopeDisplay({ scope: draft.scope }, health?.workspaces)}</option>}
        <option value="project" disabled={!workspace}>当前项目工作区{workspace ? '' : '（需先打开会话）'}</option>
       </Select>
      </label>
      <label className="block space-y-1 text-[12px] text-ink-faint">
       <span>依据</span>
       <Select size="sm" value={draft.basis} onChange={e => setDraft({...draft, basis: e.target.value as MemoryDraft['basis']})}>
        <option value="user">用户明确 (user)</option>
        <option value="verified">已验证 (verified)</option>
        <option value="inferred">推断 (inferred)</option>
       </Select>
      </label>
     </div>
     <div className="flex flex-wrap items-center gap-4">
      <Checkbox checked={draft.pinned} onChange={pinned => setDraft({...draft, pinned})} label={`置顶常驻直出（正文 ≤ ${PINNED_BODY_LIMIT} 字，最多 ${health?.pinned_limit ?? 6} 条）`}/>
     </div>
     <label className="block space-y-1 text-[12px] text-ink-faint">
      <span>摘要 *（≤ 120 字，进入目录索引）</span>
      <Input size="sm" value={draft.summary} maxLength={120} placeholder="一句话概括何时适用与核心结论" onChange={e => setDraft({...draft, summary: e.target.value})}/>
     </label>
     <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
      <label className="block space-y-1 text-[12px] text-ink-faint">
       <span>标签（逗号分隔，最多 6 个）</span>
       <Input size="sm" value={draft.tagsText} placeholder="git, windows, style" onChange={e => setDraft({...draft, tagsText: e.target.value})}/>
      </label>
      <label className="block space-y-1 text-[12px] text-ink-faint">
       <span>别名 / 同义词（逗号分隔，提升召回）</span>
       <Input size="sm" value={draft.aliasesText} placeholder="梯子, socks5, 端口" onChange={e => setDraft({...draft, aliasesText: e.target.value})}/>
      </label>
      <label className="block space-y-1 text-[12px] text-ink-faint">
       <span>依据出处（可选，≤ 200 字）</span>
       <Input size="sm" value={draft.basisNote} maxLength={200} placeholder="如：用户口头约定 / 实测 settings.toml" onChange={e => setDraft({...draft, basisNote: e.target.value})}/>
      </label>
      <label className="block space-y-1 text-[12px] text-ink-faint">
       <span>{draft.mode === 'create' ? '条目 ID（留空自动生成）' : '条目 ID'}</span>
       <Input size="sm" value={draft.id} disabled={draft.mode === 'edit'} placeholder="例如 pref-response-style" onChange={e => setDraft({...draft, id: e.target.value})}/>
      </label>
      <label className="block space-y-1 text-[12px] text-ink-faint">
       <span>用前复核条件（可选，易变事实填写）</span>
       <Input size="sm" value={draft.validityCheck} maxLength={200} placeholder="如：依赖前核对当前监听端口" onChange={e => setDraft({...draft, validityCheck: e.target.value})}/>
      </label>
      <label className="block space-y-1 text-[12px] text-ink-faint">
       <span>有效期至（可选，过期仅标提醒不自动删除）</span>
       <Input size="sm" type="date" value={draft.validUntil} onChange={e => setDraft({...draft, validUntil: e.target.value})}/>
      </label>
     </div>
     <label className="block space-y-1 text-[12px] text-ink-faint">
      <span className="flex items-center justify-between">
       <span>正文 *（禁止保存明文密钥/密码）</span>
       <span className="tabular-nums">
        约 {bodyTokens} / {softTokenTarget} tok
        {bodyTokens > softTokenTarget ? '（超软目标，建议精简）' : ''} · {draft.body.length} / {bodyLimit} 字符
       </span>
      </span>
      <Textarea rows={9} value={draft.body} maxLength={bodyLimit} placeholder="直接写可复用的事实、偏好或步骤，避免过程流水。" onChange={e => setDraft({...draft, body: e.target.value})}/>
     </label>
     <div className="flex items-center justify-end gap-2 pt-2">
      <Button type="button" variant="secondary" size="sm" disabled={saving} onClick={() => { if (!confirmDiscardDraft()) return; setDraft(null); setSimilar([]); setFormError(''); }}>取消</Button>
      <Button type="submit" variant="primary" size="sm" disabled={saving}><Check size={14} strokeWidth={ICON_STROKE_WIDTH}/>{saving ? '保存中…' : '保存'}</Button>
     </div>
    </form>
    : detailLoading ? <div role="status" className="tool-loading"><span/>正在读取正文…</div>
    : detail ? <div className="space-y-4">
     <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0 flex-1">
       <div className="flex flex-wrap items-center gap-1.5 mb-2">
        {detail.pinned && <Badge tone="selected">置顶</Badge>}
        <Badge tone="neutral">{KIND_LABELS[detail.kind] ?? detail.kind}</Badge>
        <Badge tone={detail.scope === 'global' ? 'neutral' : 'selected'}>{scopeDisplay(detail, health?.workspaces)}</Badge>
        <Badge tone="neutral">{BASIS_LABELS[detail.basis] ?? detail.basis}</Badge>
        {detail.applicability === 'expired' && <Badge tone="warning">已过期</Badge>}
        {detail.applicability === 'recheck' && <Badge tone="neutral">用前核对</Badge>}
        {detail.archived && <Badge tone="warning">已归档</Badge>}
       </div>
       <h2>{detail.title}</h2>
       <code className="tool-caption break-all">{detail.id}</code>
      </div>
      {!detail.archived ? <div className="flex flex-wrap items-center gap-2">
       <Button variant="ghost" size="sm" disabled={saving} onClick={() => void handleTogglePin()}>
        {detail.pinned ? '取消置顶' : '置顶'}
       </Button>
       <Button variant="secondary" size="sm" onClick={() => { setFormError(''); openDraft(draftFromDetail(detail)); }}>
        <Pencil size={13} strokeWidth={ICON_STROKE_WIDTH}/>编辑
       </Button>
       <Button variant="ghost" size="sm" onClick={() => setConfirmArchive(v => !v)}>
        <Trash2 size={13} strokeWidth={ICON_STROKE_WIDTH}/>归档
       </Button>
      </div> : <div className="flex flex-wrap items-center gap-2">
       <Button variant="secondary" size="sm" disabled={saving} onClick={() => void handleRestore()}>恢复生效</Button>
       {confirmDelete ? <>
        <Button variant="danger" size="sm" disabled={saving} onClick={() => void handleDelete()}>确认彻底删除</Button>
        <Button variant="ghost" size="sm" disabled={saving} onClick={() => setConfirmDelete(false)}>取消</Button>
       </> : <Button variant="ghost" size="sm" onClick={() => setConfirmDelete(true)}>
        <Trash2 size={13} strokeWidth={ICON_STROKE_WIDTH}/>彻底删除
       </Button>}
      </div>}
     </div>
     {confirmArchive && !detail.archived && <div className="rounded border border-hairline p-3 space-y-2.5 bg-surface-muted/40">
      <p className="text-[12.5px] text-ink-soft">归档后条目移入 `_archive/`，不再进入活跃目录，随时可恢复或在改动历史中撤销。</p>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
       <Input size="sm" value={archiveReason} maxLength={300} placeholder="归档原因（可选）" onChange={e => setArchiveReason(e.target.value)}/>
       <Select size="sm" value={archiveSupersededBy} onChange={e => setArchiveSupersededBy(e.target.value)}>
        <option value="">替代条目（可选）</option>
        {activeTargets.map(item => <option key={item.id} value={item.id}>{item.title} ({item.id})</option>)}
       </Select>
      </div>
      <div className="flex items-center justify-end gap-2">
       <Button variant="ghost" size="sm" disabled={saving} onClick={() => setConfirmArchive(false)}>取消</Button>
       <Button variant="danger" size="sm" disabled={saving} onClick={() => void handleArchive()}>确认归档</Button>
      </div>
     </div>}
     {confirmDelete && detail.archived && <Notice tone="warning" role="status">彻底删除将移除磁盘文件；如误删，仍可在「改动历史」中一键撤销恢复。</Notice>}
     {formError && <Notice tone="warning" role="alert">{formError}</Notice>}
     {detail.superseded_by && <Notice tone="info" role="status" action={<Button variant="ghost" size="sm" onClick={() => setSelectedId(detail.superseded_by!)}>查看替代条目 <ArrowUpRight size={12} strokeWidth={ICON_STROKE_WIDTH}/></Button>}>
      该条目已被 <code>{detail.superseded_by}</code> 替代。
     </Notice>}
     {detail.applicability === 'expired' && <Notice tone="warning" role="status">该条目已过有效期（{detail.valid_until}），仅作历史线索，使用前请核实现状。</Notice>}
     {detail.validity_check && <p className="text-[12.5px] text-ink-faint">用前复核：{detail.validity_check}</p>}
     {detail.basis_note && <p className="text-[12.5px] text-ink-faint">依据出处：{detail.basis_note}</p>}
     <p className="text-[13px] text-ink-faint">{detail.summary}</p>
     {(detail.tags.length > 0 || (detail.aliases?.length ?? 0) > 0) && <div className="tool-tags">
      {detail.tags.map(tag => <span key={tag}>#{tag}</span>)}
      {(detail.aliases ?? []).map(alias => <span key={`alias-${alias}`}>≈{alias}</span>)}
     </div>}
     <div className="border-t border-hairline pt-4">
      <pre className="whitespace-pre-wrap break-words font-sans text-[13.5px] leading-relaxed text-ink-soft">{detail.body}</pre>
     </div>
     <div className="tool-detail-meta flex flex-wrap gap-x-4 gap-y-1">
      <span>最近更新 <code>{detail.updated_at}</code></span>
      <span>模型读取 <code>{detail.hit_count ?? 0} 次</code>{detail.last_used_at ? `（最近 ${detail.last_used_at}）` : ''}</span>
      {detail.valid_until && <span>有效期至 <code>{detail.valid_until}</code></span>}
     </div>
    </div>
    : <EmptyState className="tool-empty" title="选择一条记忆查看详情">在左侧浏览或搜索记忆条目，也可以点击右上角新建或查看改动历史。</EmptyState>}
   </article>
  </section>
 </section>;
}
