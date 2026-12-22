import type { HTMLAttributes, ReactNode } from 'react';
import { AlertTriangle, Box, CircleAlert, CircleCheck, ICON_STROKE_WIDTH, Info } from './icons';

export interface CardProps extends HTMLAttributes<HTMLElement> {
  elevation?: 'flat' | 'raised' | 'interactive';
  padding?: 'none' | 'sm' | 'md' | 'lg';
  as?: 'div' | 'section' | 'article';
  children: ReactNode;
}

const CARD_PADDING = {
  none: '',
  sm: 'p-3',
  md: 'p-4',
  lg: 'p-5',
} as const;

const CARD_ELEVATION = {
  flat: '',
  raised: 'shadow-[var(--shadow-rim-top),var(--shadow-card)]',
  interactive:
    'shadow-[var(--shadow-rim-top),var(--shadow-card)] transition-[border-color,box-shadow] duration-[var(--kiki-motion-quick)] hover:border-hairline-strong hover:shadow-[var(--shadow-rim-top),var(--shadow-card-hover)]',
} as const;

export function Card({
  elevation = 'raised',
  padding = 'md',
  as = 'div',
  className = '',
  children,
  ...rest
}: CardProps) {
  const Tag = as;
  return (
    <Tag
      className={`rounded-[12px] border border-hairline bg-paper ${CARD_ELEVATION[elevation]} ${CARD_PADDING[padding]} ${className}`}
      {...rest}
    >
      {children}
    </Tag>
  );
}

export interface WellProps extends HTMLAttributes<HTMLDivElement> {
  padding?: 'none' | 'sm' | 'md';
  children: ReactNode;
}

const WELL_PADDING = {
  none: '',
  sm: 'p-2.5',
  md: 'p-3.5',
} as const;

export function Well({
  padding = 'md',
  className = '',
  children,
  ...rest
}: WellProps) {
  return (
    <div
      className={`rounded-[10px] border border-hairline/80 bg-well shadow-[var(--shadow-well)] ${WELL_PADDING[padding]} ${className}`}
      {...rest}
    >
      {children}
    </div>
  );
}

export type BadgeTone = 'neutral' | 'accent' | 'selected' | 'success' | 'warning' | 'danger';

export interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  tone?: BadgeTone;
  size?: 'sm' | 'md';
  dot?: boolean;
  children: ReactNode;
}

const BADGE_TONE: Record<BadgeTone, string> = {
  neutral: 'bg-well text-ink-soft border-hairline',
  accent: 'bg-accent-soft text-accent-ink border-accent/20',
  selected: 'bg-selected text-selected-ink border-selected-ink/20',
  success: 'bg-success-soft text-success border-success/25',
  warning: 'bg-amber-card text-amber-ink border-amber-rule/40',
  danger: 'bg-danger-soft text-danger border-danger/25',
};

const BADGE_DOT_COLOR: Record<BadgeTone, string> = {
  neutral: 'bg-ink-faint',
  accent: 'bg-accent',
  selected: 'bg-selected-ink',
  success: 'bg-success',
  warning: 'bg-amber-ink',
  danger: 'bg-danger',
};

export function Badge({
  tone = 'neutral',
  size = 'sm',
  dot = false,
  className = '',
  children,
  ...rest
}: BadgeProps) {
  const sizeClass =
    size === 'md'
      ? 'px-2 py-0.5 text-[11px] rounded-[6px]'
      : 'px-1.5 py-[1px] text-[10.5px] rounded-[5px]';
  return (
    <span
      className={`inline-flex items-center gap-1.5 border font-medium leading-4 ${BADGE_TONE[tone]} ${sizeClass} ${className}`}
      {...rest}
    >
      {dot && (
        <span
          aria-hidden="true"
          className={`h-1.5 w-1.5 shrink-0 rounded-full ${BADGE_DOT_COLOR[tone]}`}
        />
      )}
      {children}
    </span>
  );
}

export type NoticeTone = 'info' | 'success' | 'warning' | 'danger';

export interface NoticeProps extends Omit<HTMLAttributes<HTMLDivElement>, 'title'> {
  tone?: NoticeTone;
  title?: ReactNode;
  icon?: ReactNode;
  action?: ReactNode;
  role?: 'status' | 'alert';
  children: ReactNode;
}

const NOTICE_STYLE: Record<NoticeTone, string> = {
  info: 'border-selected-ink/25 bg-info-soft text-ink',
  success: 'border-success/30 bg-success-soft text-ink',
  warning: 'border-amber-rule/45 bg-amber-card text-ink',
  danger: 'border-danger/30 bg-danger-soft text-ink',
};

const NOTICE_ICON_COLOR: Record<NoticeTone, string> = {
  info: 'text-info',
  success: 'text-success',
  warning: 'text-amber-ink',
  danger: 'text-danger',
};

function defaultNoticeIcon(tone: NoticeTone): ReactNode {
  switch (tone) {
    case 'success':
      return <CircleCheck size={16} strokeWidth={ICON_STROKE_WIDTH} />;
    case 'warning':
      return <AlertTriangle size={16} strokeWidth={ICON_STROKE_WIDTH} />;
    case 'danger':
      return <CircleAlert size={16} strokeWidth={ICON_STROKE_WIDTH} />;
    default:
      return <Info size={16} strokeWidth={ICON_STROKE_WIDTH} />;
  }
}

export function Notice({
  tone = 'info',
  title,
  icon,
  action,
  role,
  className = '',
  children,
  ...rest
}: NoticeProps) {
  const resolvedRole = role ?? (tone === 'warning' || tone === 'danger' ? 'alert' : 'status');
  return (
    <div
      role={resolvedRole}
      className={`flex items-start gap-2.5 rounded-[10px] border px-3 py-2.5 text-[13px] leading-5 ${NOTICE_STYLE[tone]} ${className}`}
      {...rest}
    >
      <span aria-hidden="true" className={`mt-0.5 shrink-0 ${NOTICE_ICON_COLOR[tone]}`}>
        {icon ?? defaultNoticeIcon(tone)}
      </span>
      <div className="min-w-0 flex-1">
        {title && <div className="font-medium text-ink">{title}</div>}
        <div className="text-ink-soft">{children}</div>
      </div>
      {action && <div className="shrink-0">{action}</div>}
    </div>
  );
}

export interface EmptyStateProps extends HTMLAttributes<HTMLDivElement> {
  icon?: ReactNode;
  title: string;
  description?: ReactNode;
  children?: ReactNode;
  action?: ReactNode;
  compact?: boolean;
}

export function EmptyState({
  icon,
  title,
  description,
  children,
  action,
  compact = false,
  className = '',
  ...rest
}: EmptyStateProps) {
  return (
    <div
      className={`flex flex-col items-center justify-center rounded-[12px] border border-dashed border-hairline-strong/80 bg-well/45 text-center ${
        compact ? 'px-4 py-6' : 'px-6 py-10'
      } ${className}`}
      {...rest}
    >
      <div
        aria-hidden="true"
        className="mb-2.5 inline-flex h-10 w-10 items-center justify-center rounded-[10px] border border-hairline bg-panel text-ink-faint shadow-[var(--shadow-rim-top)]"
      >
        {icon ?? <Box size={20} strokeWidth={1.5} />}
      </div>
      <h3 className="text-[14px] font-medium text-ink">{title}</h3>
      {(description || children) && (
        <div className="mt-1 max-w-md text-[12.5px] leading-5 text-ink-soft">
          {description ?? children}
        </div>
      )}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}
