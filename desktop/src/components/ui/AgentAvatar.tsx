import type { ReactNode } from 'react';

export type AgentAvatarRole =
  | 'general'
  | 'xiaomajiang'
  | 'subagent'
  | 'workbench'
  | 'automation'
  | 'memory_curator'
  | 'custom';

export type AgentAvatarVariant = 'geometric' | 'companion' | 'seal';

export type AgentAvatarStatus = 'idle' | 'working' | 'waiting' | 'done' | 'error';

export interface AgentAvatarProps {
  role: AgentAvatarRole;
  variant?: AgentAvatarVariant;
  size?: number;
  status?: AgentAvatarStatus;
  label?: string;
  className?: string;
}

export const AGENT_ROLE_META: Record<
  AgentAvatarRole,
  { name: string; accentVar: string; sealInkVar: string; badgeChar: string }
> = {
  general: {
    name: '全能助手',
    accentVar: 'var(--color-accent)',
    sealInkVar: 'var(--color-accent-ink)',
    badgeChar: '全',
  },
  xiaomajiang: {
    name: '小码酱',
    accentVar: 'var(--color-selected-ink)',
    sealInkVar: 'var(--color-selected-ink)',
    badgeChar: '码',
  },
  subagent: {
    name: '子代理',
    accentVar: 'var(--color-usage-input)',
    sealInkVar: 'var(--color-info)',
    badgeChar: '子',
  },
  workbench: {
    name: '协作工作台',
    accentVar: 'var(--color-usage-output)',
    sealInkVar: 'var(--color-amber-ink)',
    badgeChar: '协',
  },
  automation: {
    name: '定时与 Reflect',
    accentVar: 'var(--color-amber-ink)',
    sealInkVar: 'var(--color-amber-ink)',
    badgeChar: '时',
  },
  memory_curator: {
    name: '记忆整理',
    accentVar: 'var(--color-success)',
    sealInkVar: 'var(--color-success)',
    badgeChar: '忆',
  },
  custom: {
    name: '自定义角色',
    accentVar: 'var(--color-ink-soft)',
    sealInkVar: 'var(--color-ink-soft)',
    badgeChar: '角',
  },
};

export function resolveAgentAvatarRole(id?: string): AgentAvatarRole {
  switch (id) {
    case 'general':
      return 'general';
    case 'xiaomajiang':
      return 'xiaomajiang';
    case 'subagent':
      return 'subagent';
    case 'workbench':
      return 'workbench';
    case 'automation':
    case 'cron':
      return 'automation';
    case 'memory_curator':
    case 'memories':
      return 'memory_curator';
    default:
      return 'custom';
  }
}

function readDocumentAvatarStyle(): AgentAvatarVariant {
  if (typeof document === 'undefined') return 'companion';
  const attr = document.documentElement.dataset.avatarStyle;
  if (attr === 'geometric' || attr === 'companion' || attr === 'seal') {
    return attr;
  }
  return 'companion';
}

function renderGeometricMotif(role: AgentAvatarRole, accent: string): ReactNode {
  switch (role) {
    case 'general':
      return (
        <>
          <path d="M16 6L18.8 13.2L26 16L18.8 18.8L16 26L13.2 18.8L6 16L13.2 13.2Z" fill={accent} />
          <circle cx="16" cy="16" r="2.6" fill="var(--color-panel)" />
        </>
      );
    case 'xiaomajiang':
      return (
        <>
          <path d="M8 10L12 7L14 11H18L20 7L24 10V21L16 25L8 21Z" fill={accent} fillOpacity="0.18" stroke={accent} strokeWidth="1.7" strokeLinejoin="round" />
          <path d="M11 15L14 17.5L11 20M16 20H20" fill="none" stroke={accent} strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
        </>
      );
    case 'subagent':
      return (
        <>
          <path d="M11 11V21M11 16H17L21 12M17 16L21 20" fill="none" stroke={accent} strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
          <circle cx="11" cy="10" r="2.4" fill={accent} />
          <circle cx="21" cy="12" r="2.2" fill="var(--color-panel)" stroke={accent} strokeWidth="1.7" />
          <circle cx="21" cy="20" r="2.2" fill={accent} />
        </>
      );
    case 'workbench':
      return (
        <>
          <rect x="7" y="10" width="10" height="10" rx="3" fill={accent} fillOpacity="0.22" stroke={accent} strokeWidth="1.7" />
          <rect x="15" y="12" width="10" height="10" rx="3" fill="var(--color-panel)" stroke={accent} strokeWidth="1.7" />
          <circle cx="20" cy="17" r="1.8" fill={accent} />
        </>
      );
    case 'automation':
      return (
        <>
          <circle cx="16" cy="16.5" r="7.5" fill={accent} fillOpacity="0.14" stroke={accent} strokeWidth="1.7" />
          <path d="M16 12V16.8L19.5 19" fill="none" stroke={accent} strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
          <path d="M12.5 7.5H19.5" stroke={accent} strokeWidth="1.8" strokeLinecap="round" />
        </>
      );
    case 'memory_curator':
      return (
        <>
          <rect x="8.5" y="9" width="15" height="14" rx="3" fill={accent} fillOpacity="0.16" stroke={accent} strokeWidth="1.7" />
          <path d="M12 13.5H20M12 17.5H17.5" stroke={accent} strokeWidth="1.7" strokeLinecap="round" />
          <circle cx="20.5" cy="19.5" r="2" fill={accent} />
        </>
      );
    default:
      return (
        <>
          <polygon points="16,7 24,11.5 24,20.5 16,25 8,20.5 8,11.5" fill={accent} fillOpacity="0.18" stroke={accent} strokeWidth="1.7" strokeLinejoin="round" />
          <circle cx="16" cy="16" r="2.6" fill={accent} />
        </>
      );
  }
}

