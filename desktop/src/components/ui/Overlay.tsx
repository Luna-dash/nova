import {
  type CSSProperties,
  type ReactNode,
  type RefObject,
  useEffect,
  useId,
  useRef,
} from 'react';
import { createPortal } from 'react-dom';

/**
 * Shared floating-surface utility class for popovers, menus, and pickers (Z3).
 * Uses `--surface-chrome-translucent` and `--backdrop-chrome-blur` so Material
 * presets (tactile/frosted/hybrid), `prefers-reduced-transparency`, and
 * `forced-colors` fallbacks work uniformly without touching large scrollers.
 */
export const POPOVER_SURFACE_CLASS =
  'rounded-[10px] border border-hairline bg-[var(--surface-chrome-translucent)] [backdrop-filter:var(--backdrop-chrome-blur)] [-webkit-backdrop-filter:var(--backdrop-chrome-blur)] shadow-[var(--shadow-popover)]';

const FOCUSABLE_SELECTOR =
  'button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), a[href], details > summary:first-of-type, [tabindex]:not([tabindex="-1"])';

const MODAL_SELECTOR =
  '[role="dialog"][aria-modal="true"], [role="alertdialog"][aria-modal="true"], dialog[open][aria-modal="true"]';

function isFocusableVisible(el: HTMLElement, allowActive = false): boolean {
  if (el.getAttribute('tabindex') === '-1') return false;
  if (getComputedStyle(el).visibility === 'hidden') return false;
  let closedDetails = el.closest('details:not([open])');
  while (closedDetails) {
    const ownSummary = Array.from(closedDetails.children).find(
      (child) => child.tagName === 'SUMMARY',
    );
    if (!ownSummary || !ownSummary.contains(el)) return false;
    closedDetails = closedDetails.parentElement?.closest('details:not([open])') ?? null;
  }
  if (el.offsetParent === null) {
    if (!(allowActive && el === document.activeElement)) return false;
  }
  return true;
}

let restoringModalFocus = false;

export interface DialogFrameProps {
  open: boolean;
  onClose: () => void;
  role?: 'dialog' | 'alertdialog';
  title: ReactNode;
  titleId?: string;
  descriptionId?: string;
  initialFocusRef?: RefObject<HTMLElement | null>;
  restoreFocusRef?: RefObject<HTMLElement | null>;
  preventClose?: boolean;
  maxWidth?: string;
  dataAttr?: string;
  className?: string;
  children: ReactNode;
  footer?: ReactNode;
}

