/** Kiki Sidebar row / RenameDialog presentation, adapted to NOVA's durable sessions. */
import { useEffect, useLayoutEffect, useRef, useState, type CSSProperties } from 'react';
import { createPortal } from 'react-dom';
import type { Session } from '../../api';
import {
 Badge,
 Button,
 Checkbox,
 Circle,
 CircleAlert,
 CircleCheck,
 CirclePause,
 DialogFrame,
 IconButton,
 Input,
 LoaderCircle,
 MoreHorizontal,
 Notice,
 Pencil,
 Pin,
 PinOff,
 POPOVER_SURFACE_CLASS,
 Search,
 Trash2,
 X,
 ICON_STROKE_WIDTH,
} from '../ui';

import { sessionLabel, sessionNeedsAttention, sessionSections, sessionStatus } from './sessionListModel';
export { sessionLabel } from './sessionListModel';

export function SessionList({
 sessions, selected, onSelect, onRename, onDelete, onPin, onOpenTrash,
 query: controlledQuery, onQueryChange, hasMore = false, loadingMore = false, onLoadMore,
}: {
 sessions: Session[]; selected: string;
 onSelect: (id: string) => void; onRename: (id: string, title: string) => Promise<void>;
 onDelete: (id: string, permanent?: boolean) => Promise<void>;
 onPin?: (id: string, pinned: boolean) => Promise<void>;
 onOpenTrash?: () => void;
 query?: string;
 onQueryChange?: (nextQuery: string) => void;
 hasMore?: boolean;
 loadingMore?: boolean;
 onLoadMore?: () => void | Promise<void>;
}) {
 const [menu, setMenu] = useState('');
 const [localQuery, setLocalQuery] = useState('');
 const query = controlledQuery !== undefined ? controlledQuery : localQuery;
 const setQuery = (next: string) => {
  if (onQueryChange) onQueryChange(next);
  else setLocalQuery(next);
 };
 const { attention, pinned, groups } = sessionSections(sessions, query);
 const [editing, setEditing] = useState<Session | null>(null);
 const [deleting, setDeleting] = useState<Session | null>(null);
 const [menuPlacement, setMenuPlacement] = useState<CSSProperties | undefined>(undefined);
 const trigger = useRef<HTMLButtonElement | null>(null);
 const menuRef = useRef<HTMLDivElement | null>(null);
 const activeMenuSession = menu ? sessions.find(s => s.id === menu) ?? null : null;
 const sidebarOwner = activeMenuSession && trigger.current?.closest('[data-session-sidebar]') ? 'session-sidebar' : undefined;
 useEffect(() => {
  if (!menu) return;
  const close = (event: PointerEvent) => {
   if (!(event.target as Element).closest('[data-session-menu], [data-session-menu-panel]')) setMenu('');
  };
  const onFocusIn = (event: FocusEvent) => {
   const target = event.target as Node | null;
   if (!target) return;
   if (trigger.current?.closest('[data-session-menu]')?.contains(target)) return;
   if (menuRef.current?.contains(target)) return;
   setMenu('');
  };
  const onDismissPortals = () => { setMenu(''); };
  const escape = (event: KeyboardEvent) => {
   if (event.key !== 'Escape') return;
   if (document.querySelector('[role="dialog"][aria-modal="true"], [role="alertdialog"][aria-modal="true"], dialog[open][aria-modal="true"]')) return;
   event.preventDefault();
   event.stopPropagation();
   setMenu('');
   trigger.current?.focus();
  };
  const triggerNode = trigger.current;
  let resizeObserver: ResizeObserver | undefined;
  if (triggerNode && typeof ResizeObserver !== 'undefined') {
   resizeObserver = new ResizeObserver(() => {
    if (!triggerNode.isConnected || !triggerNode.getClientRects().length) setMenu('');
   });
   resizeObserver.observe(triggerNode);
  }
  document.addEventListener('pointerdown', close);
  document.addEventListener('focusin', onFocusIn);
  document.addEventListener('keydown', escape, true);
  window.addEventListener('nova-dismiss-portals', onDismissPortals);
  return () => {
   document.removeEventListener('pointerdown', close);
   document.removeEventListener('focusin', onFocusIn);
   document.removeEventListener('keydown', escape, true);
   window.removeEventListener('nova-dismiss-portals', onDismissPortals);
   resizeObserver?.disconnect();
  };
 }, [menu]);
 useLayoutEffect(() => {
  if (!menu) { setMenuPlacement(undefined); return; }
  const position = () => {
   const rect = trigger.current?.getBoundingClientRect();
   if (!rect) return;
   const menuH = menuRef.current?.offsetHeight || 88;
   const below = window.innerHeight - rect.bottom - 8;
   const above = rect.top - 8;
   const openDown = below >= menuH || below >= above;
   const right = Math.max(8, window.innerWidth - rect.right);
   setMenuPlacement({
    position: 'fixed',
    right,
    ...(openDown ? { top: rect.bottom + 4 } : { bottom: window.innerHeight - rect.top + 4 }),
    zIndex: 50,
   });
  };
  position();
  if (menuRef.current && !menuRef.current.contains(document.activeElement)) {
   menuRef.current.querySelector<HTMLButtonElement>('[role="menuitem"]:not(:disabled)')?.focus();
  }
  window.addEventListener('resize', position);
  window.addEventListener('scroll', position, true);
  return () => { window.removeEventListener('resize', position); window.removeEventListener('scroll', position, true); };
 }, [menu]);
 const renderRow = (session: Session, showStatusChip = false) => {
  const meta = sessionStatus(session.status);
  const active = selected === session.id;
  return <div key={session.id} data-session-row={session.id} data-selected={active ? 'true' : undefined}
   className={`row-interactive group relative mb-0.5 flex items-center rounded-lg text-[13px] ${active ? 'font-medium text-ink' : 'text-ink-soft hover:text-ink'}`}>
   <button type="button" aria-current={active ? 'page' : undefined} title={session.workspace}
    onClick={() => onSelect(session.id)} className="min-w-0 flex-1 rounded-lg py-2 pl-2.5 pr-1 text-left">
    <span className="flex min-w-0 items-center gap-2">
     <StatusMark status={session.status}/>
     <span className="min-w-0 flex-1 truncate">{sessionLabel(session)}</span>
     {showStatusChip && <span className="shrink-0 rounded bg-attention-soft px-1.5 py-0.5 text-[10px] font-medium text-attention">{meta.label}</span>}
    </span>
   </button>
   <div data-session-menu className="mr-1 shrink-0">
    <IconButton size="sm" variant="ghost" aria-label={`会话操作：${sessionLabel(session)}`} aria-haspopup="menu" aria-expanded={menu === session.id}
     icon={<MoreHorizontal size={15} strokeWidth={ICON_STROKE_WIDTH}/>}
     className={menu === session.id ? 'opacity-100' : 'opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 max-[959px]:opacity-100'}
     onClick={event => { trigger.current = event.currentTarget; setMenu(menu === session.id ? '' : session.id); }}/>
   </div>
  </div>;
 };
 return <>
  <Input size="sm" type="search" data-session-search aria-label="搜索会话" aria-keyshortcuts="Control+K" placeholder="搜索会话  Ctrl K" value={query}
   wrapperClassName="mx-3 mt-1.5 shrink-0"
   className="h-8 border-transparent bg-ink/[0.045] shadow-none focus:border-selected-ink/50 focus:bg-panel [&::-webkit-search-cancel-button]:hidden"
   leadingIcon={<Search size={13} strokeWidth={ICON_STROKE_WIDTH}/>}
   trailingSlot={query ? <IconButton size="xs" variant="ghost" aria-label="清除搜索" icon={<X size={12} strokeWidth={ICON_STROKE_WIDTH}/>} onClick={() => setQuery('')}/> : undefined}
   onChange={event => { setQuery(event.target.value); setMenu(''); }}
   onKeyDown={event => { if (event.key === 'Escape' && query) { event.stopPropagation(); setQuery(''); } }}/>
  <div data-sidebar-session-list className="mt-2 min-h-[120px] flex-1 overflow-y-auto px-2 pb-2">
   {!attention.length && !pinned.length && !groups.length && <p role="status" className="px-2.5 py-4 text-[12px] text-ink-faint">{query.trim() ? '没有匹配的会话' : '暂无会话'}</p>}
   {!!attention.length && <section aria-label="需要你" data-session-attention className="mb-1.5 rounded-xl bg-attention/[0.065] p-1">
    <h3 className="flex items-center justify-between px-2 pb-1 pt-1 text-[11px] font-medium text-attention">
     <span>需要你</span>
     <Badge tone="accent" size="sm" className="tabular-nums">{attention.length}</Badge>
    </h3>
    {attention.map(session => renderRow(session, true))}
   </section>}
   {!!pinned.length && <section aria-label="已置顶" data-session-pinned className="mb-1">
    <h3 className="flex items-center gap-1 px-2.5 pb-1 pt-2 text-[11px] font-medium text-ink-faint">
     <Pin size={11} strokeWidth={ICON_STROKE_WIDTH} aria-hidden/>
     <span>已置顶</span>
    </h3>
    {pinned.map(session => renderRow(session, sessionNeedsAttention(session.status)))}
   </section>}
   {groups.map(group => <section key={group.label} aria-label={group.label}>
    <h3 className="px-2.5 pb-1 pt-3 text-[11px] font-medium text-ink-faint">{group.label}</h3>
    {group.sessions.map(session => renderRow(session, sessionNeedsAttention(session.status)))}
   </section>)}
   {hasMore && onLoadMore && (
    <div className="px-1 pt-2">
     <button type="button" data-session-load-more disabled={loadingMore} onClick={() => { void onLoadMore(); }}
      className="row-interactive flex h-8 w-full items-center justify-center rounded-lg text-[12px] text-ink-faint hover:text-ink disabled:opacity-50">
      {loadingMore ? '正在加载更多会话…' : '加载更多会话'}
     </button>
    </div>
   )}
  </div>
  {onOpenTrash && (
   <div className="shrink-0 px-2 pb-1.5">
    <button type="button" data-open-trash onClick={onOpenTrash}
     className="row-interactive flex h-7 w-full items-center gap-1.5 rounded-[7px] px-2 text-left text-[11.5px] text-ink-faint hover:text-ink">
     <Trash2 size={12} strokeWidth={ICON_STROKE_WIDTH}/>
     <span>回收站</span>
    </button>
   </div>
  )}
  {activeMenuSession && createPortal(<div ref={menuRef} data-session-menu-panel data-portal-owner={sidebarOwner} role="menu" aria-label="会话操作"
   style={menuPlacement ?? { position: 'fixed', right: 8, top: 0, zIndex: 50 }}
   className={`p-1 ${POPOVER_SURFACE_CLASS}`}
   onKeyDown={event => {
    const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)'));
    const cur = items.indexOf(document.activeElement as HTMLButtonElement);
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
     event.preventDefault();
     if (items.length) items[(cur + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length].focus();
    } else if (event.key === 'Home') {
     event.preventDefault();
     items[0]?.focus();
    } else if (event.key === 'End') {
     event.preventDefault();
     items.at(-1)?.focus();
    } else if (event.key === 'Tab') {
     event.preventDefault();
     setMenu('');
     trigger.current?.focus();
    }
   }}>
   {onPin && (
    <button type="button" role="menuitem" className="flex w-full items-center gap-2 rounded-[6px] px-3 py-2 text-[13px] text-ink hover:bg-hover focus-visible:outline-2 focus-visible:outline-selected-ink"
     onClick={() => { setMenu(''); void onPin(activeMenuSession.id, !activeMenuSession.pinned_at); }}>
     {activeMenuSession.pinned_at ? <PinOff size={14} strokeWidth={ICON_STROKE_WIDTH}/> : <Pin size={14} strokeWidth={ICON_STROKE_WIDTH}/>}
     {activeMenuSession.pinned_at ? '取消置顶' : '置顶保护'}
    </button>
   )}
   <button type="button" role="menuitem" autoFocus={!onPin} className="flex w-full items-center gap-2 rounded-[6px] px-3 py-2 text-[13px] text-ink hover:bg-hover focus-visible:outline-2 focus-visible:outline-selected-ink"
    onClick={() => { setMenu(''); setEditing(activeMenuSession); }}><Pencil size={14} strokeWidth={ICON_STROKE_WIDTH}/>重命名</button>
   <button type="button" role="menuitem" className="flex w-full items-center gap-2 rounded-[6px] px-3 py-2 text-[13px] text-danger hover:bg-hover focus-visible:outline-2 focus-visible:outline-selected-ink"
    onClick={() => { setMenu(''); setDeleting(activeMenuSession); }}><Trash2 size={14} strokeWidth={ICON_STROKE_WIDTH}/>删除会话</button>
  </div>, document.body)}
  {editing && <RenameDialog session={editing} restoreFocusRef={trigger} onClose={() => { setEditing(null); }} onRename={onRename}/>}
  {deleting && <DeleteDialog session={deleting} restoreFocusRef={trigger} onClose={() => { setDeleting(null); }} onDelete={onDelete}/>}
 </>;
}

