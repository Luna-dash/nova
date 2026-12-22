/** Live miniature workbench preview inside Settings -> Appearance.
 *  Directly consumes real NOVA CSS variables & active orthogonal appearance state
 *  so every tweak to Layout / Tone / Surface / Button Style / Ambient is visible immediately. */
import type { DesignAppearance } from '../../theme';

const LAYOUT_LABELS: Record<DesignAppearance['layout'], string> = {
  floating: '净雅三岛',
  'dual-rail': '双轨工作台',
  classic: '精简经典',
};

const SURFACE_LABELS: Record<DesignAppearance['surface'], string> = {
  frosted: '轻透琉璃',
  tactile: '暖玉浮雕',
  hybrid: '轻浮半透',
  crisp: '极简清爽',
};

const BUTTON_LABELS: Record<DesignAppearance['buttonStyle'], string> = {
  ink: '克制墨色',
  tinted: '淡彩玻璃',
  solid: '鲜明主色',
};

const AMBIENT_LABELS: Record<DesignAppearance['ambient'], string> = {
  soft: '柔和光场',
  vivid: '鲜活光场',
  off: '无光场',
};

export function AppearancePreview({ appearance }: { appearance: DesignAppearance }) {
  const isDual = appearance.layout === 'dual-rail';
  const isFloating = appearance.layout === 'floating';

  return (
    <div
      data-appearance-preview
      aria-label="当前外观组合实时预览"
      className="nova-preview-stage relative overflow-hidden rounded-[14px] border border-hairline-strong/75 p-2.5"
    >
      {/* Miniature Ambient Light Field */}
      <div className="nova-preview-ambient pointer-events-none absolute inset-0" aria-hidden="true" />

      <div className="relative z-10 flex h-[132px] gap-2">
        {/* Layer 1: Left Navigation Structure */}
        {isDual ? (
          <div className="flex shrink-0 gap-1.5">
            <div className="nova-preview-pane flex w-7 flex-col items-center justify-between rounded-[9px] py-2">
              <span className="h-3.5 w-3.5 rounded-[5px] border border-dashed border-accent/60 bg-accent-soft" />
              <div className="flex flex-col gap-1.5">
                <span className="h-3.5 w-3.5 rounded-[5px] bg-selected ring-1 ring-selected-ink/40" />
                <span className="h-2.5 w-2.5 self-center rounded-[4px] bg-ink-faint/35" />
                <span className="h-2.5 w-2.5 self-center rounded-[4px] bg-ink-faint/35" />
                <span className="h-2.5 w-2.5 self-center rounded-[4px] bg-ink-faint/35" />
              </div>
              <span className="h-2.5 w-2.5 rounded-full bg-ink-faint/35" />
            </div>
            <div className="nova-preview-pane flex w-[92px] flex-col gap-1.5 rounded-[9px] p-2">
              <div className="flex h-4 items-center gap-1 rounded-[5px] border border-[color:var(--btn-new-border)] bg-[var(--btn-new-bg)] px-1 shadow-[var(--btn-new-shadow)]">
                <span className="h-2 w-2 rounded-[2px] bg-[var(--btn-new-icon-bg)]" />
                <span className="h-1.5 w-8 rounded-full bg-[var(--btn-new-fg)] opacity-75" />
              </div>
              <div className="h-3 rounded-[4px] bg-ink/[0.05]" />
              <div className="mt-0.5 h-5 rounded-[5px] bg-panel shadow-[var(--shadow-control)]" />
              <div className="h-3.5 w-4/5 rounded-[4px] bg-ink-faint/20" />
              <div className="h-3.5 w-3/5 rounded-[4px] bg-ink-faint/15" />
            </div>
          </div>
        ) : (
          <div
            className={`flex w-[108px] shrink-0 flex-col gap-1.5 p-2 ${
              isFloating ? 'nova-preview-pane rounded-[11px]' : 'rounded-[8px] bg-canvas/70'
            }`}
          >
            <div className="flex items-center gap-1.5">
              <span className="h-3 w-3 rounded-[4px] border border-dashed border-accent/60 bg-accent-soft" />
              <span className="h-2 w-10 rounded-full bg-ink/75" />
            </div>
            <div className="flex h-4 items-center gap-1 rounded-[5px] border border-[color:var(--btn-new-border)] bg-[var(--btn-new-bg)] px-1 shadow-[var(--btn-new-shadow)]">
              <span className="h-2 w-2 rounded-[2px] bg-[var(--btn-new-icon-bg)]" />
              <span className="h-1.5 w-10 rounded-full bg-[var(--btn-new-fg)] opacity-75" />
            </div>
            <div className="h-3 rounded-[4px] bg-ink/[0.05]" />
            <div className="mt-0.5 h-5 rounded-[5px] bg-panel shadow-[var(--shadow-control)]" />
            <div className="h-3 w-3/4 rounded-[4px] bg-ink-faint/20" />
          </div>
        )}

        {/* Main Conversation Sheet */}
        <div
          className={`nova-preview-pane flex min-w-0 flex-1 flex-col justify-between p-2.5 ${
            isFloating ? 'rounded-[11px]' : 'rounded-[9px]'
          }`}
        >
          <div className="flex items-center justify-between border-b border-hairline/70 pb-1.5">
            <div className="flex items-center gap-1.5">
              <span className="h-2.5 w-20 rounded-full bg-ink/80" />
              <span className="h-3 w-8 rounded-full bg-accent-soft" />
            </div>
            <div className="flex gap-1">
              <span className="h-3 w-7 rounded-[4px] border border-[color:var(--btn-sec-border)] bg-[var(--btn-sec-bg)]" />
              <span className="h-3 w-7 rounded-[4px] border border-[color:var(--btn-sec-border)] bg-[var(--btn-sec-bg)]" />
            </div>
          </div>

          <div className="flex flex-col gap-1.5 py-1">
            <div className="ml-auto h-4 w-3/5 rounded-[7px] bg-bubble-user" />
            <div className="flex items-center gap-1.5">
              <span className="h-3.5 w-3.5 shrink-0 rounded-full bg-accent-soft ring-1 ring-accent/35" />
              <span className="h-2.5 w-4/5 rounded-full bg-ink-soft/45" />
            </div>
            <div className="ml-5 h-2.5 w-3/5 rounded-full bg-ink-faint/30" />
          </div>

          <div className="flex items-center justify-between rounded-[7px] border border-hairline/80 bg-panel px-2 py-1 shadow-[var(--shadow-control)]">
            <span className="h-2 w-24 rounded-full bg-ink-faint/35" />
            <span className="h-3.5 w-5 rounded-[5px] border border-[color:var(--btn-primary-border)] bg-[var(--btn-primary-bg)] shadow-[var(--btn-primary-shadow)]" />
          </div>
        </div>

        {/* Uncluttered Right Session Console Sheet */}
        <div
          className={`nova-preview-pane hidden w-[104px] shrink-0 flex-col gap-2 p-2 sm:flex ${
            isFloating ? 'rounded-[11px]' : 'rounded-[9px]'
          }`}
        >
          <div className="flex gap-1 border-b border-hairline/65 pb-1.5">
            <span className="h-3 flex-1 rounded-[4px] bg-ink/[0.08]" />
            <span className="h-3 flex-1 rounded-[4px]" />
            <span className="h-3 flex-1 rounded-[4px]" />
          </div>
          <div className="rounded-[6px] bg-attention-soft/55 p-1.5">
            <div className="h-2 w-12 rounded-full bg-accent-ink/70" />
            <div className="mt-1.5 flex gap-1">
              <span className="h-3 flex-1 rounded-[4px] border border-[color:var(--btn-primary-border)] bg-[var(--btn-primary-bg)]" />
              <span className="h-3 w-5 rounded-[4px] bg-[var(--btn-sec-bg)]" />
            </div>
          </div>
          <div className="border-t border-hairline/65 pt-1.5">
            <div className="h-3 w-10 rounded bg-ink/80" />
            <div className="mt-1.5 h-1.5 w-full rounded-full bg-selected-ink/45" />
          </div>
        </div>
      </div>

      {/* Live Status Caption */}
      <div className="relative z-10 mt-2 flex flex-wrap items-center justify-between gap-2 px-0.5 text-[11px] text-ink-soft">
        <span className="font-medium text-ink">实时预览</span>
        <span className="tabular-nums text-ink-faint">
          {LAYOUT_LABELS[appearance.layout]} · {SURFACE_LABELS[appearance.surface]} ·{' '}
          {BUTTON_LABELS[appearance.buttonStyle]} · {AMBIENT_LABELS[appearance.ambient]}
        </span>
      </div>
    </div>
  );
}
