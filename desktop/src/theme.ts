/** Local appearance preferences: orthogonal layers driven via data-* attributes on <html>.
 *  Layer 1: Layout (`data-layout`: floating | dual-rail | classic)
 *  Layer 2: Color Tone (`data-theme`, `data-palette`, `data-dark-tone`)
 *  Layer 3: Surface, Button Style & Ambient FX (`data-surface`, `data-button-style`, `data-ambient`)
 *  Layer 4: Typography & Density (readingPreferences.ts) + Avatar (`data-avatar-style`)
 */
import { useCallback, useEffect, useState } from 'react';

export type ThemePreference = 'light' | 'dark' | 'system';
export type LayoutPreset = 'floating' | 'dual-rail' | 'classic';
export type PalettePreset = 'porcelain' | 'botanical' | 'jade' | 'editorial';
export type DarkTone = 'espresso' | 'obsidian' | 'inkstone';
export type SurfacePreset = 'frosted' | 'tactile' | 'hybrid' | 'crisp';
export type MaterialPreset = SurfacePreset;
export type ButtonStylePreset = 'ink' | 'tinted' | 'solid';
export type AmbientPreset = 'soft' | 'vivid' | 'off';
export type AvatarStylePreset = 'geometric' | 'companion' | 'seal';
export type ProductAvatarStyle = 'geometric' | 'companion';

export interface DesignAppearance {
  layout: LayoutPreset;
  palette: PalettePreset;
  darkTone: DarkTone;
  surface: SurfacePreset;
  /** Legacy alias kept in sync with `surface` for backwards compatibility. */
  material: SurfacePreset;
  buttonStyle: ButtonStylePreset;
  ambient: AmbientPreset;
  avatarStyle: ProductAvatarStyle;
}

export interface AppearanceCombo {
  id: 'vetta-porcelain' | 'tinted-botanical' | 'tactile-studio';
  label: string;
  tagline: string;
  swatches: [string, string, string];
  patch: Pick<
    DesignAppearance,
    'layout' | 'palette' | 'darkTone' | 'surface' | 'buttonStyle' | 'ambient'
  >;
}

export const APPEARANCE_COMBOS: readonly AppearanceCombo[] = [
  {
    id: 'vetta-porcelain',
    label: '净雅晨光',
    tagline: '暖白浅底 · 墨色主钮',
    swatches: ['#faf5ee', '#1e222b', '#d14012'],
    patch: {
      layout: 'floating',
      palette: 'porcelain',
      darkTone: 'espresso',
      surface: 'frosted',
      buttonStyle: 'ink',
      ambient: 'soft',
    },
  },
  {
    id: 'tinted-botanical',
    label: '淡彩青柠',
    tagline: '青柠浅底 · 淡彩主钮',
    swatches: ['#f8f7f2', '#e0f2fe', '#0277b6'],
    patch: {
      layout: 'floating',
      palette: 'botanical',
      darkTone: 'inkstone',
      surface: 'frosted',
      buttonStyle: 'tinted',
      ambient: 'vivid',
    },
  },
  {
    id: 'tactile-studio',
    label: '双轨精工',
    tagline: '固定图标栏 · 立体质感',
    swatches: ['#f3ede3', '#0f6b63', '#1e222b'],
    patch: {
      layout: 'dual-rail',
      palette: 'jade',
      darkTone: 'obsidian',
      surface: 'tactile',
      buttonStyle: 'ink',
      ambient: 'soft',
    },
  },
];

export const PRODUCT_AVATAR_STYLES: readonly ProductAvatarStyle[] = ['companion', 'geometric'];

export const DEFAULT_APPEARANCE: DesignAppearance = {
  layout: 'floating',
  palette: 'porcelain',
  darkTone: 'espresso',
  surface: 'frosted',
  material: 'frosted',
  buttonStyle: 'ink',
  ambient: 'soft',
  avatarStyle: 'companion',
};

const key = 'nova-theme';
const appearanceKey = 'nova-appearance';

