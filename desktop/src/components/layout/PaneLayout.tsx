/** Kiki layoutHooks/usePaneResize and Rail presentation adapted for NOVA. See LICENSE-KIKI. */
import { useCallback, useEffect, useRef, useState, type CSSProperties, type RefObject } from 'react';
import { IconButton, PanelRightClose, ICON_STROKE_WIDTH } from '../ui';
import type { Snapshot } from '../../api';

const defaults = { sidebarWidth: 264, railWidth: 344, sidebarCollapsed: false, railCollapsed: false };
type Layout = typeof defaults;
const key = 'nova-layout';
const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));
export function usePaneLayout() {
 const [layout, setLayout] = useState<Layout>(() => {
  try {
   const saved = JSON.parse(localStorage.getItem(key) || '{}');
   return {
    sidebarWidth: Number.isFinite(saved.sidebarWidth) ? clamp(saved.sidebarWidth, 200, 480) : 264,
    railWidth: Number.isFinite(saved.railWidth) ? clamp(saved.railWidth, 240, 520) : 344,
    sidebarCollapsed: typeof saved.sidebarCollapsed === 'boolean' ? saved.sidebarCollapsed : false,
    railCollapsed: typeof saved.railCollapsed === 'boolean' ? saved.railCollapsed : false,
   };
  } catch { return defaults; }
 });
 const update = useCallback((patch: Partial<Layout>, final = true) => {
  setLayout(previous => {
   const next = { ...previous, ...patch };
   if (final) { try { localStorage.setItem(key, JSON.stringify(next)); } catch { /* Keep working without storage. */ } }
   return next;
  });
 }, []);
 const [viewport, setViewport] = useState(window.innerWidth);
 const [narrow, setNarrow] = useState(() => window.matchMedia('(max-width: 959px)').matches);
 useEffect(() => {
  const resize = () => {
   setViewport(window.innerWidth);
   setNarrow(window.matchMedia('(max-width: 959px)').matches);
  };
  window.addEventListener('resize', resize);
  return () => window.removeEventListener('resize', resize);
 }, []);
 return { layout, update, viewport, narrow };
}

export function PaneResizer({ side, value, onChange, onReset }: {
 side: 'sidebar' | 'rail'; value: number; onChange: (value: number, final: boolean) => void; onReset: () => void;
}) {
 const min = side === 'sidebar' ? 200 : 240, max = side === 'sidebar' ? 480 : 520;
 const direction = side === 'sidebar' ? 1 : -1;
 const cleanup = useRef<(() => void) | null>(null);
 useEffect(() => () => cleanup.current?.(), []);
 return <div className={`app-${side}__resizer`} data-pane-resizer={side}
  role="separator" tabIndex={0} aria-label={side === 'sidebar' ? '调整左栏宽度' : '调整右栏宽度'}
  aria-orientation="vertical" aria-valuemin={min} aria-valuemax={max} aria-valuenow={Math.round(value)}
  title="拖动调整宽度，双击恢复默认" onDoubleClick={onReset}
  onKeyDown={event => {
   if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
   event.preventDefault();
   onChange(event.key === 'Home' ? min : event.key === 'End' ? max : clamp(value + (event.key === 'ArrowRight' ? 10 : -10) * direction, min, max), true);
  }}
  onPointerDown={event => {
   if (event.button !== 0) return;
   event.preventDefault(); cleanup.current?.();
   const handle = event.currentTarget, startX = event.clientX, pointerId = event.pointerId;
   let width = value;
   const cursor = document.body.style.cursor, select = document.body.style.userSelect;
   handle.setPointerCapture(pointerId); handle.dataset.dragging = 'true';
   document.documentElement.dataset.paneDragging = 'true';
   document.body.style.cursor = 'col-resize'; document.body.style.userSelect = 'none';
   const move = (e: PointerEvent) => { width = clamp(value + (e.clientX - startX) * direction, min, max); onChange(width, false); };
   const stop = () => {
    handle.removeEventListener('pointermove', move); handle.removeEventListener('pointerup', stop);
    handle.removeEventListener('pointercancel', stop); handle.removeEventListener('lostpointercapture', stop);
    window.removeEventListener('blur', stop);
    if (handle.hasPointerCapture(pointerId)) handle.releasePointerCapture(pointerId);
    document.body.style.cursor = cursor; document.body.style.userSelect = select;
    delete document.documentElement.dataset.paneDragging; delete handle.dataset.dragging;
    cleanup.current = null; onChange(width, true);
   };
   cleanup.current = stop;
   handle.addEventListener('pointermove', move); handle.addEventListener('pointerup', stop);
   handle.addEventListener('pointercancel', stop); handle.addEventListener('lostpointercapture', stop);
   window.addEventListener('blur', stop);
  }}/>
}

