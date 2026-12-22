import type {
  InputHTMLAttributes,
  ReactNode,
  Ref,
  SelectHTMLAttributes,
  TextareaHTMLAttributes,
} from 'react';
import { ChevronDown, ICON_STROKE_WIDTH } from './icons';

export type FieldSize = 'sm' | 'md';

export interface InputProps extends Omit<InputHTMLAttributes<HTMLInputElement>, 'size'> {
  size?: FieldSize;
  invalid?: boolean;
  leadingIcon?: ReactNode;
  trailingSlot?: ReactNode;
  wrapperClassName?: string;
  ref?: Ref<HTMLInputElement>;
}

export interface TextareaProps extends TextareaHTMLAttributes<HTMLTextAreaElement> {
  invalid?: boolean;
  ref?: Ref<HTMLTextAreaElement>;
}

export interface SelectProps extends Omit<SelectHTMLAttributes<HTMLSelectElement>, 'size'> {
  size?: FieldSize;
  invalid?: boolean;
  wrapperClassName?: string;
  ref?: Ref<HTMLSelectElement>;
}

const BASE_WELL =
  'rounded-[8px] border border-hairline bg-well placeholder:text-ink-faint shadow-[var(--shadow-well)] outline-none transition-[border-color,box-shadow,background-color] duration-[var(--kiki-motion-quick)] focus:border-selected-ink focus:ring-2 focus:ring-selected-ink/25 disabled:cursor-not-allowed disabled:opacity-55';

const INVALID_RING =
  'border-danger/60 focus:border-danger focus:ring-danger/20';

const INPUT_SIZE_TOKENS: Record<
  FieldSize,
  { height: string; paddingX: string; fontSize: string }
> = {
  sm: { height: 'h-7', paddingX: 'px-2.5', fontSize: 'text-[12px]' },
  md: { height: 'h-[34px]', paddingX: 'px-3', fontSize: 'text-[13px]' },
};

const FONT_SIZE_RE =
  /^text-(?:xs|sm|base|lg|xl|[2-9]xl|\[(?:(?:\d+(?:\.\d+)?|\.\d+)(?:px|rem|em|pt|ch|vw|vh|%)|(?:calc|clamp|min|max)\([^)]*\)|length:[^\]]+)\])(?:\/\S+)?$/;
const HEIGHT_RE = /^h-\S+$/;
const HORIZONTAL_PADDING_RE = /^(?:px|pl|pr)-\S+$/;
const RIGHT_PADDING_RE = /^pr-\S+$/;
const TEXT_UTILITY_RE = /^text-\S+$/;
const NON_COLOR_TEXT_RE =
  /^text-(?:left|center|right|justify|start|end|wrap|nowrap|balance|pretty|ellipsis|clip|shadow(?:-|$))/;

export function resolveInputSizeClasses(
  size: FieldSize,
  callerClasses: string,
  includeHeight = true,
  includePadding = true,
): string {
  const tokens = callerClasses.trim().split(/\s+/).filter(Boolean);
  let hasFontSize = false;
  let hasHeight = false;
  let hasHorizontalPadding = false;
  let hasTextColor = false;

  for (const token of tokens) {
    if (FONT_SIZE_RE.test(token)) {
      hasFontSize = true;
    } else if (TEXT_UTILITY_RE.test(token) && !NON_COLOR_TEXT_RE.test(token)) {
      hasTextColor = true;
    }
    if (HEIGHT_RE.test(token)) {
      hasHeight = true;
    }
    if (HORIZONTAL_PADDING_RE.test(token)) {
      hasHorizontalPadding = true;
    }
  }

  const defaults = INPUT_SIZE_TOKENS[size];
  const resolved: string[] = [];
  if (!hasTextColor) resolved.push('text-ink');
  if (includeHeight && !hasHeight) resolved.push(defaults.height);
  if (includePadding && !hasHorizontalPadding) resolved.push(defaults.paddingX);
  if (!hasFontSize) resolved.push(defaults.fontSize);
  return resolved.join(' ');
}