export function readTheme(): ThemePreference {
  try {
    const value = localStorage.getItem(key);
    if (value === 'light' || value === 'dark' || value === 'system') return value;
    const previous = localStorage.getItem('nova-dark');
    return previous === 'true' ? 'dark' : previous === 'false' ? 'light' : 'system';
  } catch {
    return 'system';
  }
}

let themeSwitchTimer: ReturnType<typeof setTimeout> | undefined;

export function applyTheme(preference: ThemePreference) {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  const prefersDark =
    typeof matchMedia === 'function' && matchMedia('(prefers-color-scheme: dark)').matches;
  const dark = preference === 'dark' || (preference === 'system' && prefersDark);
  const nextTheme = dark ? 'dark' : 'light';
  const prevTheme = root.dataset.theme;

  if (prevTheme && prevTheme !== nextTheme) {
    if (themeSwitchTimer !== undefined && typeof globalThis.clearTimeout === 'function') {
      globalThis.clearTimeout(themeSwitchTimer);
      themeSwitchTimer = undefined;
    }
    root.dataset.themeSwitching = '1';
    root.dataset.theme = nextTheme;
    root.style.colorScheme = nextTheme;
    void root.offsetHeight;
    if (typeof globalThis.setTimeout === 'function') {
      themeSwitchTimer = globalThis.setTimeout(() => {
        themeSwitchTimer = undefined;
        void root.offsetHeight;
        delete root.dataset.themeSwitching;
      }, 0);
    } else {
      delete root.dataset.themeSwitching;
    }
    return;
  }

  root.dataset.theme = nextTheme;
  root.style.colorScheme = nextTheme;
}

export function useTheme() {
  const [theme, setTheme] = useState<ThemePreference>(readTheme);
  useEffect(() => {
    applyTheme(theme);
    try {
      localStorage.setItem(key, theme);
    } catch {
      /* Session-only if storage is unavailable. */
    }
    if (typeof matchMedia !== 'function') return;
    const media = matchMedia('(prefers-color-scheme: dark)');
    const change = () => {
      if (theme === 'system') applyTheme(theme);
    };
    media.addEventListener('change', change);
    return () => media.removeEventListener('change', change);
  }, [theme]);
  return [theme, setTheme] as const;
}

function isLayoutPreset(v: unknown): v is LayoutPreset {
  return v === 'dual-rail' || v === 'floating' || v === 'classic';
}
function isPalettePreset(v: unknown): v is PalettePreset {
  return v === 'porcelain' || v === 'botanical' || v === 'jade' || v === 'editorial';
}
function isDarkTone(v: unknown): v is DarkTone {
  return v === 'espresso' || v === 'obsidian' || v === 'inkstone';
}
function isSurfacePreset(v: unknown): v is SurfacePreset {
  return v === 'frosted' || v === 'tactile' || v === 'hybrid' || v === 'crisp';
}
function isButtonStylePreset(v: unknown): v is ButtonStylePreset {
  return v === 'ink' || v === 'tinted' || v === 'solid';
}
function isAmbientPreset(v: unknown): v is AmbientPreset {
  return v === 'soft' || v === 'vivid' || v === 'off';
}
function isAvatarStylePreset(v: unknown): v is ProductAvatarStyle {
  return v === 'geometric' || v === 'companion';
}

function migratePalette(v: unknown): PalettePreset {
  if (isPalettePreset(v)) return v;
  if (v === 'sunlit') return 'jade';
  if (v === 'sage') return 'botanical';
  return DEFAULT_APPEARANCE.palette;
}