export function DialogFrame({
  open,
  onClose,
  role = 'dialog',
  title,
  titleId,
  descriptionId,
  initialFocusRef,
  restoreFocusRef,
  preventClose = false,
  maxWidth = '520px',
  dataAttr,
  className = '',
  children,
  footer,
}: DialogFrameProps) {
  const autoTitleId = useId();
  const dialogId = useId();
  const resolvedTitleId = titleId ?? autoTitleId;
  const panelRef = useRef<HTMLDivElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const backdropPointerDownRef = useRef(false);

  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const preventCloseRef = useRef(preventClose);
  preventCloseRef.current = preventClose;
  const initialFocusRefCurrent = useRef(initialFocusRef);
  initialFocusRefCurrent.current = initialFocusRef;
  const restoreFocusRefCurrent = useRef(restoreFocusRef);
  restoreFocusRefCurrent.current = restoreFocusRef;

  useEffect(() => {
    if (!open) return;
    previousFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;

    let focusTimer: number | undefined;
    const focusInitialTarget = () => {
      const firstVisibleFocusable = panelRef.current
        ? Array.from(panelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).find(
            (el) => isFocusableVisible(el),
          )
        : undefined;
      const target =
        initialFocusRefCurrent.current?.current ??
        firstVisibleFocusable ??
        panelRef.current;
      if (target && target.isConnected) {
        target.focus();
        return true;
      }
      return false;
    };

    if (!focusInitialTarget()) {
      focusTimer = requestAnimationFrame(() => {
        focusInitialTarget();
      });
    }

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        const escapedDialogId =
          typeof CSS !== 'undefined' && typeof CSS.escape === 'function'
            ? CSS.escape(dialogId)
            : dialogId.replace(/"/g, '\\"');
        const hasNestedPopover =
          panelRef.current?.querySelector('[data-popover-open="true"]') !== null ||
          document.querySelector(
            `[data-popover-open="true"][data-popover-owner="${escapedDialogId}"]`,
          ) !== null ||
          (document.activeElement instanceof HTMLElement &&
            document.activeElement.closest('[data-popover-open="true"][data-popover-nested="true"]') !==
              null);
        if (hasNestedPopover) {
          return;
        }
        event.stopPropagation();
        event.preventDefault();
        if (!preventCloseRef.current) onCloseRef.current();
        return;
      }
      if (event.key !== 'Tab' || !panelRef.current) return;
      if (
        document.activeElement instanceof HTMLElement &&
        document.activeElement.closest('[data-popover-open="true"][data-popover-nested="true"]') !==
          null
      ) {
        return;
      }
      const focusables = Array.from(
        panelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
      ).filter((el) => isFocusableVisible(el, true));
      if (focusables.length === 0) {
        event.preventDefault();
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;
      if (event.shiftKey) {
        if (active === first || !focusables.includes(active as HTMLElement)) {
          event.preventDefault();
          last.focus();
        }
      } else if (active === last || !focusables.includes(active as HTMLElement)) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener('keydown', handleKeyDown, true);
    return () => {
      backdropPointerDownRef.current = false;
      if (focusTimer !== undefined) {
        cancelAnimationFrame(focusTimer);
      }
      document.removeEventListener('keydown', handleKeyDown, true);
      const restoreTarget = restoreFocusRefCurrent.current?.current ?? previousFocusRef.current;
      if (restoreTarget && restoreTarget.isConnected) {
        restoringModalFocus = true;
        try {
          restoreTarget.focus();
        } finally {
          restoringModalFocus = false;
        }
      }
    };
  }, [open, dialogId]);

  if (!open || typeof document === 'undefined') return null;

  return createPortal(
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-[rgb(var(--kiki-shadow-ink)/0.34)] p-4"
      onPointerDown={(event) => {
        backdropPointerDownRef.current =
          event.target === event.currentTarget && !preventCloseRef.current;
      }}
      onPointerUp={(event) => {
        if (event.target !== event.currentTarget) {
          backdropPointerDownRef.current = false;
        }
      }}
      onPointerCancel={() => {
        backdropPointerDownRef.current = false;
      }}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) {
          event.preventDefault();
        }
      }}
      onClick={(event) => {
        const shouldClose =
          event.target === event.currentTarget &&
          backdropPointerDownRef.current &&
          !preventCloseRef.current;
        backdropPointerDownRef.current = false;
        if (shouldClose) {
          onCloseRef.current();
        }
      }}
    >
      <div
        ref={panelRef}
        role={role}
        aria-modal="true"
        aria-labelledby={resolvedTitleId}
        aria-describedby={descriptionId}
        tabIndex={-1}
        data-dialog-id={dialogId}
        {...(dataAttr ? { [dataAttr]: 'true' } : {})}
        style={{ maxWidth }}
        className={`w-full rounded-[16px] border border-hairline bg-panel p-6 text-ink shadow-[var(--shadow-popover)] outline-none ${className}`}
      >
        <h2 id={resolvedTitleId} className="text-[16px] font-semibold leading-snug text-ink">
          {title}
        </h2>
        <div className="mt-3">{children}</div>
        {footer && <div className="mt-5 flex items-center justify-end gap-2">{footer}</div>}
      </div>
    </div>,
    document.body,
  );
}

export interface PopoverPanelProps {
  open: boolean;
  onClose: () => void;
  anchorRef?: RefObject<HTMLElement | null>;
  restoreFocusOnEscape?: boolean;
  initialFocus?: boolean;
  portal?: boolean;
  style?: CSSProperties;
  className?: string;
  role?: string;
  'aria-label'?: string;
  children: ReactNode;
  [key: `data-${string}`]: string | boolean | number | undefined;
}

