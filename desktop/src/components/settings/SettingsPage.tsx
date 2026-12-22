/** NOVA SettingsPage: 4-Layer Orthogonal Appearance (Layout × Color Tone × Surface/Ambient FX × Typography/Density) + Font Manager. */
import { useEffect, useRef, useState, type KeyboardEvent, type RefObject } from 'react';
import {
  AgentAvatar,
  ArrowLeft,
  Badge,
  Button,
  Check,
  Cloud,
  Download,
  Globe,
  HardDrive,
  ICON_STROKE_WIDTH,
  IconButton,
  Monitor,
  Moon,
  Notice,
  Palette,
  PanelLeftOpen,
  Search,
  SegmentedControl,
  ShieldCheck,
  Sun,
  Trash2,
  Type,
  type LucideIcon,
} from '../ui';
import {
  APPEARANCE_COMBOS,
  useAppearance,
  type AmbientPreset,
  type ButtonStylePreset,
  type DarkTone,
  type LayoutPreset,
  type PalettePreset,
  type ProductAvatarStyle,
  type SurfacePreset,
  type ThemePreference,
} from '../../theme';
import { useReadingPreferences } from '../../readingPreferences';
import { useFontCatalog, type FontCategory } from '../../fontManager';
import { AppearancePreview } from './AppearancePreview';
import { DensityControls } from './DensityControls';
import { ModelSyncSettings } from '../models/ModelSyncSettings';
import { NovaLinkSettings } from './NovaLinkSettings';
import { RuntimeSettings } from './RuntimeSettings';
import { DesktopUpdates } from './DesktopUpdates';
import { StorageSettings } from './StorageSettings';
import { WebSearchSettings } from './WebSearchSettings';
import { PluginErrorBoundary } from '../../bridge/featureRegistry';
import { getBuiltinFeatureRegistry, type SettingsTabId } from '../../plugins/catalog';

const LAYOUT_OPTIONS: readonly {
  value: LayoutPreset;
  label: string;
  note: string;
}[] = [
  { value: 'floating', label: '净雅三岛', note: '独立浮岛分栏，留白通透' },
  { value: 'dual-rail', label: '双轨工作台', note: '左侧固定图标条，切换快捷' },
  { value: 'classic', label: '精简经典', note: '贴边单侧栏，阅读区更宽' },
];

const BUTTON_STYLE_OPTIONS: readonly {
  value: ButtonStylePreset;
  label: string;
  note: string;
  previewBg: string;
  previewFg: string;
  previewBorder: string;
}[] = [
  {
    value: 'ink',
    label: '克制墨色',
    note: '深墨白字，沉稳耐看',
    previewBg: '#1e222b',
    previewFg: '#f9fafb',
    previewBorder: 'transparent',
  },
  {
    value: 'tinted',
    label: '淡彩玻璃',
    note: '浅色半透，柔和清亮',
    previewBg: '#ffede3',
    previewFg: '#ad310a',
    previewBorder: 'rgba(209, 64, 18, 0.28)',
  },
  {
    value: 'solid',
    label: '鲜明主色',
    note: '实心主题色，重点突出',
    previewBg: '#d14012',
    previewFg: '#ffffff',
    previewBorder: 'transparent',
  },
];

const LIGHT_PALETTES: readonly {
  value: PalettePreset;
  label: string;
  note: string;
  swatches: [string, string, string];
}[] = [
  {
    value: 'porcelain',
    label: '晨光白瓷',
    note: '暖白底 · 珊瑚橘',
    swatches: ['#faf5ee', '#d14012', '#1d4ed8'],
  },
  {
    value: 'botanical',
    label: '青柠暖纸',
    note: '米白底 · 天青蓝',
    swatches: ['#f8f7f2', '#0277b6', '#c2410c'],
  },
  {
    value: 'jade',
    label: '暖玉翠青',
    note: '暖玉底 · 翠青绿',
    swatches: ['#f3ede3', '#cc3e12', '#0f6b63'],
  },
  {
    value: 'editorial',
    label: '经典暖纸',
    note: '书纸底 · 朱砂蓝',
    swatches: ['#f5f1e9', '#c8401a', '#1d4d6d'],
  },
];

const DARK_TONES: readonly {
  value: DarkTone;
  label: string;
  note: string;
  swatches: [string, string, string];
}[] = [
  {
    value: 'espresso',
    label: '暮光深焙',
    note: '暖黑 · 暖珊瑚',
    swatches: ['#171412', '#f28860', '#7cb8fa'],
  },
  {
    value: 'obsidian',
    label: '黑曜精工',
    note: '浓炭 · 珊瑚青',
    swatches: ['#151413', '#f08458', '#5eead4'],
  },
  {
    value: 'inkstone',
    label: '砚石星海',
    note: '深蓝灰 · 天青蓝',
    swatches: ['#121821', '#56c4f8', '#5eead4'],
  },
];