export function readAppearance(): DesignAppearance {
  try {
    const raw = localStorage.getItem(appearanceKey);
    if (!raw) return DEFAULT_APPEARANCE;
    const parsed = JSON.parse(raw) as Record<string, unknown> | null;
    if (!parsed || typeof parsed !== 'object') return DEFAULT_APPEARANCE;

    const surface = isSurfacePreset(parsed.surface)
      ? parsed.surface
      : isSurfacePreset(parsed.material) && parsed.layout !== undefined
        ? parsed.material
        : DEFAULT_APPEARANCE.surface;

    return {
      layout: isLayoutPreset(parsed.layout) ? parsed.layout : DEFAULT_APPEARANCE.layout,
      palette:
        parsed.layout !== undefined || parsed.surface !== undefined
          ? migratePalette(parsed.palette)
          : parsed.palette === 'sunlit'
            ? 'jade'
            : parsed.palette === 'sage'
              ? 'botanical'
              : DEFAULT_APPEARANCE.palette,
      darkTone: isDarkTone(parsed.darkTone) ? parsed.darkTone : DEFAULT_APPEARANCE.darkTone,
      surface,
      material: surface,
      buttonStyle: isButtonStylePreset(parsed.buttonStyle)
        ? parsed.buttonStyle
        : DEFAULT_APPEARANCE.buttonStyle,
      ambient: isAmbientPreset(parsed.ambient) ? parsed.ambient : DEFAULT_APPEARANCE.ambient,
      avatarStyle: isAvatarStylePreset(parsed.avatarStyle)
        ? parsed.avatarStyle
        : DEFAULT_APPEARANCE.avatarStyle,
    };
  } catch {
    return DEFAULT_APPEARANCE;
  }
}

export function applyAppearance(
  appearance: Partial<Omit<DesignAppearance, 'avatarStyle'> & { avatarStyle: AvatarStylePreset }>,
) {
  if (typeof document === 'undefined') return;
  const root = document.documentElement;
  if (appearance.layout !== undefined) root.dataset.layout = appearance.layout;
  if (appearance.palette !== undefined) root.dataset.palette = appearance.palette;
  if (appearance.darkTone !== undefined) root.dataset.darkTone = appearance.darkTone;
  const surface = appearance.surface ?? appearance.material;
  if (surface !== undefined) {
    root.dataset.surface = surface;
    root.dataset.material = surface;
  }
  if (appearance.buttonStyle !== undefined) root.dataset.buttonStyle = appearance.buttonStyle;
  if (appearance.ambient !== undefined) root.dataset.ambient = appearance.ambient;
  if (appearance.avatarStyle !== undefined) root.dataset.avatarStyle = appearance.avatarStyle;
}

const appearanceListeners = new Set<(next: DesignAppearance) => void>();

function broadcastAppearance(next: DesignAppearance) {
  applyAppearance(next);
  try {
    localStorage.setItem(appearanceKey, JSON.stringify(next));
  } catch {
    /* Session-only if storage is unavailable. */
  }
  appearanceListeners.forEach((fn) => fn(next));
}

export function useAppearance() {
  const [appearance, setAppearanceState] = useState<DesignAppearance>(readAppearance);

  useEffect(() => {
    appearanceListeners.add(setAppearanceState);
    applyAppearance(appearance);
    return () => {
      appearanceListeners.delete(setAppearanceState);
    };
  }, []);

  const setAppearance = useCallback(
    (updater: Partial<DesignAppearance> | ((prev: DesignAppearance) => DesignAppearance)) => {
      const current = readAppearance();
      const raw = typeof updater === 'function' ? updater(current) : { ...current, ...updater };
      const nextSurface = isSurfacePreset(raw.surface)
        ? raw.surface
        : isSurfacePreset(raw.material)
          ? raw.material
          : current.surface;
      const next: DesignAppearance = {
        layout: isLayoutPreset(raw.layout) ? raw.layout : current.layout,
        palette: isPalettePreset(raw.palette) ? raw.palette : current.palette,
        darkTone: isDarkTone(raw.darkTone) ? raw.darkTone : current.darkTone,
        surface: nextSurface,
        material: nextSurface,
        buttonStyle: isButtonStylePreset(raw.buttonStyle) ? raw.buttonStyle : current.buttonStyle,
        ambient: isAmbientPreset(raw.ambient) ? raw.ambient : current.ambient,
        avatarStyle: isAvatarStylePreset(raw.avatarStyle) ? raw.avatarStyle : current.avatarStyle,
      };
      setAppearanceState(next);
      broadcastAppearance(next);
    },
    [],
  );

  return [appearance, setAppearance] as const;
}
