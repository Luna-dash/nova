import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { CircleHelp, IconButton, POPOVER_SURFACE_CLASS, ICON_STROKE_WIDTH } from '../ui';

/** Hover/focus help, with a click fallback for touch and Escape dismissal. */
export function HelpHint({ label, children }: { label: string; children: ReactNode }) {
 const id = useId();
 const [open, setOpen] = useState(false);
 const popup = useRef<HTMLSpanElement>(null);
 useEffect(() => {
  const el = popup.current;
  if (!open || !el) return;
  const box = el.getBoundingClientRect();
  const shift = Math.min(0, window.innerWidth - 16 - box.right);
  el.style.left = `${Math.max(16 - box.left, shift)}px`;
  if (box.bottom > window.innerHeight - 16) { el.style.top = 'auto'; el.style.bottom = '100%'; }
 }, [open]);
 return <span className="relative inline-flex shrink-0 align-middle" onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)}>
  <IconButton size="xs" variant="ghost" aria-label={label} aria-describedby={open ? id : undefined}
   icon={<CircleHelp size={15} strokeWidth={ICON_STROKE_WIDTH}/>}
   onFocus={() => setOpen(true)} onBlur={() => setOpen(false)} onClick={() => setOpen(true)}
   onKeyDown={event => { if (event.key === 'Escape') { setOpen(false); event.stopPropagation(); } }}/>
  {open && <span ref={popup} id={id} role="tooltip" className={`${POPOVER_SURFACE_CLASS} absolute top-full z-50 mt-1.5 w-[min(320px,calc(100vw-32px))] px-3.5 py-3 text-[12px] leading-[1.8] font-normal text-ink-soft whitespace-normal [overflow-wrap:anywhere]`}>{children}</span>}
 </span>;
}