function renderCompanionMotif(role: AgentAvatarRole, accent: string): ReactNode {
  switch (role) {
    case 'general':
      return (
        <>
          <line x1="16" y1="6.5" x2="16" y2="9.5" stroke={accent} strokeWidth="1.7" strokeLinecap="round" />
          <circle cx="16" cy="5.8" r="1.6" fill={accent} />
          <rect x="8.5" y="10" width="15" height="13" rx="6.5" fill={accent} />
          <circle cx="13.2" cy="16" r="1.4" fill="var(--color-panel)" />
          <circle cx="18.8" cy="16" r="1.4" fill="var(--color-panel)" />
          <path d="M13.8 19.2Q16 20.8 18.2 19.2" fill="none" stroke="var(--color-panel)" strokeWidth="1.4" strokeLinecap="round" />
        </>
      );
    case 'xiaomajiang':
      return (
        <>
          <path d="M9 12L11 7L14.5 10.5H17.5L21 7L23 12V19.5C23 22 20 24 16 24C12 24 9 22 9 19.5Z" fill={accent} />
          <rect x="11" y="13.5" width="10" height="5" rx="2.5" fill="var(--color-panel)" />
          <path d="M13 15.2L14.8 16L13 16.8M17 16.8H19" fill="none" stroke={accent} strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
        </>
      );
    case 'subagent':
      return (
        <>
          <circle cx="12" cy="17.5" r="5" fill={accent} fillOpacity="0.88" />
          <circle cx="20.5" cy="14.5" r="4.5" fill="var(--color-panel)" stroke={accent} strokeWidth="1.7" />
          <circle cx="10.8" cy="17" r="1" fill="var(--color-panel)" />
          <circle cx="13.2" cy="17" r="1" fill="var(--color-panel)" />
          <circle cx="19.5" cy="14.2" r="1" fill={accent} />
          <circle cx="21.6" cy="14.2" r="1" fill={accent} />
        </>
      );
    case 'workbench':
      return (
        <>
          <path d="M11 12Q16 8.5 21 12" fill="none" stroke={accent} strokeWidth="1.5" strokeLinecap="round" />
          <circle cx="11.5" cy="17.5" r="4.5" fill={accent} />
          <circle cx="20.5" cy="17.5" r="4.5" fill="var(--color-panel)" stroke={accent} strokeWidth="1.7" />
          <circle cx="11.5" cy="17.2" r="1.3" fill="var(--color-panel)" />
          <circle cx="20.5" cy="17.2" r="1.3" fill={accent} />
        </>
      );
    case 'automation':
      return (
        <>
          <path d="M10.5 11.5L13 8.5L15 10.5H17L19 8.5L21.5 11.5" fill="none" stroke={accent} strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
          <circle cx="16" cy="17" r="6.5" fill={accent} />
          <circle cx="13.6" cy="16.2" r="1.8" fill="var(--color-panel)" />
          <circle cx="18.4" cy="16.2" r="1.8" fill="var(--color-panel)" />
          <path d="M15 19L16 20.2L17 19" fill="none" stroke="var(--color-panel)" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round" />
        </>
      );
    case 'memory_curator':
      return (
        <>
          <circle cx="15" cy="16.5" r="6.2" fill={accent} />
          <circle cx="13.2" cy="15.4" r="1.1" fill="var(--color-panel)" />
          <circle cx="16.8" cy="15.4" r="1.1" fill="var(--color-panel)" />
          <path d="M13.5 18.2Q15 19.3 16.5 18.2" fill="none" stroke="var(--color-panel)" strokeWidth="1.2" strokeLinecap="round" />
          <path d="M20.5 8.5L21.4 10.7L23.6 11.5L21.4 12.3L20.5 14.5L19.6 12.3L17.4 11.5L19.6 10.7Z" fill={accent} />
        </>
      );
    default:
      return (
        <>
          <circle cx="16" cy="16.5" r="6.8" fill="var(--color-panel)" stroke={accent} strokeWidth="1.8" />
          <circle cx="13.8" cy="15.5" r="1.1" fill={accent} />
          <circle cx="18.2" cy="15.5" r="1.1" fill={accent} />
          <path d="M13.8 18.5Q16 20 18.2 18.5" fill="none" stroke={accent} strokeWidth="1.4" strokeLinecap="round" />
        </>
      );
  }
}

