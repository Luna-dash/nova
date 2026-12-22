/**
 * The kiki wordmark: lowercase display serif with a small accent dot. The dot
 * is the brand's pulse — pass `life` to let it breathe while agents work,
 * beckon while one waits for you, and settle once when a turn lands (see
 * styles/motion.css). Without `life` it stays still.
 *
 * `echo` (the /new hero only) makes the dot answer the person typing: each
 * new value plays one small nod (styles/new-session.css). `0` is the
 * arrival nod on mount; the value alternates so the nod restarts.
 */



import type { ReactNode } from 'react';

export interface WordmarkProps {
  size?: 'md' | 'lg' | 'xl';
  echo?: number;
  className?: string;
  /** Optional user-supplied brand mark rendered inside [LOGO_SLOT]. */
  logoSlot?: ReactNode;
  /** Render the reserved [LOGO_SLOT] placeholder frame when logoSlot is omitted (default true). */
  showLogoSlot?: boolean;
}

export function Wordmark({
  size = 'md',
  echo,
  className = '',
  logoSlot,
  showLogoSlot = true,
}: WordmarkProps) {
  // The settle plays when the aggregate lands on done, not on every mount.
  // Only a wordmark that carries a pulse takes part in the memory.
  // xl is the /new hero: the page's one large object, stepped down on phones.
  const textClass =
    size === 'xl'
      ? 'text-[44px] sm:text-[56px]'
      : size === 'lg'
        ? 'text-4xl'
        : 'text-[22px]';
  const dotClass =
    size === 'xl'
      ? 'h-2.5 w-2.5 sm:h-3 sm:w-3'
      : size === 'lg'
        ? 'h-2 w-2'
        : 'h-1.5 w-1.5';
  const slotClass =
    size === 'xl'
      ? 'mr-2.5 h-8 w-8 rounded-[9px] sm:mr-3 sm:h-9 sm:w-9 sm:rounded-[10px]'
      : size === 'lg'
        ? 'mr-2.5 h-7 w-7 rounded-[8px]'
        : 'mr-2 h-5 w-5 rounded-[6px]';

  return (
    <span
      className={`inline-flex items-baseline select-none ${className}`}
      aria-label="NOVA"
    >
      {showLogoSlot && (
        <span
          data-logo-slot="true"
          data-logo-state={logoSlot ? 'custom' : 'placeholder'}
          aria-hidden={logoSlot ? undefined : true}
          title={logoSlot ? undefined : 'Project Logo Slot ([LOGO_SLOT])'}
          className={`nova-logo-slot inline-flex shrink-0 items-center justify-center self-center ${slotClass} ${
            logoSlot
              ? ''
              : 'border border-dashed border-hairline-strong/80 bg-well/70 text-ink-faint shadow-[var(--shadow-well)]'
          }`}
        >
          {logoSlot ?? (
            <span className="h-1.5 w-1.5 rounded-full bg-hairline-strong/75" />
          )}
        </span>
      )}
      <span
        className={`font-display ${textClass} leading-none font-semibold tracking-tight text-ink`}
        style={{ fontVariationSettings: size === 'xl' ? '"opsz" 60' : '"opsz" 40' }}
      >
        nova
      </span>
      <span
        className={`kiki-wordmark-echo inline-block ${size === 'xl' ? 'ml-1' : 'ml-[3px]'}`}
        data-echo={
          echo === undefined ? undefined : echo === 0 ? 'arrive' : echo % 2 === 0 ? 'a' : 'b'
        }
      >
        <span
          className={`kiki-wordmark-dot block ${dotClass} translate-y-[-1px] rounded-full bg-accent`}
        />
      </span>
    </span>
  );
}

/** Small accent square used as the assistant's inline mark. */
export function KikiMark({ className = '' }: { className?: string }) {
  return (
    <span
      aria-hidden
      className={`inline-block h-2.5 w-2.5 rounded-[3px] bg-accent ${className}`}
    />
  );
}
