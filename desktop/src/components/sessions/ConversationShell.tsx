/** Kiki ConversationShell presentation, router/portal and unsupported panes subtracted. See LICENSE-KIKI. */
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ArrowDown, ICON_STROKE_WIDTH } from '../ui';
function HeroGlow({ className }: { className?: string }) {
  return (
    <div
      aria-hidden="true"
      className={className}
      style={{
        background:
          'radial-gradient(ellipse 64% 58% at 50% 50%, color-mix(in srgb, var(--color-accent) 10%, transparent) 0%, color-mix(in srgb, var(--color-amber-rule) 7%, transparent) 44%, transparent 74%)',
      }}
    />
  );
}

export function ConversationShell({phase, children, composer, header, hero, heroFooter, rail, railOverlay, closeRail, blocked, hidden}: {phase: "hero" | "active"; children?: ReactNode; composer: ReactNode; header?: ReactNode; hero?: ReactNode; heroFooter?: ReactNode; rail?: ReactNode; railOverlay?: boolean; closeRail?: () => void; blocked?: boolean; hidden?: boolean}) {
const body = useRef<HTMLElement>(null);
const content = useRef<HTMLDivElement>(null);
const following = useRef(true);
const lastScrollTop = useRef(0);
const [showJump, setShowJump] = useState(false);
const jump = () => { const el = body.current; if (el) { following.current = true; el.scrollTop = el.scrollHeight; lastScrollTop.current = el.scrollTop; setShowJump(false); } };
useLayoutEffect(() => {
 const el = body.current;
 if (!hidden && el && !following.current && lastScrollTop.current > 0) {
  el.scrollTop = lastScrollTop.current;
 }
}, [hidden]);
useEffect(() => {
 const el = body.current;
 const inner = content.current;
 if (!el || !inner) return;
 let lastMaxHeight = -1;
 const resize = new ResizeObserver(() => {
  if (!el.getClientRects().length) return;
  // Only mutate the inherited CSS variable when viewport height actually changes;
  // unconditional setProperty on every inner growth invalidates styles across all 30k+ descendant nodes!
  const nextMaxHeight = Math.floor(el.clientHeight * 0.8);
  if (nextMaxHeight !== lastMaxHeight) {
   lastMaxHeight = nextMaxHeight;
   el.style.setProperty('--process-max-height', `${nextMaxHeight}px`);
  }
  if (following.current) el.scrollTop = el.scrollHeight;
  setShowJump(el.scrollHeight - el.scrollTop - el.clientHeight > 48);
 });
 resize.observe(inner); resize.observe(el);
 return () => resize.disconnect();
}, []);
return (
      <div className="conversation-shell" data-phase={phase} data-has-hero-starters={phase === 'hero' && heroFooter ? '' : undefined} hidden={hidden} style={hidden ? { display: 'none' } : undefined}>
        <div className="conversation-row">
          <div className="conversation-center">
            <div className="conversation-header-slot">{header}</div>
            <div className="conversation-middle" data-has-jump={phase === 'active' && showJump ? '' : undefined} inert={blocked}>
              {/* <main>: the route's primary content landmark (the burst
                  proof's mutation observer also binds here). */}
              <div className={phase === 'hero' ? "contents" : "relative flex min-h-0 flex-1 flex-col"}>
              <main ref={body} className="conversation-body overflow-y-auto overflow-x-hidden" onScroll={() => {
                const el = body.current!;
                if (!el.getClientRects().length) return;
                lastScrollTop.current = el.scrollTop;
                following.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48;
                setShowJump(!following.current);
              }}>
                <div ref={content} className="shrink-0">{children}</div>
              </main>
              {phase === 'active' && showJump && <button type="button" data-jump-to-latest onClick={jump} className="anim-enter motion-press absolute bottom-4 left-1/2 z-10 flex min-h-8 -translate-x-1/2 items-center gap-1.5 rounded-full border border-hairline bg-panel px-3 text-[12px] font-medium text-ink-soft shadow-[var(--shadow-popover)] transition-colors duration-[var(--kiki-motion-quick)] hover:bg-hover hover:text-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-selected-ink"><ArrowDown size={12} strokeWidth={ICON_STROKE_WIDTH}/>回到底部</button>}
              </div>
              <div className="conversation-seat" data-composer-seat="">
                {phase === 'hero' ? <HeroGlow className="hero-glow" /> : null}
                <div className="conversation-dock-slot">{hero}</div>
                {composer}
                <div className="conversation-herofooter-slot">{heroFooter}</div>
                {/* Docked: toasts rise from just above the card, inside this
                    column, so they cover neither the rail nor the tray. */}

              </div>
            </div>
            <div  className="conversation-footer-slot" />
            {/* Hero: the card floats mid-column, so the column's own corner. */}

          </div>
          <div  className="conversation-preview-slot" />
          {railOverlay && <button type="button" className="app-overlay-backdrop nova-rail-backdrop" aria-label="关闭右栏遮罩" tabIndex={-1} onClick={closeRail}/>}
          <div className={`conversation-rail-slot${railOverlay ? ' nova-rail-overlay' : ''}`}>{rail}</div>
        </div>
      </div>
);
}
