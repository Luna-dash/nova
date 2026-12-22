import { Badge } from '../components/ui';
import { DARK_TONE_META, MATERIAL_META, PALETTE_META } from './mockData';
import { buildPreviewQuery, type PreviewState } from './types';

function previewHtmlPath(): string {
  if (typeof window !== 'undefined' && window.location.pathname.endsWith('.html')) {
    return window.location.pathname;
  }
  return '/design-preview.html';
}

interface CompareHeaderProps {
  title: string;
  subtitle: string;
  badgeText?: string;
}

function ComparePageHeader({ title, subtitle, badgeText }: CompareHeaderProps) {
  return (
    <header className="flex shrink-0 items-center justify-between border-b border-hairline bg-paper px-5 py-3 shadow-[var(--shadow-rim-top)]">
      <div>
        <div className="flex items-center gap-2.5">
          <h1 className="font-display text-[20px] font-semibold tracking-tight text-ink">
            {title}
          </h1>
          {badgeText && <Badge tone="selected" size="sm">{badgeText}</Badge>}
        </div>
        <p className="mt-0.5 text-[12px] text-ink-soft">{subtitle}</p>
      </div>
      <span className="font-mono text-[11px] text-ink-faint">
        same-origin iframe · tokens.css :root fidelity
      </span>
    </header>
  );
}