export function PopoverPanel({
  open,
  onClose,
  anchorRef,
  restoreFocusOnEscape = true,
  initialFocus = false,
  portal = false,
  style,
  className = '',
  role = 'dialog',
  'aria-label': ariaLabel,
  children,
  ...rest
}: PopoverPanelProps) {
  const panelRef = useRef<HTMLDivElement>(null);

  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const anchorRefCurrent = useRef(anchorRef);
  anchorRefCurrent.current = anchorRef;
  const restoreFocusOnEscapeRef = useRef(restoreFocusOnEscape);
  restoreFocusOnEscapeRef.current = restoreFocusOnEscape;

  useEffect(() => {
    if (!open) return;

    const committedOwner = anchorRefCurrent.current?.current?.closest(MODAL_SELECTOR) ?? null;
    if (panelRef.current && committedOwner) {
      panelRef.current.dataset.popoverNested = 'true';
      const committedId = committedOwner.getAttribute('data-dialog-id');
      if (committedId) {
        panelRef.current.dataset.popoverOwner = committedId;
      }
    }

    const hasUnrelatedModalOpen = () => {
      const modals = document.querySelectorAll(MODAL_SELECTOR);
      for (const modal of modals) {
        const insideThisModal =
          (panelRef.current ? modal.contains(panelRef.current) : false) ||
          (anchorRefCurrent.current?.current
            ? modal.contains(anchorRefCurrent.current.current)
            : false);
        if (!insideThisModal) {
          return true;
        }
      }
      return false;
    };

    const handlePointerDown = (event: PointerEvent) => {
      if (hasUnrelatedModalOpen()) {
        return;
      }
      const target = event.target as Node | null;
      if (!target) return;
      if (panelRef.current?.contains(target)) return;
      if (anchorRefCurrent.current?.current?.contains(target)) return;
      onCloseRef.current();
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        if (hasUnrelatedModalOpen()) {
          return;
        }
        event.stopPropagation();
        event.preventDefault();
        onCloseRef.current();
        if (restoreFocusOnEscapeRef.current && anchorRefCurrent.current?.current?.isConnected) {
          anchorRefCurrent.current.current.focus();
        }
      }
    };

    const handleFocusIn = (event: FocusEvent) => {
      if (restoringModalFocus || hasUnrelatedModalOpen()) {
        return;
      }
      const target = event.target as Node | null;
      if (!target) return;
      if (panelRef.current?.contains(target)) return;
      if (anchorRefCurrent.current?.current?.contains(target)) return;
      onCloseRef.current();
    };

    const handleDismissPortals = () => {
      if (hasUnrelatedModalOpen()) {
        return;
      }
      onCloseRef.current();
    };

    let focusTimer: number | undefined;
    const focusInitialTarget = () => {
      if (!panelRef.current) return false;
      const firstVisibleFocusable = Array.from(
        panelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
      ).find((el) => isFocusableVisible(el));
      const target = firstVisibleFocusable ?? panelRef.current;
      if (target.isConnected) {
        target.focus();
        return true;
      }
      return false;
    };

    if (initialFocus && !focusInitialTarget()) {
      focusTimer = requestAnimationFrame(() => {
        focusInitialTarget();
      });
    }

    const handlePanelKeyDown = (event: KeyboardEvent) => {
      if (
        event.key !== 'Tab' ||
        !portal ||
        !initialFocus ||
        role !== 'dialog' ||
        !panelRef.current
      ) {
        return;
      }
      const focusables = Array.from(
        panelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
      ).filter((el) => isFocusableVisible(el, true));
      if (focusables.length === 0) {
        event.preventDefault();
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;
      if (event.shiftKey) {
        if (active === first || !focusables.includes(active as HTMLElement)) {
          event.preventDefault();
          last.focus();
        }
      } else if (active === last || !focusables.includes(active as HTMLElement)) {
        event.preventDefault();
        first.focus();
      }
    };

    const anchorNode = portal ? anchorRefCurrent.current?.current : null;
    let resizeObserver: ResizeObserver | undefined;
    if (anchorNode && typeof ResizeObserver !== 'undefined') {
      resizeObserver = new ResizeObserver(() => {
        if (!anchorNode.isConnected || !anchorNode.getClientRects().length) {
          onCloseRef.current();
        }
      });
      resizeObserver.observe(anchorNode);
    }

    const panelNode = panelRef.current;
    panelNode?.addEventListener('keydown', handlePanelKeyDown);
    document.addEventListener('pointerdown', handlePointerDown);
    document.addEventListener('focusin', handleFocusIn);
    document.addEventListener('keydown', handleKeyDown, true);
    window.addEventListener('nova-dismiss-portals', handleDismissPortals);
    return () => {
      if (focusTimer !== undefined) {
        cancelAnimationFrame(focusTimer);
      }
      panelNode?.removeEventListener('keydown', handlePanelKeyDown);
      document.removeEventListener('pointerdown', handlePointerDown);
      document.removeEventListener('focusin', handleFocusIn);
      document.removeEventListener('keydown', handleKeyDown, true);
      window.removeEventListener('nova-dismiss-portals', handleDismissPortals);
      resizeObserver?.disconnect();
    };
  }, [open, portal, initialFocus, role]);

  if (!open) return null;

  const ownerModal =
    typeof document !== 'undefined'
      ? anchorRef?.current?.closest(MODAL_SELECTOR) ?? null
      : null;
  const nestedInModal = Boolean(ownerModal);
  const ownerDialogId = ownerModal?.getAttribute('data-dialog-id') ?? undefined;

  const content = (
    <div
      ref={panelRef}
      role={role}
      aria-label={ariaLabel}
      tabIndex={initialFocus ? -1 : undefined}
      data-popover-open="true"
      data-popover-nested={nestedInModal ? 'true' : undefined}
      data-popover-owner={ownerDialogId}
      style={style}
      className={`${POPOVER_SURFACE_CLASS} ${initialFocus ? 'outline-none' : ''} ${className}`}
      {...rest}
    >
      {children}
    </div>
  );

  if (portal && typeof document !== 'undefined') {
    return createPortal(content, document.body);
  }
  return content;
}