export function AgentAvatar({
  role,
  variant,
  size = 32,
  status = 'idle',
  label,
  className = '',
}: AgentAvatarProps) {
  const resolvedVariant = variant ?? readDocumentAvatarStyle();
  const meta = AGENT_ROLE_META[role] ?? AGENT_ROLE_META.custom;
  const accent = meta.accentVar;
  const sealInk = meta.sealInkVar;
  const softFill = `color-mix(in srgb, ${accent} 14%, var(--color-panel))`;
  const sealFill = `color-mix(in srgb, ${accent} 10%, var(--color-panel))`;

  const frameRadiusClass =
    resolvedVariant === 'geometric'
      ? 'rounded-[10px]'
      : resolvedVariant === 'seal'
        ? 'rounded-[8px]'
        : 'rounded-full';

  const ringClass =
    status === 'working'
      ? 'ring-2 ring-selected-ink/75 nova-avatar-ring-working'
      : status === 'waiting'
        ? 'ring-2 ring-attention'
        : status === 'done'
          ? 'ring-2 ring-success/80'
          : status === 'error'
            ? 'ring-2 ring-danger/85'
            : '';

  return (
    <span
      data-agent-avatar={role}
      data-avatar-variant={resolvedVariant}
      data-avatar-status={status}
      role={label ? 'img' : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
      className={`relative inline-flex shrink-0 items-center justify-center ${frameRadiusClass} ${ringClass} ${className}`}
      style={{ width: size, height: size }}
    >
      <svg
        viewBox="0 0 32 32"
        width={size}
        height={size}
        aria-hidden="true"
        className="block overflow-visible"
      >
        {resolvedVariant === 'geometric' && (
          <>
            <rect
              x="1.5"
              y="1.5"
              width="29"
              height="29"
              rx="9"
              fill={softFill}
              stroke="var(--color-hairline-strong)"
              strokeWidth="1"
            />
            <line
              x1="6"
              y1="2.5"
              x2="26"
              y2="2.5"
              stroke="white"
              strokeOpacity="0.45"
              strokeWidth="1"
              strokeLinecap="round"
            />
            {renderGeometricMotif(role, accent)}
          </>
        )}

        {resolvedVariant === 'companion' && (
          <>
            <circle
              cx="16"
              cy="16"
              r="14.5"
              fill={softFill}
              stroke="var(--color-hairline-strong)"
              strokeWidth="1"
            />
            {renderCompanionMotif(role, accent)}
          </>
        )}

        {resolvedVariant === 'seal' && (
          <>
            <rect
              x="2"
              y="2"
              width="28"
              height="28"
              rx="7"
              fill="var(--color-paper)"
              stroke={accent}
              strokeWidth="1.6"
            />
            <rect
              x="4.5"
              y="4.5"
              width="23"
              height="23"
              rx="5"
              fill={sealFill}
              stroke={accent}
              strokeOpacity="0.35"
              strokeWidth="0.9"
            />
            <text
              x="16"
              y="20.6"
              textAnchor="middle"
              fill={sealInk}
              fontSize="13.5"
              fontWeight="600"
              fontFamily="var(--font-display)"
            >
              {meta.badgeChar}
            </text>
            <circle cx="23.5" cy="8.5" r="1.3" fill={accent} />
          </>
        )}
      </svg>
      {status === 'waiting' && (
        <span
          aria-hidden="true"
          className="absolute -right-0.5 -top-0.5 h-2.5 w-2.5 rounded-full border border-panel bg-attention"
        />
      )}
    </span>
  );
}
