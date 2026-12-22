import type { ButtonHTMLAttributes, ReactNode, Ref } from 'react';
import { ICON_STROKE_WIDTH, LoaderCircle } from './icons';

export type ButtonVariant = 'primary' | 'secondary' | 'ghost' | 'danger';
export type ButtonSize = 'xs' | 'sm' | 'md';

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  loading?: boolean;
  ref?: Ref<HTMLButtonElement>;
}

export interface IconButtonProps extends Omit<ButtonProps, 'children'> {
  icon: ReactNode;
  'aria-label': string;
}

const BASE_BUTTON =
  'inline-flex items-center justify-center gap-1.5 font-medium select-none cursor-pointer transition-[background-color,border-color,color,box-shadow,transform] duration-[var(--kiki-motion-quick)] motion-press focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-selected-ink disabled:cursor-not-allowed disabled:opacity-45';

const VARIANT_CLASS: Record<ButtonVariant, string> = {
  primary:
    'bg-[var(--btn-primary-bg)] text-[var(--btn-primary-fg)] border border-[color:var(--btn-primary-border)] shadow-[var(--btn-primary-shadow)] hover:bg-[var(--btn-primary-bg-hover)]',
  secondary:
    'bg-[var(--btn-sec-bg)] text-[var(--btn-sec-fg)] border border-[color:var(--btn-sec-border)] shadow-[var(--btn-sec-shadow)] hover:bg-[var(--btn-sec-bg-hover)]',
  ghost:
    'bg-transparent text-ink-soft border border-transparent hover:bg-hover hover:text-ink',
  /** Subtle outlined destructive trigger (for solid confirmation fills, use `.btn-danger`). */
  danger:
    'bg-danger-soft/80 text-danger border border-danger/25 shadow-none hover:bg-danger-soft hover:border-danger/45',
};

const BUTTON_SIZE_TOKENS: Record<
  ButtonSize,
  { height: string; paddingX: string; fontSize: string; radius: string }
> = {
  xs: { height: 'h-6', paddingX: 'px-2', fontSize: 'text-[11px]', radius: 'rounded-[6px]' },
  sm: { height: 'h-7', paddingX: 'px-2.5', fontSize: 'text-[12px]', radius: 'rounded-[6px]' },
  md: { height: 'h-8', paddingX: 'px-3', fontSize: 'text-[13px]', radius: 'rounded-[8px]' },
};

const BUTTON_FONT_SIZE_RE =
  /^text-(?:xs|sm|base|lg|xl|[2-9]xl|\[(?:(?:\d+(?:\.\d+)?|\.\d+)(?:px|rem|em|pt|ch|vw|vh|%)|(?:calc|clamp|min|max)\([^)]*\)|length:[^\]]+)\])(?:\/\S+)?$/;
const BUTTON_HEIGHT_RE = /^h-\S+$/;
const BUTTON_HORIZONTAL_PADDING_RE = /^(?:px|pl|pr)-\S+$/;

function resolveButtonSizeClasses(size: ButtonSize, callerClasses: string): string {
  const tokens = callerClasses.trim().split(/\s+/).filter(Boolean);
  let hasFontSize = false;
  let hasHeight = false;
  let hasHorizontalPadding = false;

  for (const token of tokens) {
    if (BUTTON_FONT_SIZE_RE.test(token)) hasFontSize = true;
    if (BUTTON_HEIGHT_RE.test(token)) hasHeight = true;
    if (BUTTON_HORIZONTAL_PADDING_RE.test(token)) hasHorizontalPadding = true;
  }

  const defaults = BUTTON_SIZE_TOKENS[size];
  const resolved: string[] = [];
  if (!hasHeight) resolved.push(defaults.height);
  if (!hasHorizontalPadding) resolved.push(defaults.paddingX);
  if (!hasFontSize) resolved.push(defaults.fontSize);
  resolved.push(defaults.radius);
  return resolved.join(' ');
}

const ICON_BUTTON_SIZE_CLASS: Record<ButtonSize, string> = {
  xs: 'h-6 w-6 rounded-[6px]',
  sm: 'h-7 w-7 rounded-[6px]',
  md: 'h-8 w-8 rounded-[8px]',
};

export function Button({
  variant = 'secondary',
  size = 'md',
  loading = false,
  disabled = false,
  type = 'button',
  className = '',
  children,
  ref,
  ...rest
}: ButtonProps) {
  return (
    <button
      ref={ref}
      type={type}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      className={`${BASE_BUTTON} ${VARIANT_CLASS[variant]} ${resolveButtonSizeClasses(size, className)} ${className}`}
      {...rest}
    >
      {loading && (
        <LoaderCircle
          size={size === 'xs' ? 12 : 14}
          strokeWidth={ICON_STROKE_WIDTH}
          className="animate-spin motion-reduce:animate-none"
          aria-hidden="true"
        />
      )}
      {children}
    </button>
  );
}

export function IconButton({
  icon,
  variant = 'ghost',
  size = 'md',
  loading = false,
  disabled = false,
  type = 'button',
  className = '',
  ref,
  ...rest
}: IconButtonProps) {
  return (
    <button
      ref={ref}
      type={type}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      className={`${BASE_BUTTON} shrink-0 ${VARIANT_CLASS[variant]} ${ICON_BUTTON_SIZE_CLASS[size]} ${className}`}
      {...rest}
    >
      {loading ? (
        <LoaderCircle
          size={size === 'xs' ? 12 : 14}
          strokeWidth={ICON_STROKE_WIDTH}
          className="animate-spin motion-reduce:animate-none"
          aria-hidden="true"
        />
      ) : (
        icon
      )}
    </button>
  );
}