function StatusMark({ status }: { status?: string }) {
 const meta = sessionStatus(status);
 const Icon = meta.spinning ? LoaderCircle : status === 'failed' || status === 'needs_review' || status === 'interrupted' ? CircleAlert
  : status === 'waiting_user' || status === 'waiting_approval' ? CirclePause : status === 'completed' ? CircleCheck : Circle;
 return <span role="img" aria-label={meta.label} title={meta.label} className={`inline-flex shrink-0 ${meta.tone}`}>
  <Icon size={12} strokeWidth={ICON_STROKE_WIDTH} aria-hidden className={meta.spinning ? 'animate-spin motion-reduce:animate-none' : undefined}/>
 </span>;
}

function RenameDialog({ session, restoreFocusRef, onClose, onRename }: {
 session: Session; restoreFocusRef: React.RefObject<HTMLButtonElement | null>;
 onClose: () => void; onRename: (id: string, title: string) => Promise<void>;
}) {
 const [value, setValue] = useState(sessionLabel(session)), [saving, setSaving] = useState(false), [error, setError] = useState('');
 const input = useRef<HTMLInputElement>(null);
 useEffect(() => { const frame = requestAnimationFrame(() => input.current?.select()); return () => cancelAnimationFrame(frame); }, []);
 const valid = value.trim().length > 0 && Array.from(value.trim()).length <= 120 && !/[\x00-\x1f\x7f]/.test(value);
 return <DialogFrame open onClose={onClose} title="重命名会话" titleId="rename-session-title"
  initialFocusRef={input} restoreFocusRef={restoreFocusRef} preventClose={saving} dataAttr="data-session-dialog">
  <form onSubmit={async event => {
   event.preventDefault(); if (!valid || saving) return;
   setSaving(true); setError('');
   try { await onRename(session.id, value.trim()); onClose(); }
   catch (reason) { setError(String(reason)); setSaving(false); requestAnimationFrame(() => input.current?.focus()); }
  }}>
   <Input ref={input} aria-label="会话名称" value={value} disabled={saving} onChange={event => setValue(event.target.value)}
    className="w-full text-[14px]"/>
   {error && <Notice tone="danger" className="mt-3">{error}</Notice>}
   <div className="mt-5 flex items-center justify-end gap-2">
    <Button type="button" variant="secondary" disabled={saving} onClick={onClose}>取消</Button>
    <Button type="submit" variant="primary" disabled={!valid || saving}>{saving ? '保存中…' : '保存'}</Button>
   </div>
  </form>
 </DialogFrame>;
}