const SURFACE_OPTIONS: readonly {
  value: SurfacePreset;
  label: string;
  note: string;
}[] = [
  { value: 'frosted', label: '轻透琉璃', note: '半透明毛玻璃感' },
  { value: 'tactile', label: '暖玉浮雕', note: '立体边框，层次分明' },
  { value: 'hybrid', label: '轻浮半透', note: '微透质感，流畅均衡' },
  { value: 'crisp', label: '极简清爽', note: '纯色实底，最省电流畅' },
];

const FONT_CATEGORIES: readonly {
  id: FontCategory;
  label: string;
  prefKey: 'sansFont' | 'cjkFont' | 'serifFont' | 'monoFont';
}[] = [
  { id: 'sans', label: '界面英文', prefKey: 'sansFont' },
  { id: 'cjk', label: '中文字体', prefKey: 'cjkFont' },
  { id: 'serif', label: '衬线体', prefKey: 'serifFont' },
  { id: 'mono', label: '等宽代码', prefKey: 'monoFont' },
];

export type SettingsTab = SettingsTabId;

const SETTINGS_TAB_ICONS: Record<string, LucideIcon> = {
  palette: Palette,
  type: Type,
  'shield-check': ShieldCheck,
  'hard-drive': HardDrive,
  search: Search,
  cloud: Cloud,
  globe: Globe,
};

export const SETTINGS_TABS: readonly {
  id: SettingsTab;
  label: string;
  subtitle: string;
  description: string;
  icon: LucideIcon;
}[] = getBuiltinFeatureRegistry()
  .settingsTabs()
  .map((plugin) => {
    const tab = plugin.settingsTab!;
    return {
      id: tab.id as SettingsTab,
      label: tab.label,
      subtitle: tab.subtitle,
      description: tab.description,
      icon: SETTINGS_TAB_ICONS[tab.icon] ?? Palette,
    };
  });

function LayoutGlyph({ layout, active }: { layout: LayoutPreset; active: boolean }) {
  const stroke = active ? 'var(--color-selected-ink)' : 'var(--color-ink-faint)';
  const accent = active ? 'var(--color-accent)' : 'var(--color-hairline-strong)';
  return (
    <svg width="34" height="24" viewBox="0 0 34 24" fill="none" aria-hidden="true" className="shrink-0">
      <rect x="0.75" y="0.75" width="32.5" height="22.5" rx="4.5" stroke={stroke} strokeWidth="1.2" opacity="0.5" />
      {layout === 'dual-rail' && (
        <>
          <rect x="3" y="3" width="3.5" height="18" rx="1.5" fill={accent} />
          <rect x="8" y="3" width="6.5" height="18" rx="1.5" stroke={stroke} strokeWidth="1.1" />
          <rect x="16" y="3" width="10" height="18" rx="1.5" fill="var(--color-panel)" stroke={stroke} strokeWidth="1.1" />
          <rect x="27.5" y="3" width="3.5" height="18" rx="1.5" stroke={stroke} strokeWidth="1.1" opacity="0.7" />
        </>
      )}
      {layout === 'floating' && (
        <>
          <rect x="3" y="3" width="7.5" height="18" rx="2.5" stroke={accent} strokeWidth="1.2" />
          <rect x="12" y="3" width="13.5" height="18" rx="2.5" fill="var(--color-panel)" stroke={stroke} strokeWidth="1.2" />
          <rect x="27" y="3" width="4" height="18" rx="2" stroke={stroke} strokeWidth="1.1" opacity="0.7" />
        </>
      )}
      {layout === 'classic' && (
        <>
          <rect x="1" y="1" width="8.5" height="22" rx="3" fill={stroke} opacity="0.18" />
          <rect x="10.5" y="2.5" width="16.5" height="19" rx="1.8" fill="var(--color-panel)" stroke={stroke} strokeWidth="1.1" />
          <rect x="28" y="2.5" width="4" height="19" rx="1.5" stroke={stroke} strokeWidth="1.1" opacity="0.7" />
        </>
      )}
    </svg>
  );
}

