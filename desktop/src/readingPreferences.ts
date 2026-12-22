/** Harmonized stepless conversation density, font size, frame weight, margins & font pairing. */
import { useCallback, useEffect, useState } from 'react';
import { ensureFontLoaded, resolveFontStacks } from './fontManager';

export const READING_STORAGE_KEY = 'nova-reading-spacing';

export interface ReadingPreferences {
  /** Base conversation font size in px (stepless 11.5 .. 18.0, default 13.5 for higher capacity). */
  fontSize: number;
  /** Stepless variable body font weight (340 .. 560, default 400; 470–500 makes Songti crisp on Windows). */
  fontWeight: number;
  /** Comprehensive density slider (0 = ultra-compact, 100 = airy, default 35). */
  density: number;
  /** Frame / card visual weight (0 = whisper-light, 100 = rich tactile borders/shadows, default 50). */
  frameWeight: number;
  /** Horizontal stage margin & column measure balance (0 = wide high-capacity, 100 = book page, default 35). */
  gutter: number;
  /** Fine-tunable spacing values (automatically harmonized when `density` moves). */
  message: number;
  line: number;
  paragraph: number;
  /** Font family selections (bundled or on-demand downloaded). */
  sansFont: string;
  cjkFont: string;
  serifFont: string;
  monoFont: string;
  proseStyle: 'sans' | 'serif';
}

export const DEFAULT_READING_PREFS: ReadingPreferences = {
  fontSize: 13.5,
  fontWeight: 400,
  density: 35,
  frameWeight: 50,
  gutter: 35,
  message: 10,
  line: 1.5,
  paragraph: 5,
  sansFont: 'plus-jakarta-sans',
  cjkFont: 'system-cjk',
  serifFont: 'newsreader',
  monoFont: 'jetbrains-mono',
  proseStyle: 'sans',
};

function clamp(v: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, v));
}

function lerp(a: number, b: number, t: number): number {
  return a + (b - a) * clamp(t, 0, 1);
}

export function deriveSpacingFromDensity(density: number): Pick<ReadingPreferences, 'message' | 'line' | 'paragraph'> {
  const t = clamp(density, 0, 100) / 100;
  return {
    message: Math.round(lerp(4, 22, t)),
    line: Number(lerp(1.34, 1.8, t).toFixed(2)),
    paragraph: Math.round(lerp(2, 11, t)),
  };
}

function readString(raw: unknown, fallback: string): string {
  return typeof raw === 'string' && /^[a-z0-9-]+$/.test(raw) ? raw : fallback;
}

export function readReadingPreferences(): ReadingPreferences {
  const result: ReadingPreferences = { ...DEFAULT_READING_PREFS };
  try {
    const saved = JSON.parse(localStorage.getItem(READING_STORAGE_KEY) || '{}') as Record<string, unknown>;
    if (!saved || typeof saved !== 'object') return result;

    if (typeof saved.fontSize === 'number' && Number.isFinite(saved.fontSize)) {
      result.fontSize = clamp(saved.fontSize, 11.5, 18);
    }
    if (typeof saved.fontWeight === 'number' && Number.isFinite(saved.fontWeight)) {
      result.fontWeight = Math.round(clamp(saved.fontWeight, 340, 560));
    }
    if (typeof saved.density === 'number' && Number.isFinite(saved.density)) {
      result.density = clamp(saved.density, 0, 100);
    }
    if (typeof saved.frameWeight === 'number' && Number.isFinite(saved.frameWeight)) {
      result.frameWeight = clamp(saved.frameWeight, 0, 100);
    }
    if (typeof saved.gutter === 'number' && Number.isFinite(saved.gutter)) {
      result.gutter = clamp(saved.gutter, 0, 100);
    }
    if (typeof saved.message === 'number' && Number.isFinite(saved.message)) {
      result.message = clamp(saved.message, 0, 40);
    }
    if (typeof saved.line === 'number' && Number.isFinite(saved.line)) {
      result.line = clamp(saved.line, 1.2, 2.2);
    }
    if (typeof saved.paragraph === 'number' && Number.isFinite(saved.paragraph)) {
      result.paragraph = clamp(saved.paragraph, 0, 24);
    }
    result.sansFont = readString(saved.sansFont, DEFAULT_READING_PREFS.sansFont);
    result.cjkFont = readString(saved.cjkFont, DEFAULT_READING_PREFS.cjkFont);
    result.serifFont = readString(saved.serifFont, DEFAULT_READING_PREFS.serifFont);
    result.monoFont = readString(saved.monoFont, DEFAULT_READING_PREFS.monoFont);
    result.proseStyle = saved.proseStyle === 'serif' ? 'serif' : 'sans';
  } catch {
    /* Keep defaults when storage is unavailable. */
  }
  return result;
}