const WRAPPER_SIZING_RE =
  /^(?:[a-z0-9_-]+:)*(?:w|min-w|max-w|flex|grow|shrink|basis)(?:-|$)/;

function partitionSizingClassName(className: string): {
  wrapperSizing: string;
  innerClasses: string;
} {
  const wrapperTokens: string[] = [];
  const innerTokens: string[] = [];
  for (const token of className.trim().split(/\s+/)) {
    if (!token) continue;
    if (WRAPPER_SIZING_RE.test(token)) {
      wrapperTokens.push(token);
    } else {
      innerTokens.push(token);
    }
  }
  return {
    wrapperSizing: wrapperTokens.join(' '),
    innerClasses: innerTokens.join(' '),
  };
}

export function Input({
  size = 'md',
  invalid = false,
  leadingIcon,
  trailingSlot,
  wrapperClassName = '',
  className = '',
  ref,
  ...rest
}: InputProps) {
  const stateClass = `${BASE_WELL} ${invalid ? INVALID_RING : ''}`;
  if (!leadingIcon && !trailingSlot) {
    return (
      <input
        ref={ref}
        aria-invalid={invalid || undefined}
        className={`${stateClass} ${resolveInputSizeClasses(size, className)} ${className}`}
        {...rest}
      />
    );
  }
  const { wrapperSizing, innerClasses } = partitionSizingClassName(className);
  return (
    <div
      className={`relative flex items-center ${wrapperSizing ? `${wrapperSizing} ` : ''}${wrapperClassName}`}
    >
      {leadingIcon && (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute left-2.5 inline-flex items-center text-ink-faint"
        >
          {leadingIcon}
        </span>
      )}
      <input
        ref={ref}
        aria-invalid={invalid || undefined}
        className={`w-full ${stateClass} ${resolveInputSizeClasses(size, innerClasses)} ${leadingIcon ? 'pl-8' : ''} ${trailingSlot ? 'pr-8' : ''} ${innerClasses}`}
        {...rest}
      />
      {trailingSlot && (
        <span className="absolute right-2 inline-flex items-center">
          {trailingSlot}
        </span>
      )}
    </div>
  );
}

export function Textarea({
  invalid = false,
  className = '',
  ref,
  ...rest
}: TextareaProps) {
  return (
    <textarea
      ref={ref}
      aria-invalid={invalid || undefined}
      className={`${BASE_WELL} ${invalid ? INVALID_RING : ''} ${resolveInputSizeClasses('md', className, false, true)} py-2 leading-relaxed ${className}`}
      {...rest}
    />
  );
}

export function Select({
  size = 'md',
  invalid = false,
  wrapperClassName = '',
  className = '',
  children,
  ref,
  ...rest
}: SelectProps) {
  const { wrapperSizing, innerClasses } = partitionSizingClassName(className);
  const hasExplicitRightPadding = innerClasses
    .trim()
    .split(/\s+/)
    .some((token) => RIGHT_PADDING_RE.test(token));
  return (
    <span
      className={`relative inline-flex items-center ${wrapperSizing ? `${wrapperSizing} ` : ''}${wrapperClassName}`}
    >
      <select
        ref={ref}
        aria-invalid={invalid || undefined}
        className={`w-full appearance-none cursor-pointer ${hasExplicitRightPadding ? '' : 'pr-7'} ${BASE_WELL} ${invalid ? INVALID_RING : ''} ${resolveInputSizeClasses(size, innerClasses)} ${innerClasses}`}
        {...rest}
      >
        {children}
      </select>
      <ChevronDown
        size={14}
        strokeWidth={ICON_STROKE_WIDTH}
        aria-hidden="true"
        className="pointer-events-none absolute right-2 text-ink-faint"
      />
    </span>
  );
}