function formatBytes(bytes: number): string {
  if (!bytes) return '0 KB';
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function SettingsPage({
  theme,
  onThemeChange,
  onBack,
  openNavigation,
  narrow,
  navigationButton,
  initialTab = 'appearance',
  onOpenTrash,
}: {
  theme: ThemePreference;
  onThemeChange: (theme: ThemePreference) => void;
  onBack: () => void;
  openNavigation: () => void;
  narrow: boolean;
  navigationButton: RefObject<HTMLButtonElement | null>;
  initialTab?: SettingsTab;
  onOpenTrash?: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const [activeTab, setActiveTab] = useState<SettingsTab>(initialTab);
  const [appearance, setAppearance] = useAppearance();
  const { prefs, update: updateReading, setDensity, reset: resetReading } = useReadingPreferences();
  const { fonts, cacheBytes, busyId, error: fontError, download, remove } = useFontCatalog();
  const [fontTab, setFontTab] = useState<FontCategory>('sans');

  useEffect(() => {
    heading.current?.focus();
  }, []);

  const avatarChoice: ProductAvatarStyle =
    appearance.avatarStyle === 'geometric' ? 'geometric' : 'companion';

  const activeCategoryMeta = FONT_CATEGORIES.find((c) => c.id === fontTab) ?? FONT_CATEGORIES[0];
  const categoryFonts = fonts.filter((f) => f.category === fontTab);
  const selectedFontId = prefs[activeCategoryMeta.prefKey];
  const notoCjk = fonts.find((f) => f.id === 'noto-sans-sc');
  const serifCjk = fonts.find((f) => f.id === 'noto-serif-sc');
  const misansCjk = fonts.find((f) => f.id === 'misans-vf');
  const wenkaiCjk = fonts.find((f) => f.id === 'lxgw-wenkai-screen');
  const showCjkQuickBanner =
    prefs.cjkFont === 'system-cjk' &&
    !notoCjk?.cached &&
    !serifCjk?.cached &&
    !misansCjk?.cached &&
    !wenkaiCjk?.cached;

  const selectFont = (prefKey: 'sansFont' | 'cjkFont' | 'serifFont' | 'monoFont', fontId: string) => {
    if (prefKey === 'cjkFont') {
      if (fontId === 'noto-serif-sc' && prefs.fontWeight <= 410) {
        updateReading({ cjkFont: fontId, fontWeight: 480 });
        return;
      }
      if (prefs.cjkFont === 'noto-serif-sc' && fontId !== 'noto-serif-sc' && prefs.fontWeight === 480) {
        updateReading({ cjkFont: fontId, fontWeight: 400 });
        return;
      }
    }
    updateReading({ [prefKey]: fontId });
  };

  const cardBtnClass = (selected: boolean) =>
    `motion-press flex items-center gap-2.5 rounded-[10px] border px-3 py-2 text-left transition-all duration-[var(--kiki-motion-quick)] focus-visible:outline-2 focus-visible:outline-selected-ink ${
      selected
        ? 'border-selected-ink bg-selected/40 shadow-[var(--shadow-control)]'
        : 'border-hairline bg-well/60 hover:border-hairline-strong hover:bg-well'
    }`;

  const activeTabMeta = SETTINGS_TABS.find((t) => t.id === activeTab) ?? SETTINGS_TABS[0];

  const handleTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>, currentId: SettingsTab) => {
    const idx = SETTINGS_TABS.findIndex((t) => t.id === currentId);
    if (idx < 0) return;
    let nextIdx: number | null = null;
    if (event.key === 'ArrowDown' || event.key === 'ArrowRight') nextIdx = (idx + 1) % SETTINGS_TABS.length;
    else if (event.key === 'ArrowUp' || event.key === 'ArrowLeft') nextIdx = (idx - 1 + SETTINGS_TABS.length) % SETTINGS_TABS.length;
    else if (event.key === 'Home') nextIdx = 0;
    else if (event.key === 'End') nextIdx = SETTINGS_TABS.length - 1;
    if (nextIdx === null) return;
    event.preventDefault();
    const nextTab = SETTINGS_TABS[nextIdx].id;
    setActiveTab(nextTab);
    const parent = event.currentTarget.parentElement;
    parent?.querySelectorAll<HTMLElement>('[role="tab"]')[nextIdx]?.focus();
  };

  return (
    <div data-settings-page className="flex min-h-0 flex-1 flex-col">
      <header className="nova-header flex h-[56px] shrink-0 items-center justify-between gap-3 border-b border-hairline px-5 sm:px-6">
        <div className="flex min-w-0 items-center gap-3">
          {narrow && (
            <IconButton
              ref={navigationButton}
              variant="ghost"
              size="md"
              aria-label="展开侧栏"
              aria-controls="session-navigation"
              aria-expanded={false}
              onClick={openNavigation}
              icon={<PanelLeftOpen size={16} strokeWidth={ICON_STROKE_WIDTH} />}
            />
          )}
          <IconButton
            variant="ghost"
            size="md"
            aria-label="返回会话"
            title="返回会话"
            onClick={onBack}
            icon={<ArrowLeft size={16} strokeWidth={ICON_STROKE_WIDTH} />}
          />
          <div className="flex min-w-0 items-baseline gap-2.5">
            <h1 ref={heading} tabIndex={-1} className="font-display text-[19px] text-ink outline-none">
              设置
            </h1>
            <span aria-hidden="true" className="text-ink-faint sm:hidden">/</span>
            <span className="truncate text-[13px] font-medium text-ink-soft sm:hidden">
              {activeTabMeta.label}
            </span>
          </div>
        </div>
      </header>

      <div className="flex min-h-0 flex-1 flex-col sm:flex-row">
        <aside
          aria-label="设置主题导航"
          data-settings-nav
          className="w-full shrink-0 border-b border-hairline bg-well/55 p-3.5 sm:w-[244px] sm:overflow-y-auto sm:border-r sm:border-b-0 sm:p-4"
        >
          <div className="mb-2.5 hidden items-center justify-between border-b border-hairline/75 px-2 pb-2.5 sm:flex">
            <span className="text-[11px] font-semibold tracking-wider text-ink-soft">设置主题</span>
            <span className="text-[11px] text-ink-faint tabular-nums">{SETTINGS_TABS.length} 项</span>
          </div>
          <div
            role="tablist"
            aria-label="设置分类"
            aria-orientation="vertical"
            className="flex flex-row gap-2 overflow-x-auto pb-0.5 sm:flex-col sm:gap-2 sm:overflow-visible sm:pb-0"
          >
            {SETTINGS_TABS.map(({ id, label, subtitle, icon: Icon }) => {
              const selected = activeTab === id;
              return (
                <button
                  key={id}
                  type="button"
                  role="tab"
                  id={`settings-tab-${id}`}
                  data-settings-tab={id}
                  aria-controls={`settings-panel-${id}`}
                  aria-selected={selected}
                  tabIndex={selected ? 0 : -1}
                  onClick={() => setActiveTab(id)}
                  onKeyDown={(e) => handleTabKeyDown(e, id)}
                  className={`flex shrink-0 items-center gap-3 rounded-[12px] border px-3 py-2.5 text-left transition-all duration-[var(--kiki-motion-quick)] focus-visible:outline-2 focus-visible:outline-selected-ink sm:w-full sm:px-3.5 sm:py-3 ${
                    selected
                      ? 'border-transparent bg-accent text-on-accent shadow-[var(--shadow-control-primary)]'
                      : 'border-hairline/80 bg-panel/85 text-ink hover:border-hairline-strong hover:bg-panel hover:shadow-[var(--shadow-control)]'
                  }`}
                >
                  <span
                    aria-hidden="true"
                    className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-[9px] ${
                      selected ? '' : 'bg-well text-ink-soft'
                    }`}
                    style={
                      selected
                        ? { backgroundColor: 'color-mix(in srgb, var(--color-on-accent) 18%, transparent)' }
                        : undefined
                    }
                  >
                    <Icon size={16} strokeWidth={ICON_STROKE_WIDTH} />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className={`block truncate leading-snug ${selected ? 'text-[14.5px] font-semibold' : 'text-[13.5px] font-semibold'}`}>
                      {label}
                    </span>
                    <span
                      className={`mt-0.5 hidden truncate text-[11px] leading-tight sm:block ${
                        selected ? 'opacity-85' : 'text-ink-faint'
                      }`}
                    >
                      {subtitle}
                    </span>
                  </span>
                </button>
              );
            })}
          </div>
        </aside>

        <main data-settings-scroll className="nova-settings-pane min-h-0 flex-1 overflow-y-auto px-5 py-5 sm:px-8 sm:py-6">
          <div className="w-full max-w-[780px] space-y-6">
            {activeTab === 'appearance' && (
              <div
                id="settings-panel-appearance"
                role="tabpanel"
                aria-labelledby="settings-tab-appearance"
                tabIndex={0}
              >
                <section
                  id="st-card-appearance"
                  data-settings-card="st-card-appearance"
                  className="space-y-6"
                >
                  <div data-settings-subtopic="preview">
                    <div className="nova-settings-topic-head">
                      <h3 className="nova-settings-topic-title">效果预览</h3>
                      <span className="text-[11.5px] text-ink-faint">点击下方预设可直接套用整套方案</span>
                    </div>
                    <div className="nova-settings-card space-y-4 p-4 sm:p-5">
                      <AppearancePreview appearance={appearance} />

                      <div data-settings-field className="space-y-2 border-t border-hairline/70 pt-3.5">
                        <span className="block text-[12px] font-semibold text-ink-soft">预设搭配</span>
                        <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                          {APPEARANCE_COMBOS.map((combo) => {
                            const matched =
                              appearance.layout === combo.patch.layout &&
                              appearance.palette === combo.patch.palette &&
                              appearance.surface === combo.patch.surface &&
                              appearance.buttonStyle === combo.patch.buttonStyle &&
                              appearance.ambient === combo.patch.ambient;
                            return (
                              <button
                                key={combo.id}
                                type="button"
                                data-appearance-combo={combo.id}
                                aria-pressed={matched}
                                onClick={() => setAppearance(combo.patch)}
                                className={cardBtnClass(matched)}
                              >
                                <span className="flex shrink-0 items-center -space-x-1" aria-hidden="true">
                                  {combo.swatches.map((hex, i) => (
                                    <span
                                      key={i}
                                      className="h-3.5 w-3.5 rounded-full border border-hairline-strong/60"
                                      style={{ backgroundColor: hex }}
                                    />
                                  ))}
                                </span>
                                <span className="min-w-0 flex-1">
                                  <span className="block truncate text-[12.5px] font-medium text-ink">{combo.label}</span>
                                  <span className="block truncate text-[11px] text-ink-faint">{combo.tagline}</span>
                                </span>
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    </div>
                  </div>

                  <div data-settings-subtopic="layout" data-settings-field>
                    <div className="nova-settings-topic-head">
                      <h3 id="layout-label" className="nova-settings-topic-title">布局</h3>
                    </div>
                    <div className="nova-settings-card p-4 sm:p-5">
                      <div role="group" aria-labelledby="layout-label" className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
                        {LAYOUT_OPTIONS.map((item) => {
                          const selected = appearance.layout === item.value;
                          return (
                            <button
                              key={item.value}
                              type="button"
                              data-layout-choice={item.value}
                              aria-pressed={selected}
                              onClick={() => setAppearance({ layout: item.value })}
                              className={cardBtnClass(selected)}
                            >
                              <LayoutGlyph layout={item.value} active={selected} />
                              <span className="min-w-0 flex-1">
                                <span className="block truncate text-[12.5px] font-medium text-ink">{item.label}</span>
                                <span className="block truncate text-[11px] text-ink-faint">{item.note}</span>
                              </span>
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  </div>

                  <div data-settings-subtopic="palette" data-settings-field>
                    <div className="nova-settings-topic-head">
                      <h3 id="theme-label" className="nova-settings-topic-title">配色</h3>
                      <SegmentedControl<ThemePreference>
                        ariaLabelledBy="theme-label"
                        dataAttr="data-theme-choice"
                        size="sm"
                        value={theme}
                        onChange={onThemeChange}
                        choices={[
                          { value: 'light', label: '浅色', icon: <Sun size={13} strokeWidth={ICON_STROKE_WIDTH} /> },
                          { value: 'dark', label: '深色', icon: <Moon size={13} strokeWidth={ICON_STROKE_WIDTH} /> },
                          { value: 'system', label: '跟随系统', icon: <Monitor size={13} strokeWidth={ICON_STROKE_WIDTH} /> },
                        ]}
                      />
                    </div>
                    <div className="nova-settings-card space-y-4 p-4 sm:p-5">
                      <div className="space-y-2">
                        <span id="palette-label" className="block text-[12px] font-semibold text-ink-soft">浅色主题</span>
                        <div role="group" aria-labelledby="palette-label" className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                          {LIGHT_PALETTES.map((p) => {
                            const selected = appearance.palette === p.value;
                            return (
                              <button
                                key={p.value}
                                type="button"
                                data-palette-choice={p.value}
                                aria-pressed={selected}
                                onClick={() => setAppearance({ palette: p.value })}
                                className={cardBtnClass(selected)}
                              >
                                <span className="flex shrink-0 items-center -space-x-1" aria-hidden="true">
                                  {p.swatches.map((hex, i) => (
                                    <span
                                      key={i}
                                      className="h-3.5 w-3.5 rounded-full border border-hairline-strong/60"
                                      style={{ backgroundColor: hex }}
                                    />
                                  ))}
                                </span>
                                <span className="min-w-0 flex-1">
                                  <span className="block truncate text-[12.5px] font-medium text-ink">{p.label}</span>
                                  <span className="block truncate text-[11px] text-ink-faint">{p.note}</span>
                                </span>
                              </button>
                            );
                          })}
                        </div>
                      </div>

                      <div className="space-y-2 border-t border-hairline/70 pt-3.5">
                        <span id="dark-tone-label" className="block text-[12px] font-semibold text-ink-soft">深色主题</span>
                        <div role="group" aria-labelledby="dark-tone-label" className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                          {DARK_TONES.map((d) => {
                            const selected = appearance.darkTone === d.value;
                            return (
                              <button
                                key={d.value}
                                type="button"
                                data-dark-tone-choice={d.value}
                                aria-pressed={selected}
                                onClick={() => setAppearance({ darkTone: d.value })}
                                className={cardBtnClass(selected)}
                              >
                                <span className="flex shrink-0 items-center -space-x-1" aria-hidden="true">
                                  {d.swatches.map((hex, i) => (
                                    <span
                                      key={i}
                                      className="h-3.5 w-3.5 rounded-full border border-hairline-strong/60"
                                      style={{ backgroundColor: hex }}
                                    />
                                  ))}
                                </span>
                                <span className="min-w-0 flex-1">
                                  <span className="block truncate text-[12.5px] font-medium text-ink">{d.label}</span>
                                  <span className="block truncate text-[11px] text-ink-faint">{d.note}</span>
                                </span>
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    </div>
                  </div>

                  <div data-settings-subtopic="surface" data-settings-field>
                    <div className="nova-settings-topic-head">
                      <h3 id="surface-label" className="nova-settings-topic-title">质感与按钮</h3>
                      <div className="flex items-center gap-2">
                        <span id="ambient-label" className="text-[12px] text-ink-soft">氛围光场</span>
                        <SegmentedControl<AmbientPreset>
                          size="sm"
                          ariaLabelledBy="ambient-label"
                          dataAttr="data-ambient-choice"
                          value={appearance.ambient}
                          onChange={(ambient) => setAppearance({ ambient })}
                          choices={[
                            { value: 'soft', label: '柔和' },
                            { value: 'vivid', label: '鲜活' },
                            { value: 'off', label: '关闭' },
                          ]}
                        />
                      </div>
                    </div>
                    <div className="nova-settings-card space-y-4 p-4 sm:p-5">
                      <div className="space-y-2">
                        <span className="block text-[12px] font-semibold text-ink-soft">面板质感</span>
                        <div role="group" aria-labelledby="surface-label" className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                          {SURFACE_OPTIONS.map((item) => {
                            const selected = appearance.surface === item.value;
                            return (
                              <button
                                key={item.value}
                                type="button"
                                data-surface-choice={item.value}
                                aria-pressed={selected}
                                onClick={() => setAppearance({ surface: item.value })}
                                className={cardBtnClass(selected)}
                              >
                                <span className="min-w-0 flex-1">
                                  <span className="block truncate text-[12.5px] font-medium text-ink">{item.label}</span>
                                  <span className="block truncate text-[11px] text-ink-faint">{item.note}</span>
                                </span>
                              </button>
                            );
                          })}
                        </div>
                      </div>

                      <div className="space-y-2 border-t border-hairline/70 pt-3.5">
                        <span id="button-style-label" className="block text-[12px] font-semibold text-ink-soft">主按钮样式</span>
                        <div role="group" aria-labelledby="button-style-label" className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                          {BUTTON_STYLE_OPTIONS.map((item) => {
                            const selected = appearance.buttonStyle === item.value;
                            return (
                              <button
                                key={item.value}
                                type="button"
                                data-button-style-choice={item.value}
                                aria-pressed={selected}
                                onClick={() => setAppearance({ buttonStyle: item.value })}
                                className={cardBtnClass(selected)}
                              >
                                <span
                                  aria-hidden="true"
                                  className="inline-flex h-5 shrink-0 items-center rounded-[5px] border px-1.5 text-[10px] font-semibold"
                                  style={{
                                    backgroundColor: item.previewBg,
                                    color: item.previewFg,
                                    borderColor: item.previewBorder,
                                  }}
                                >
                                  Aa
                                </span>
                                <span className="min-w-0 flex-1">
                                  <span className="block truncate text-[12.5px] font-medium text-ink">{item.label}</span>
                                  <span className="block truncate text-[11px] text-ink-faint">{item.note}</span>
                                </span>
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    </div>
                  </div>

                  <div data-settings-subtopic="avatar" data-settings-field>
                    <div className="nova-settings-topic-head">
                      <h3 id="avatar-style-label" className="nova-settings-topic-title">助手形象</h3>
                    </div>
                    <div className="nova-settings-card flex flex-wrap items-center justify-between gap-3 p-4 sm:p-5">
                      <span className="text-[12.5px] text-ink-soft">在消息和侧栏中展示的助手图标风格</span>
                      <div className="flex items-center gap-3">
                        <div className="flex items-center gap-1.5 rounded-[8px] border border-hairline/70 bg-well/70 px-2 py-1" aria-hidden="true">
                          <AgentAvatar role="general" variant={avatarChoice} size={24} />
                          <AgentAvatar role="xiaomajiang" variant={avatarChoice} size={24} />
                          <AgentAvatar role="workbench" variant={avatarChoice} size={24} />
                        </div>
                        <SegmentedControl<ProductAvatarStyle>
                          ariaLabelledBy="avatar-style-label"
                          dataAttr="data-avatar-style-choice"
                          value={avatarChoice}
                          onChange={(avatarStyle) => setAppearance({ avatarStyle })}
                          choices={[
                            { value: 'companion', label: '伙伴' },
                            { value: 'geometric', label: '几何' },
                          ]}
                        />
                      </div>
                    </div>
                  </div>
                </section>
              </div>
            )}

            {activeTab === 'typography' && (
              <div
                id="settings-panel-typography"
                role="tabpanel"
                aria-labelledby="settings-tab-typography"
                tabIndex={0}
              >
                <section
                  id="st-card-typography"
                  data-settings-card="st-card-typography"
                  className="space-y-6"
                >
                  {showCjkQuickBanner && (
                    <div className="flex flex-wrap items-center justify-between gap-3 rounded-[12px] border border-selected-ink/30 bg-selected/55 px-4 py-3 text-[12px] text-ink">
                      <span className="min-w-0 flex-1 font-medium text-ink">
                        推荐下载可变中文字体，支持平滑调节粗细：
                      </span>
                      <div className="flex flex-wrap shrink-0 items-center gap-1.5">
                        <Button
                          type="button"
                          size="xs"
                          variant="primary"
                          loading={busyId === 'noto-sans-sc'}
                          disabled={busyId !== null}
                          onClick={() => {
                            setFontTab('cjk');
                            void download('noto-sans-sc').then((ok) => {
                              if (ok) selectFont('cjkFont', 'noto-sans-sc');
                            });
                          }}
                        >
                          <Download size={12} strokeWidth={ICON_STROKE_WIDTH} />
                          思源黑体 VF
                        </Button>
                        <Button
                          type="button"
                          size="xs"
                          variant="secondary"
                          loading={busyId === 'noto-serif-sc'}
                          disabled={busyId !== null}
                          onClick={() => {
                            setFontTab('cjk');
                            void download('noto-serif-sc').then((ok) => {
                              if (ok) selectFont('cjkFont', 'noto-serif-sc');
                            });
                          }}
                        >
                          <Download size={12} strokeWidth={ICON_STROKE_WIDTH} />
                          思源宋体 VF
                        </Button>
                        <Button
                          type="button"
                          size="xs"
                          variant="secondary"
                          loading={busyId === 'misans-vf'}
                          disabled={busyId !== null}
                          onClick={() => {
                            setFontTab('cjk');
                            void download('misans-vf').then((ok) => {
                              if (ok) selectFont('cjkFont', 'misans-vf');
                            });
                          }}
                        >
                          <Download size={12} strokeWidth={ICON_STROKE_WIDTH} />
                          MiSans VF
                        </Button>
                      </div>
                    </div>
                  )}

                  <div data-settings-subtopic="typo-preview">
                    <div className="nova-settings-topic-head">
                      <h3 className="nova-settings-topic-title">排版预览</h3>
                    </div>
                    <div
                      data-typography-preview
                      className="overflow-hidden rounded-[14px] border border-hairline-strong/70 bg-paper shadow-[var(--shadow-card)]"
                    >
                      <div
                        className="space-y-[var(--nova-message-gap,10px)]"
                        style={{
                          paddingBlock: 'var(--nova-chat-gutter-y, 14px)',
                          paddingInline: 'var(--nova-chat-gutter-x, 20px)',
                        }}
                      >
                        <div className="flex justify-end">
                          <div className="max-w-[82%] rounded-[var(--nova-bubble-radius,13.5px)] border border-[color:var(--nova-frame-border,var(--color-hairline))] bg-bubble-user px-[var(--nova-bubble-pad-x,12.5px)] py-[var(--nova-bubble-pad-y,7px)] text-[length:var(--nova-chat-font-size,13.5px)] leading-[var(--nova-line-height,1.5)] text-ink shadow-[var(--nova-frame-shadow,var(--shadow-rim-top))]">
                            中英混排和代码块效果示例：Hello NOVA 2026
                          </div>
                        </div>
                        <div className="nova-prose">
                          <p>
                            当前字号 <code data-streamdown="inline-code">{prefs.fontSize}px</code> · 粗细{' '}
                            <code data-streamdown="inline-code">{prefs.fontWeight}</code> · 密度{' '}
                            <code data-streamdown="inline-code">{prefs.density}%</code>，调整下方滑块可实时预览效果：
                          </p>
                          <div data-streamdown="code-block">
                            <div data-streamdown="code-block-header" className="flex items-center justify-between">
                              <span>python</span>
                            </div>
                            <div data-streamdown="code-block-body">
                              <pre>
                                <code>{`def format_density(size: float = ${prefs.fontSize}) -> str:\n    return f"readable & clean ({size}px)"`}</code>
                              </pre>
                            </div>
                          </div>
                        </div>
                      </div>
                    </div>
                  </div>

                  <div data-settings-subtopic="typo-density">
                    <div className="nova-settings-topic-head">
                      <h3 className="nova-settings-topic-title">字号与间距</h3>
                    </div>
                    <div className="nova-settings-card space-y-4 p-4 sm:p-5">
                      <DensityControls
                        prefs={prefs}
                        onUpdate={updateReading}
                        onDensityChange={setDensity}
                        onReset={resetReading}
                      />

                      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-hairline/70 pt-3.5">
                        <div>
                          <span id="prose-style-label" className="block text-[13px] font-medium text-ink">回答字体风格</span>
                          <span className="block text-[11.5px] text-ink-faint">无衬线适合快速浏览，衬线适合长文阅读</span>
                        </div>
                        <SegmentedControl<'sans' | 'serif'>
                          ariaLabelledBy="prose-style-label"
                          dataAttr="data-prose-style-choice"
                          value={prefs.proseStyle}
                          onChange={(proseStyle) => updateReading({ proseStyle })}
                          choices={[
                            { value: 'sans', label: '无衬线' },
                            { value: 'serif', label: '衬线' },
                          ]}
                        />
                      </div>
                    </div>
                  </div>

                  <div data-settings-subtopic="font-catalog">
                    <div className="nova-settings-topic-head">
                      <div className="flex items-center gap-2">
                        <h3 className="nova-settings-topic-title">字体库</h3>
                        <Badge tone="neutral" size="sm">
                          缓存 {formatBytes(cacheBytes)}
                        </Badge>
                      </div>
                      <SegmentedControl<FontCategory>
                        size="sm"
                        ariaLabel="字体分类"
                        value={fontTab}
                        onChange={setFontTab}
                        choices={FONT_CATEGORIES.map((c) => ({ value: c.id, label: c.label }))}
                      />
                    </div>
                    <div className="nova-settings-card space-y-3 p-4 sm:p-5">
                      {fontError && (
                        <Notice tone="warning" role="status">
                          字体下载失败：{fontError}（仍保留当前本地字体）
                        </Notice>
                      )}

                      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2" data-font-catalog={fontTab}>
                        {categoryFonts.map((font) => {
                          const active = selectedFontId === font.id;
                          const usable = font.bundled || font.cached;
                          const loading = busyId === font.id;
                          return (
                            <div
                              key={font.id}
                              data-font-item={font.id}
                              className={`flex flex-col justify-between gap-2.5 rounded-[10px] border p-3 transition-colors duration-[var(--kiki-motion-quick)] ${
                                active
                                  ? 'border-selected-ink bg-selected/40 shadow-[var(--shadow-control)]'
                                  : 'border-hairline bg-well/60 hover:border-hairline-strong hover:bg-well'
                              }`}
                            >
                              <div className="space-y-1">
                                <div className="flex items-center justify-between gap-2">
                                  <span className="truncate text-[13px] font-medium text-ink">{font.name}</span>
                                  <Badge
                                    tone={active ? 'selected' : font.bundled ? 'neutral' : font.cached ? 'success' : 'neutral'}
                                    size="sm"
                                  >
                                    {active ? '使用中' : font.bundled ? '内置' : font.cached ? formatBytes(font.bytes) : font.size_hint}
                                  </Badge>
                                </div>
                                <p className="text-[11.5px] leading-snug text-ink-faint">{font.description}</p>
                              </div>

                              <div className="flex items-center justify-between gap-2 pt-0.5">
                                {usable ? (
                                  <Button
                                    type="button"
                                    size="xs"
                                    variant={active ? 'secondary' : 'primary'}
                                    disabled={active || loading}
                                    onClick={() => selectFont(activeCategoryMeta.prefKey, font.id)}
                                  >
                                    {active ? (
                                      <>
                                        <Check size={12} strokeWidth={ICON_STROKE_WIDTH} />
                                        已启用
                                      </>
                                    ) : (
                                      '使用'
                                    )}
                                  </Button>
                                ) : (
                                  <Button
                                    type="button"
                                    size="xs"
                                    variant="secondary"
                                    loading={loading}
                                    disabled={busyId !== null}
                                    onClick={() => {
                                      void download(font.id).then((ok) => {
                                        if (ok) selectFont(activeCategoryMeta.prefKey, font.id);
                                      });
                                    }}
                                  >
                                    <Download size={12} strokeWidth={ICON_STROKE_WIDTH} />
                                    下载并启用
                                  </Button>
                                )}

                                {font.cached && !font.bundled && (
                                  <IconButton
                                    size="xs"
                                    variant="ghost"
                                    aria-label={`删除 ${font.name} 缓存`}
                                    title="删除本地字体缓存"
                                    disabled={loading}
                                    onClick={() => {
                                      void remove(font.id).then((ok) => {
                                        if (ok && active) {
                                          const fallbackId =
                                            font.category === 'sans'
                                              ? 'plus-jakarta-sans'
                                              : font.category === 'cjk'
                                                ? 'system-cjk'
                                                : font.category === 'serif'
                                                  ? 'newsreader'
                                                  : 'jetbrains-mono';
                                          updateReading({ [activeCategoryMeta.prefKey]: fallbackId });
                                        }
                                      });
                                    }}
                                    icon={<Trash2 size={12} strokeWidth={ICON_STROKE_WIDTH} />}
                                  />
                                )}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  </div>
                </section>
              </div>
            )}

            {activeTab === 'runtime' && (
              <div id="settings-panel-runtime" role="tabpanel" aria-labelledby="settings-tab-runtime" tabIndex={0}>
                <PluginErrorBoundary pluginId="settings-runtime">
                  <RuntimeSettings embedded />
                  <DesktopUpdates />
                </PluginErrorBoundary>
              </div>
            )}

            {activeTab === 'storage' && (
              <div id="settings-panel-storage" role="tabpanel" aria-labelledby="settings-tab-storage" tabIndex={0}>
                <PluginErrorBoundary pluginId="settings-storage">
                  <StorageSettings onOpenTrash={onOpenTrash} />
                </PluginErrorBoundary>
              </div>
            )}

            {activeTab === 'web-search' && (
              <div id="settings-panel-web-search" role="tabpanel" aria-labelledby="settings-tab-web-search" tabIndex={0}>
                <PluginErrorBoundary pluginId="settings-web-search">
                  <WebSearchSettings embedded />
                </PluginErrorBoundary>
              </div>
            )}

            {activeTab === 'model-sync' && (
              <div id="settings-panel-model-sync" role="tabpanel" aria-labelledby="settings-tab-model-sync" tabIndex={0}>
                <PluginErrorBoundary pluginId="settings-model-sync">
                  <ModelSyncSettings />
                </PluginErrorBoundary>
              </div>
            )}

            {activeTab === 'remote' && (
              <div id="settings-panel-remote" role="tabpanel" aria-labelledby="settings-tab-remote" tabIndex={0} className="space-y-6">
                <PluginErrorBoundary pluginId="settings-remote">
                  <NovaLinkSettings />
                </PluginErrorBoundary>
              </div>
            )}
          </div>
        </main>
      </div>
    </div>
  );
}