function DeleteDialog({ session, restoreFocusRef, onClose, onDelete }: {
 session: Session; restoreFocusRef: React.RefObject<HTMLButtonElement | null>;
 onClose: () => void; onDelete: (id: string, permanent?: boolean) => Promise<void>;
}) {
 const [saving, setSaving] = useState(false), [permanent, setPermanent] = useState(false), [error, setError] = useState('');
 const cancel = useRef<HTMLButtonElement>(null);
 return <DialogFrame open onClose={onClose} role="alertdialog" title="删除会话" titleId="delete-session-title"
  descriptionId="delete-session-description" initialFocusRef={cancel} restoreFocusRef={restoreFocusRef} preventClose={saving} dataAttr="data-session-dialog">
  <form onSubmit={async event => {
   event.preventDefault(); if (saving) return;
   setSaving(true); setError('');
   const rows = Array.from(document.querySelectorAll<HTMLElement>('[data-sidebar-session-list] [data-session-row]'));
   const idx = rows.findIndex(r => r.dataset.sessionRow === session.id);
   const neighborId = idx >= 0 ? (rows[idx + 1]?.dataset.sessionRow ?? rows[idx - 1]?.dataset.sessionRow) : undefined;
   try {
    await onDelete(session.id, permanent);
    onClose();
    requestAnimationFrame(() => {
     if (!restoreFocusRef.current?.isConnected && (!document.activeElement || document.activeElement === document.body)) {
      const target = (neighborId ? document.querySelector<HTMLElement>(`[data-session-row="${CSS.escape(neighborId)}"] button`) : null)
       ?? document.querySelector<HTMLElement>('[data-sidebar-session-list] [data-session-row] button, [data-session-search]');
      target?.focus();
     }
    });
   }
   catch (reason) { setError(String(reason)); setSaving(false); requestAnimationFrame(() => cancel.current?.focus()); }
  }}>
   <p id="delete-session-description" className="break-words text-[14px] text-ink-soft">
    {permanent
     ? `确定立即彻底删除“${sessionLabel(session)}”？对话与快照将永久移除并释放空间（用量账单与工作区文件保留）。`
     : `确定删除“${sessionLabel(session)}”？会话将移入回收站并保留 14 天，工作区文件不会受影响。`}
   </p>
   <label className="mt-3 flex cursor-pointer items-center gap-2 text-[12.5px] text-ink-faint">
    <Checkbox checked={permanent} disabled={saving} onChange={checked => setPermanent(checked)}/>
    <span>立即彻底删除（不可恢复，直接释放磁盘空间）</span>
   </label>
   {error && <Notice tone="danger" className="mt-3">{error}</Notice>}
   <div className="mt-5 flex items-center justify-end gap-2">
    <Button ref={cancel} type="button" variant="secondary" disabled={saving} onClick={onClose}>取消</Button>
    <button type="submit" className="btn btn-danger" disabled={saving}>{saving ? '删除中…' : (permanent ? '彻底删除' : '移入回收站')}</button>
   </div>
  </form>
 </DialogFrame>;
}
