import { useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties } from 'react';
import { createPortal } from 'react-dom';
import { getBridgeClient, pickDirectory } from '../../bridge';
import { ChevronDown, Folder, FolderOpen, POPOVER_SURFACE_CLASS, ICON_STROKE_WIDTH } from '../ui';

/** Select a draft workspace; a scratch directory is only allocated on first send. */
export function WorkspacePicker({ value, onChange }: { value: string; onChange: (path: string) => void }) {
 const [open, setOpen] = useState(false);
 const [error, setError] = useState('');
 const [busy, setBusy] = useState(false);
 const [placement, setPlacement] = useState<CSSProperties>();
 const trigger = useRef<HTMLButtonElement>(null);
 const panel = useRef<HTMLDivElement>(null);
 const alive = useRef(true);
 const locked = useRef(false);
 const id = useId();
 useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
 function close() { setOpen(false); trigger.current?.focus(); }
 useEffect(() => {
  if (!open) return;
  setError('');
  const outside = (e: PointerEvent) => {
   if (document.querySelector('[role="dialog"][aria-modal="true"], [role="alertdialog"][aria-modal="true"], dialog[open][aria-modal="true"]')) return;
   if (!locked.current && !trigger.current?.contains(e.target as Node) && !panel.current?.contains(e.target as Node)) setOpen(false);
  };
  const onFocusIn = (e: FocusEvent) => {
   if (locked.current) return;
   const target = e.target as Node | null;
   if (!target) return;
   if (trigger.current?.contains(target) || panel.current?.contains(target)) return;
   setOpen(false);
  };
  const onDismissPortals = () => {
   if (!locked.current) setOpen(false);
  };
  const escape = (e: KeyboardEvent) => {
   if (document.querySelector('[role="dialog"][aria-modal="true"], [role="alertdialog"][aria-modal="true"], dialog[open][aria-modal="true"]')) return;
   if (e.key === 'Escape' && !locked.current) { e.preventDefault(); e.stopPropagation(); close(); }
  };
  const triggerNode = trigger.current;
  let resizeObserver: ResizeObserver | undefined;
  if (triggerNode && typeof ResizeObserver !== 'undefined') {
   resizeObserver = new ResizeObserver(() => {
    if (!locked.current && (!triggerNode.isConnected || !triggerNode.getClientRects().length)) setOpen(false);
   });
   resizeObserver.observe(triggerNode);
  }
  document.addEventListener('pointerdown', outside);
  document.addEventListener('focusin', onFocusIn);
  document.addEventListener('keydown', escape);
  window.addEventListener('nova-dismiss-portals', onDismissPortals);
  return () => {
   document.removeEventListener('pointerdown', outside);
   document.removeEventListener('focusin', onFocusIn);
   document.removeEventListener('keydown', escape);
   window.removeEventListener('nova-dismiss-portals', onDismissPortals);
   resizeObserver?.disconnect();
  };
 }, [open, value]);
 useLayoutEffect(() => {
  if (!open) return;
  const position = () => {
   const rect = trigger.current?.getBoundingClientRect(); if (!rect) return;
   const width = Math.min(240, window.innerWidth - 16);
   const below = window.innerHeight - rect.bottom - 12;
   const above = rect.top - 12;
   const down = below >= 112 || below >= above;
   setPlacement({ position: 'fixed', width, left: Math.max(8, Math.min(rect.left, window.innerWidth - width - 8)),
    ...(down ? { top: rect.bottom + 4 } : { bottom: window.innerHeight - rect.top + 4 }),
    maxHeight: Math.max(0, down ? below : above), zIndex: 50 });
  };
  position(); window.addEventListener('resize', position); window.addEventListener('scroll', position, true);
  return () => { window.removeEventListener('resize', position); window.removeEventListener('scroll', position, true); };
 }, [open]);
 async function choose(local: boolean) {
  if (locked.current) return;
  locked.current = true; setBusy(true); setError('');
  try {
   const selected = local ? await pickDirectory(value || undefined) : '';
   if (!alive.current || selected === null) return;
   const result = await getBridgeClient().call('sessions.validate_workspace', { workspace: selected });
   if (alive.current) { onChange(result.workspace); close(); }
  } catch (e) { if (alive.current) setError(String(e)); }
  finally {
   locked.current = false;
   if (alive.current) { setBusy(false); requestAnimationFrame(() => panel.current?.querySelector<HTMLButtonElement>('button[data-local]')?.focus()); }
  }
 }
 return <div data-hero-workspace>
  <button ref={trigger} type="button" aria-haspopup="dialog" aria-expanded={open} aria-controls={open ? id : undefined}
   onClick={() => { if (!busy) setOpen(!open); }}
   className="hero-workspace-chip motion-press flex h-8 max-w-[min(100%,360px)] items-center gap-1.5 rounded-md border border-transparent px-3 text-[13px] font-medium text-ink focus-visible:ring-2 focus-visible:ring-selected-ink/40 focus-visible:outline-none"
   title={value || '临时工作区'}><Folder size={14} strokeWidth={ICON_STROKE_WIDTH}/><span className="min-w-0 truncate">{value ? value.split(/[\\/]/).filter(Boolean).pop() || value : '临时工作区'}</span><ChevronDown size={12} strokeWidth={ICON_STROKE_WIDTH} className="text-ink-faint"/></button>
  {open && createPortal(<div ref={panel} id={id} role="dialog" aria-label="工作区设置" aria-busy={busy} tabIndex={-1}
   style={placement} className={`${POPOVER_SURFACE_CLASS} overflow-y-auto p-1.5 text-[13px] text-ink outline-none`}
   onKeyDown={e => {
    if (e.key !== 'Tab' || !panel.current) return;
    const focusables = Array.from(
     panel.current.querySelectorAll<HTMLElement>(
      'button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href], details > summary:first-of-type, [tabindex]:not([tabindex="-1"])',
     ),
    ).filter(el => el.getAttribute('tabindex') !== '-1' && getComputedStyle(el).visibility !== 'hidden' && (el.offsetParent !== null || el === document.activeElement));
    if (focusables.length === 0) {
     e.preventDefault();
     return;
    }
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    const active = document.activeElement;
    if (e.shiftKey) {
     if (active === first || !focusables.includes(active as HTMLElement)) {
      e.preventDefault();
      last.focus();
     }
    } else if (active === last || !focusables.includes(active as HTMLElement)) {
     e.preventDefault();
     first.focus();
    }
   }}>
   <button autoFocus type="button" disabled={busy} onClick={() => void choose(false)} className="flex w-full items-center gap-2 rounded-[6px] px-3 py-2 text-left hover:bg-hover focus-visible:bg-hover focus-visible:outline-none disabled:opacity-50"><Folder size={14} strokeWidth={ICON_STROKE_WIDTH}/>临时文件夹</button>
   <button data-local type="button" disabled={busy} onClick={() => void choose(true)} className="flex w-full items-center gap-2 rounded-[6px] px-3 py-2 text-left hover:bg-hover focus-visible:bg-hover focus-visible:outline-none disabled:opacity-50"><FolderOpen size={14} strokeWidth={ICON_STROKE_WIDTH}/>选择本地文件夹</button>
   {error && <p role="alert" className="break-words px-3 py-2 text-[12px] text-danger">{error}</p>}
  </div>, document.body)}
 </div>;
}
