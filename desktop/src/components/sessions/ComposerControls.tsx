import { createContext, useContext, useLayoutEffect, useRef, useEffect, type RefObject, type ReactNode } from "react";


/**
 * Status-line trigger. Each segment is one picker and says what it changes by
 * its leading kind icon (agent, model, approvals, mode); at rest it is quiet
 * ink-soft text, the neutral wash on hover and while its panel is open. A
 * segment the user has moved off its default lifts to ink (`STATUS_SEGMENT_SET`).
 */
export const STATUS_SEGMENT_CLASS =
  'group/segment flex h-7 min-w-0 items-center gap-1.5 rounded-md px-2 text-[13px] text-ink-soft outline-none transition-colors duration-[var(--kiki-motion-quick)] hover:bg-hover hover:text-ink focus-visible:ring-2 focus-visible:ring-selected-ink/40 aria-expanded:bg-hover aria-expanded:text-ink disabled:cursor-not-allowed disabled:opacity-60 pointer-coarse:h-10';

/** Added to a segment whose value differs from the inherited default. */
export const STATUS_SEGMENT_SET = 'text-ink';

/** The segment's kind icon: faint at rest, follows the text on hover/open. */
export const STATUS_SEGMENT_ICON_CLASS =
  'text-ink-faint transition-colors duration-[var(--kiki-motion-quick)] group-hover/segment:text-current group-aria-expanded/segment:text-current';

/** Gap between the composer card's top edge and any status-line panel. */
const PANEL_GAP_PX = 6;

/** The composer card every status-line panel floats above. */
export const ComposerCardContext = createContext<RefObject<HTMLElement | null> | undefined>(undefined);

/**
 * Status-line panel placement. Panels stay absolutely positioned inside
 * their trigger's root; this hook writes the root-relative offsets of the
 * composer card onto the root as CSS variables, so a panel carrying
 * `COMPOSER_PANEL_START` / `COMPOSER_PANEL_END` lands just above the card,
 * flush with its left / right edge and never wider than it. Without a card
 * (a picker rendered outside the composer) the classes fall back to "just
 * above the trigger". Re-measured when the card resizes (chips, a growing
 * draft), on window resize, and right before a pointer or key opens a panel.
 */
export function useComposerPanelAnchor(rootRef: RefObject<HTMLElement | null>, open?: boolean): void {
  const cardRef = useContext(ComposerCardContext);
  useLayoutEffect(() => {
    const root = rootRef.current;
    if (root === null || cardRef === undefined) return;
    const observer = typeof ResizeObserver === 'undefined' ? undefined : new ResizeObserver(() => { measure(); });
    let observed: HTMLElement | null = null;
    const measure = () => {
      // The card is read on every pass, not captured once: a root inside the
      // card (ComposerPanelOrigin in the status line) runs this effect before
      // the card's own ref is attached, so the first pass can find no card
      // and a later one (resize, the opening pointer or key) must still work.
      const card = cardRef.current;
      if (card === null) return;
      if (observed !== card) {
        if (observed !== null) observer?.unobserve(observed);
        observer?.observe(card);
        observed = card;
      }
      // Offsets are relative to the panel's containing block: the root, or
      // the positioned root of a wrapped SearchableSelect (ComposerPanelOrigin).
      const origin = root.querySelector<HTMLElement>(':scope > [data-searchable-select]') ?? root;
      const rootRect = origin.getBoundingClientRect();
      const cardRect = card.getBoundingClientRect();
      root.style.setProperty('--cp-bottom', `${Math.max(0, rootRect.bottom - cardRect.top) + PANEL_GAP_PX}px`);
      root.style.setProperty('--cp-left', `${cardRect.left - rootRect.left}px`);
      root.style.setProperty('--cp-right', `${rootRect.right - cardRect.right}px`);
      root.style.setProperty('--cp-max-w', `${cardRect.width}px`);
      // Room above the card inside the nearest clipping ancestor (the hero's
      // scroll region, the page sheet): a panel taller than that would lose
      // its first lines under the page header, so it caps here and its list
      // scrolls instead.
      let clipTop = 0;
      for (let node = origin.parentElement; node !== null; node = node.parentElement) {
        const style = getComputedStyle(node);
        if (style.overflowY !== 'visible' || style.overflowX !== 'visible') {
          clipTop = node.getBoundingClientRect().top;
          break;
        }
      }
      root.style.setProperty('--cp-max-h', `${Math.max(160, cardRect.top - clipTop - PANEL_GAP_PX - 8)}px`);
    };
    measure();
    // The ref lands in the same commit, after this effect; one frame later it
    // is there, so the resting values exist before any panel opens.
    const frame = requestAnimationFrame(measure);
    root.addEventListener('pointerdown', measure, true);
    root.addEventListener('keydown', measure, true);
    window.addEventListener('resize', measure);
    return () => {
      cancelAnimationFrame(frame);
      root.removeEventListener('pointerdown', measure, true);
      root.removeEventListener('keydown', measure, true);
      window.removeEventListener('resize', measure);
      observer?.disconnect();
    };
  }, [rootRef, cardRef, open]);
}

const PANEL_Y = 'bottom-[var(--cp-bottom,calc(100%_+_6px))] max-w-[min(var(--cp-max-w,100vw),calc(100vw_-_32px))]';
/** A panel opened from the left of the status line: flush with the card's left edge. */
export const COMPOSER_PANEL_START = `absolute z-40 ${PANEL_Y} left-[var(--cp-left,0px)]`;
/** A panel opened from the right of the status line: flush with the card's right edge. */
export const COMPOSER_PANEL_END = `absolute z-40 ${PANEL_Y} right-[var(--cp-right,0px)]`;

/**
 * Anchors a SearchableSelect (whose root and panel it does not own) to the
 * composer card: the variables land on this wrapper and inherit into the
 * select's panel, which takes `COMPOSER_PANEL_START` as its class.
 */
export function ComposerPanelOrigin({ children, className }: { children: ReactNode; className?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  useComposerPanelAnchor(ref);
  // The select closes itself on Escape while focus is inside it. Focus can
  // leave an open panel (Tab out of the filter); Escape from anywhere still
  // closes it here, before the session's Escape-to-abort sees the key.
  useEffect(() => {
    const onKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      const root = ref.current;
      if (root === null || root.contains(event.target as Node)) return;
      const trigger = root.querySelector<HTMLButtonElement>('[data-searchable-select] > button[aria-expanded="true"]');
      if (trigger === null) return;
      event.preventDefault();
      trigger.click();
    };
    document.addEventListener('keydown', onKeyDown, true);
    return () => { document.removeEventListener('keydown', onKeyDown, true); };
  }, []);
  return <div ref={ref} className={className}>{children}</div>;
}