export function PaletteCompareScene({ state }: { state: PreviewState }) {
  const basePath = previewHtmlPath();

  return (
    <div className="flex min-h-full w-full flex-col bg-canvas text-ink">
      <ComparePageHeader
        title="R4 浅色系配色方案对比（Porcelain / Botanical / Jade / Editorial）"
        subtitle="同一对话与侧栏结构下，对比四组浅色底调、主焦点色与选中态色阶（全部满足 WCAG 2.1 AA >= 4.5:1）"
        badgeText="Light Mode"
      />
      <div className="grid min-h-0 flex-1 grid-cols-1 gap-3.5 p-3.5 md:grid-cols-2 xl:grid-cols-4">
        {PALETTE_META.map((item) => {
          const src = `${basePath}${buildPreviewQuery(state, {
            scene: 'workspace-pane',
            chrome: false,
            theme: 'light',
            palette: item.id,
          })}`;
          return (
            <div
              key={item.id}
              className="flex min-h-[340px] flex-col overflow-hidden rounded-[12px] border border-hairline bg-paper shadow-[var(--shadow-rim-top),var(--shadow-card)]"
            >
              <div className="shrink-0 space-y-2 border-b border-hairline px-3.5 py-2.5">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Badge tone={item.recommended ? 'accent' : 'neutral'} size="sm">
                      {item.tag}
                    </Badge>
                    <span className="text-[13px] font-semibold text-ink">{item.title}</span>
                  </div>
                  {item.recommended && (
                    <Badge tone="selected" size="sm">默认推荐</Badge>
                  )}
                </div>
                <p className="text-[11.5px] leading-snug text-ink-soft">{item.subtitle}</p>
                <div className="flex flex-wrap items-center gap-2.5 pt-0.5">
                  {item.swatches.map((sw) => (
                    <span
                      key={sw.label}
                      className="inline-flex items-center gap-1 font-mono text-[10px] text-ink-faint"
                    >
                      <span
                        className="inline-block h-3 w-3 rounded-[4px] border border-hairline-strong/60"
                        style={{ backgroundColor: sw.hex }}
                      />
                      <span>{sw.label}</span>
                      <span className="text-ink-soft">{sw.hex}</span>
                    </span>
                  ))}
                </div>
              </div>
              <div className="min-h-0 flex-1 bg-canvas">
                <iframe
                  title={`Palette ${item.id}`}
                  src={src}
                  className="h-full w-full border-0"
                />
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function MaterialCompareScene({ state }: { state: PreviewState }) {
  const basePath = previewHtmlPath();

  return (
    <div className="flex h-full w-full flex-col bg-canvas text-ink">
      <ComparePageHeader
        title="R4 微立体与轻透材质层级对比（Material M1 / M2 / M3）"
        subtitle="重点观察顶部 .conversation-header-band 与右侧 Z3 浮层叠加在彩色徽章/深色代码块上方时的透光、模糊与顶部高光差异"
        badgeText="WebView2 R3 Safe"
      />
      <div className="grid min-h-0 flex-1 grid-cols-3 gap-3.5 p-3.5">
        {MATERIAL_META.map((item) => {
          const src = `${basePath}${buildPreviewQuery(state, {
            scene: 'material-pane',
            chrome: false,
            material: item.id,
          })}`;
          return (
            <div
              key={item.id}
              className="flex min-h-0 flex-col overflow-hidden rounded-[12px] border border-hairline bg-paper shadow-[var(--shadow-rim-top),var(--shadow-card)]"
            >
              <div className="shrink-0 space-y-1.5 border-b border-hairline px-3.5 py-2.5">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Badge tone={item.recommended ? 'accent' : 'neutral'} size="sm">
                      {item.tag}
                    </Badge>
                    <span className="text-[13px] font-semibold text-ink">{item.title}</span>
                  </div>
                  {item.recommended && (
                    <Badge tone="selected" size="sm">默认推荐</Badge>
                  )}
                </div>
                <div className="font-mono text-[10.5px] text-selected-ink">{item.spec}</div>
                <p className="text-[11.5px] leading-snug text-ink-soft">{item.subtitle}</p>
              </div>
              <div className="min-h-0 flex-1 bg-canvas">
                <iframe
                  title={`Material ${item.id}`}
                  src={src}
                  className="h-full w-full border-0"
                />
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function DarkCompareScene({ state }: { state: PreviewState }) {
  const basePath = previewHtmlPath();

  return (
    <div className="flex h-full w-full flex-col bg-canvas text-ink">
      <ComparePageHeader
        title="R4 暗色基调对比（Dark B espresso 默认 vs Dark A inkstone）"
        subtitle="对比暖烘深褐（espresso）与墨石冷炭（inkstone）在三栏纸片层次、代码井、消息气泡与暖铜焦点下的夜间可读性"
        badgeText="Dark Mode"
      />
      <div className="grid min-h-0 flex-1 grid-cols-2 gap-4 p-4">
        {DARK_TONE_META.map((item) => {
          const src = `${basePath}${buildPreviewQuery(state, {
            scene: 'workspace-pane',
            chrome: false,
            theme: 'dark',
            darkTone: item.id,
          })}`;
          return (
            <div
              key={item.id}
              className="flex min-h-0 flex-col overflow-hidden rounded-[12px] border border-hairline bg-paper shadow-[var(--shadow-rim-top),var(--shadow-card)]"
            >
              <div className="shrink-0 space-y-2 border-b border-hairline px-4 py-2.5">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Badge tone={item.recommended ? 'accent' : 'neutral'} size="sm">
                      {item.tag}
                    </Badge>
                    <span className="text-[13.5px] font-semibold text-ink">{item.title}</span>
                  </div>
                  {item.recommended && (
                    <Badge tone="selected" size="sm">默认推荐</Badge>
                  )}
                </div>
                <p className="text-[12px] text-ink-soft">{item.subtitle}</p>
                <div className="flex flex-wrap items-center gap-3 pt-0.5">
                  {item.swatches.map((sw) => (
                    <span
                      key={sw.label}
                      className="inline-flex items-center gap-1.5 font-mono text-[10.5px] text-ink-faint"
                    >
                      <span
                        className="inline-block h-3 w-3 rounded-[4px] border border-hairline-strong"
                        style={{ backgroundColor: sw.hex }}
                      />
                      <span>{sw.label}</span>
                      <span className="text-ink-soft">{sw.hex}</span>
                    </span>
                  ))}
                </div>
              </div>
              <div className="min-h-0 flex-1 bg-canvas">
                <iframe
                  title={`Dark tone ${item.id}`}
                  src={src}
                  className="h-full w-full border-0"
                />
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