export function useDrawerFocus(open: boolean, selector: string, trigger: RefObject<HTMLButtonElement | null>) {
 useEffect(() => {
  if (!open) return;
  const pane = document.querySelector<HTMLElement>(selector);
  const paneOwner = pane
   ? (pane.getAttribute('data-dialog-id')
    ?? (pane.hasAttribute('data-session-rail')
     ? 'session-rail'
     : pane.hasAttribute('data-session-sidebar')
      ? 'session-sidebar'
      : pane.id || null))
   : null;
  const focusablesIn = (root: Element | null) =>
   [...(root?.querySelectorAll<HTMLElement>(
    'button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex="0"], a[href], details > summary:first-of-type',
   ) ?? [])].filter(el => {
    if (!el.getClientRects().length || el.getAttribute('tabindex') === '-1') return false;
    if (getComputedStyle(el).visibility === 'hidden') return false;
    let closedDetails = el.closest('details:not([open])');
    while (closedDetails) {
     const ownSummary = Array.from(closedDetails.children).find(child => child.tagName === 'SUMMARY');
     if (!ownSummary || !ownSummary.contains(el)) return false;
     closedDetails = closedDetails.parentElement?.closest('details:not([open])') ?? null;
    }
    return true;
   });
  const controls = () => focusablesIn(pane);
  controls()[0]?.focus();
  const trap = (event: KeyboardEvent) => {
   if (event.key !== 'Tab' || event.defaultPrevented) return;
   const activeEl = document.activeElement instanceof Element ? document.activeElement : null;
   const activeModal = activeEl
    ? activeEl.closest('[role="dialog"][aria-modal="true"], [role="alertdialog"][aria-modal="true"], dialog[open][aria-modal="true"]')
    : null;
   if (activeModal && activeModal !== pane) return;
   const activePortal = activeEl?.closest('[data-select-panel], [data-popover-open="true"], [data-session-menu-panel]') ?? null;
   if (activePortal) {
    const portalOwner = activePortal.getAttribute('data-portal-owner')
     ?? activePortal.getAttribute('data-popover-owner')
     ?? activePortal.getAttribute('data-modal-escape');
    if (paneOwner && portalOwner === paneOwner) {
     const portalElements = focusablesIn(activePortal);
     if (!portalElements.length) { event.preventDefault(); return; }
     const pFirst = portalElements[0], pLast = portalElements.at(-1);
     const outsidePortal = !portalElements.includes(activeEl as HTMLElement);
     if (event.shiftKey && (document.activeElement === pFirst || outsidePortal)) { event.preventDefault(); pLast?.focus(); }
     else if (!event.shiftKey && (document.activeElement === pLast || outsidePortal)) { event.preventDefault(); pFirst?.focus(); }
     return;
    }
   }
   const elements = controls(), first = elements[0], last = elements.at(-1);
   if (!elements.length) { event.preventDefault(); return; }
   const outside = !pane?.contains(document.activeElement);
   if (event.shiftKey && (document.activeElement === first || outside)) { event.preventDefault(); last?.focus(); }
   else if (!event.shiftKey && (document.activeElement === last || outside)) { event.preventDefault(); first?.focus(); }
  };
  document.addEventListener('keydown', trap);
  return () => { document.removeEventListener('keydown', trap); trigger.current?.focus(); };
 }, [open, selector, trigger]);
}

export function SessionRail({ snapshot, width, overlay, close, resizer }: {
 snapshot: Snapshot | null; width: number; overlay: boolean; close: () => void; resizer?: React.ReactNode;
}) {
 return <div className="app-rail-shell">
  {resizer}
  <aside id="session-inspector" data-session-rail className="app-rail" style={{ '--kiki-rail-width': `${width}px` } as CSSProperties}
   role={overlay ? 'dialog' : undefined} aria-modal={overlay || undefined} aria-label="会话信息">
   <header className="flex h-[60px] shrink-0 items-center gap-2 border-b border-hairline px-4">
    <span className="min-w-0 flex-1 text-[13px] font-medium text-ink">会话信息</span>
    <IconButton size="md" variant="ghost" onClick={close} aria-label="收起右栏" title="收起右栏" icon={<PanelRightClose size={16} strokeWidth={ICON_STROKE_WIDTH}/>}/>
   </header>
   <div data-agent-panel-scroll className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
    {snapshot && <dl className="space-y-5 text-[12px]">
     <div><dt className="mb-1 text-ink-faint">工作区</dt><dd className="break-all text-ink-soft">{snapshot.session.workspace}</dd></div>
     <div><dt className="mb-1 text-ink-faint">模型</dt><dd className="break-words text-ink-soft">{snapshot.model_selection?.profile || snapshot.session.model_profile || '—'}</dd></div>
     <div><dt className="mb-1 text-ink-faint">状态</dt><dd className="text-ink-soft">{snapshot.busy ? '执行中' : snapshot.question ? '等待回复' : snapshot.approval ? '等待授权' : '空闲'}</dd></div>
     <div><dt className="mb-1 text-ink-faint">会话</dt><dd className="break-all text-ink-soft">{snapshot.session.id}</dd></div>
    </dl>}
   </div>
  </aside>
 </div>;
}
