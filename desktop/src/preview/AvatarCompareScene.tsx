import {
  AGENT_ROLE_META,
  AgentAvatar,
  Badge,
  Card,
} from '../components/ui';
import { Wordmark } from '../components/layout/Wordmark';
import {
  AVATAR_ROLES,
  AVATAR_STATUSES,
  AVATAR_VARIANTS,
} from './mockData';

function CustomLogoSample() {
  return (
    <svg viewBox="0 0 24 24" className="h-4/5 w-4/5" fill="none" aria-hidden="true">
      <rect x="3" y="3" width="18" height="18" rx="5" fill="currentColor" fillOpacity="0.14" stroke="currentColor" strokeWidth="1.8" />
      <path d="M8 15L12 7L16 15" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" />
      <circle cx="12" cy="14.5" r="1.4" fill="var(--color-accent)" />
    </svg>
  );
}

export function AvatarCompareScene() {
  return (
    <div className="flex min-h-full w-full flex-col gap-3 bg-canvas p-4 text-ink">
      {/* Header */}
      <header className="flex shrink-0 flex-wrap items-center justify-between gap-2 rounded-[12px] border border-hairline bg-paper px-5 py-3 shadow-[var(--shadow-rim-top),var(--shadow-card)]">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="font-display text-[20px] font-semibold tracking-tight text-ink">
              内置 Agent 形象体系与 [LOGO_SLOT] 占位契约对比
            </h1>
            <Badge tone="selected" size="sm">6+1 Roles × 3 Variants</Badge>
          </div>
          <p className="mt-0.5 text-[12px] text-ink-soft">
            纯内联 SVG（&lt;2KB/图标，零滤镜，随亮暗色板自动映射），并展示 5 态光环与项目 Logo 预留槽位
          </p>
        </div>
        <span className="font-mono text-[11px] text-ink-faint">
          src/components/ui/AgentAvatar.tsx
        </span>
      </header>

      {/* 3-Column Variant Matrix */}
      <div className="grid min-h-0 flex-1 grid-cols-1 gap-3.5 lg:grid-cols-3">
        {AVATAR_VARIANTS.map((variant) => (
          <Card
            key={variant.id}
            elevation="raised"
            padding="none"
            className="flex min-h-0 flex-col overflow-hidden"
          >
            <div className="shrink-0 space-y-1 border-b border-hairline px-4 py-2.5">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Badge tone={variant.recommended ? 'accent' : 'neutral'} size="sm">
                    {variant.tag}
                  </Badge>
                  <span className="text-[13px] font-semibold text-ink">{variant.title}</span>
                </div>
                {variant.recommended && (
                  <Badge tone="selected" size="sm">默认推荐</Badge>
                )}
              </div>
              <p className="text-[11.5px] leading-snug text-ink-soft">{variant.subtitle}</p>
            </div>

            {/* 6+1 Roles */}
            <div className="flex-1 space-y-1.5 px-4 py-2.5">
              {AVATAR_ROLES.map((role) => {
                const meta = AGENT_ROLE_META[role];
                return (
                  <div
                    key={role}
                    className="flex items-center justify-between rounded-[8px] border border-hairline/70 bg-panel px-2.5 py-1.5"
                  >
                    <div className="flex items-center gap-2.5">
                      <AgentAvatar role={role} variant={variant.id} size={34} status="idle" />
                      <div>
                        <div className="text-[12.5px] font-medium text-ink">{meta.name}</div>
                        <div className="font-mono text-[10px] text-ink-faint">{role}</div>
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      <AgentAvatar role={role} variant={variant.id} size={22} status="idle" />
                      <span className="rounded bg-well px-1.5 py-0.5 font-mono text-[10px] text-ink-soft">
                        22px
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>

            {/* 5 Status Rings */}
            <div className="shrink-0 border-t border-hairline bg-well/60 px-3.5 py-2">
              <div className="mb-1.5 text-[10.5px] font-semibold text-section-ink">
                状态光环（idle / working / waiting / done / error）
              </div>
              <div className="flex items-center justify-between gap-1">
                {AVATAR_STATUSES.map((st) => (
                  <div key={st.id} className="flex flex-col items-center gap-1">
                    <AgentAvatar
                      role="general"
                      variant={variant.id}
                      size={28}
                      status={st.id}
                    />
                    <span className="font-mono text-[9.5px] text-ink-faint">{st.id}</span>
                  </div>
                ))}
              </div>
            </div>
          </Card>
        ))}
      </div>

      {/* Bottom [LOGO_SLOT] Light & Dark Preview Strip */}
      <div className="grid shrink-0 grid-cols-1 gap-3.5 lg:grid-cols-2">
        {/* Light Strip */}
        <div className="flex min-w-0 flex-wrap items-center justify-between gap-3 rounded-[12px] border border-hairline bg-paper px-4 py-2.5 shadow-[var(--shadow-rim-top),var(--shadow-card)]">
          <div className="min-w-0 space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone="neutral" size="sm">[LOGO_SLOT] 浅色占位 &amp; 自定义槽位</Badge>
              <span className="font-mono text-[10.5px] text-ink-faint">md / lg / xl</span>
            </div>
            <div className="flex flex-wrap items-center gap-5 pt-0.5">
              <Wordmark size="md" />
              <Wordmark size="lg" />
              <Wordmark size="md" logoSlot={<CustomLogoSample />} />
            </div>
          </div>
          <span className="text-[11px] text-ink-soft">预留用户自有 Logo 位</span>
        </div>

        {/* Dark Strip (explicit dark token surface) */}
        <div
          data-theme="dark"
          data-dark-tone="espresso"
          className="flex min-w-0 flex-wrap items-center justify-between gap-3 rounded-[12px] border border-hairline bg-paper px-4 py-2.5 text-ink shadow-[var(--shadow-card)]"
        >
          <div className="min-w-0 space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone="neutral" size="sm">[LOGO_SLOT] 暗色 Espresso 适配</Badge>
              <span className="font-mono text-[10.5px] text-ink-faint">currentColor</span>
            </div>
            <div className="flex flex-wrap items-center gap-5 pt-0.5">
              <Wordmark size="md" />
              <Wordmark size="lg" />
              <Wordmark size="md" logoSlot={<CustomLogoSample />} />
            </div>
          </div>
          <span className="text-[11px] text-ink-soft">亮暗无缝适应</span>
        </div>
      </div>
    </div>
  );
}