export function applyReadingPreferences(prefs: ReadingPreferences): void {
  if (typeof document === 'undefined') return;
  const root = document.documentElement.style;
  const d = clamp(prefs.density, 0, 100) / 100;
  const w = clamp(prefs.frameWeight, 0, 100) / 100;
  const g = clamp(prefs.gutter, 0, 100) / 100;

  // Base reading typography, stepless variable weight & spacing
  const bodyWeight = Math.round(clamp(prefs.fontWeight ?? 400, 340, 560));
  const mediumWeight = Math.round(clamp(bodyWeight + 100, 500, 700));
  const strongWeight = Math.round(clamp(bodyWeight + 220, 620, 800));
  root.setProperty('--nova-chat-font-size', `${prefs.fontSize}px`);
  root.setProperty('--nova-body-weight', String(bodyWeight));
  root.setProperty('--nova-medium-weight', String(mediumWeight));
  root.setProperty('--nova-strong-weight', String(strongWeight));
  root.setProperty('--nova-message-gap', `${prefs.message}px`);
  root.setProperty('--nova-line-height', String(prefs.line));
  root.setProperty('--nova-paragraph-gap', `${prefs.paragraph}px`);

  // Harmonized container & frame padding driven by density
  root.setProperty('--nova-bubble-pad-y', `${lerp(5, 11, d).toFixed(1)}px`);
  root.setProperty('--nova-bubble-pad-x', `${lerp(10, 17, d).toFixed(1)}px`);
  root.setProperty('--nova-bubble-radius', `${lerp(11, 18, d).toFixed(1)}px`);
  root.setProperty('--nova-process-pad-y', `${lerp(5, 11, d).toFixed(1)}px`);
  root.setProperty('--nova-process-pad-x', `${lerp(9, 15, d).toFixed(1)}px`);
  root.setProperty('--nova-code-pad-y', `${lerp(8, 15, d).toFixed(1)}px`);
  root.setProperty('--nova-code-pad-x', `${lerp(11, 17, d).toFixed(1)}px`);
  root.setProperty('--nova-activity-min-h', `${lerp(22, 30, d).toFixed(1)}px`);

  // Frame / card visual weight (border strength, top rim, shadow depth)
  root.setProperty('--nova-frame-border-alpha', lerp(0.22, 1.0, w).toFixed(2));
  root.setProperty('--nova-frame-shadow-alpha', lerp(0.08, 1.45, w).toFixed(2));
  root.setProperty('--nova-frame-rim-alpha', lerp(0.18, 1.15, w).toFixed(2));

  // Harmonized margins & readable column measure
  root.setProperty('--nova-chat-gutter-x', `${lerp(10, 38, g).toFixed(1)}px`);
  root.setProperty('--nova-chat-gutter-y', `${lerp(8, 22, g).toFixed(1)}px`);
  root.setProperty('--kiki-chat-content-width', `${Math.round(lerp(940, 680, g))}px`);

  // Active font stacks
  const stacks = resolveFontStacks(prefs);
  root.setProperty('--font-sans', stacks.sans);
  root.setProperty('--font-display', stacks.display);
  root.setProperty('--font-mono', stacks.mono);
  root.setProperty('--nova-prose-font', stacks.prose);
  root.setProperty('--kiki-prose-font', stacks.prose);
}

const listeners = new Set<(next: ReadingPreferences) => void>();

function broadcastPreferences(next: ReadingPreferences): void {
  applyReadingPreferences(next);
  try {
    localStorage.setItem(READING_STORAGE_KEY, JSON.stringify(next));
  } catch {
    /* Session-only fallback. */
  }
  listeners.forEach((fn) => fn(next));
}

export function useReadingPreferences() {
  const [prefs, setPrefs] = useState<ReadingPreferences>(readReadingPreferences);

  useEffect(() => {
    listeners.add(setPrefs);
    applyReadingPreferences(prefs);
    void Promise.all([
      ensureFontLoaded(prefs.sansFont),
      ensureFontLoaded(prefs.cjkFont),
      ensureFontLoaded(prefs.serifFont),
      ensureFontLoaded(prefs.monoFont),
    ]);
    return () => {
      listeners.delete(setPrefs);
    };
  }, [prefs.sansFont, prefs.cjkFont, prefs.serifFont, prefs.monoFont]);

  const update = useCallback(
    (patch: Partial<ReadingPreferences> | ((prev: ReadingPreferences) => ReadingPreferences)) => {
      const current = readReadingPreferences();
      const raw = typeof patch === 'function' ? patch(current) : { ...current, ...patch };
      const next: ReadingPreferences = {
        ...raw,
        fontSize: clamp(raw.fontSize, 11.5, 18),
        fontWeight: Math.round(clamp(raw.fontWeight ?? current.fontWeight ?? 400, 340, 560)),
        density: clamp(raw.density, 0, 100),
        frameWeight: clamp(raw.frameWeight, 0, 100),
        gutter: clamp(raw.gutter, 0, 100),
        message: clamp(raw.message, 0, 40),
        line: clamp(raw.line, 1.2, 2.2),
        paragraph: clamp(raw.paragraph, 0, 24),
      };
      setPrefs(next);
      broadcastPreferences(next);
    },
    [],
  );

  const setDensity = useCallback(
    (density: number) => {
      const clamped = clamp(density, 0, 100);
      const derived = deriveSpacingFromDensity(clamped);
      update({ density: clamped, ...derived });
    },
    [update],
  );

  const reset = useCallback(() => {
    const next = { ...DEFAULT_READING_PREFS };
    setPrefs(next);
    broadcastPreferences(next);
  }, []);

  return { prefs, update, setDensity, reset };
}
