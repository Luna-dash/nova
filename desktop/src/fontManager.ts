/** Curated downloadable font manager & CSS stack resolver for NOVA Desktop. */
import { useCallback, useEffect, useState } from 'react';
import type { FontCatalogItem } from './api';
import { getBridgeClient } from './bridge';

export type FontCategory = 'sans' | 'cjk' | 'serif' | 'mono';

export const BUILTIN_FONTS: readonly FontCatalogItem[] = [
  {
    id: 'plus-jakarta-sans',
    name: 'Plus Jakarta Sans Variable',
    category: 'sans',
    family: 'Plus Jakarta Sans Variable',
    bundled: true,
    cached: false,
    status: 'bundled',
    size_hint: '内置',
    bytes: 0,
    description: '圆润清晰的默认无衬线字体',
  },
  {
    id: 'instrument-sans',
    name: 'Instrument Sans Variable',
    category: 'sans',
    family: 'Instrument Sans Variable',
    bundled: true,
    cached: false,
    status: 'bundled',
    size_hint: '内置',
    bytes: 0,
    description: '紧凑利落的无衬线字体',
  },
  {
    id: 'geist',
    name: 'Geist Variable',
    category: 'sans',
    family: 'Geist Variable',
    bundled: false,
    cached: false,
    status: 'available',
    size_hint: '~70 KB',
    bytes: 0,
    description: '现代极简无衬线字体',
  },
  {
    id: 'dm-sans',
    name: 'DM Sans Variable',
    category: 'sans',
    family: 'DM Sans Variable',
    bundled: false,
    cached: false,
    status: 'available',
    size_hint: '~42 KB',
    bytes: 0,
    description: '小字号依然清晰的柔和无衬线',
  },
  {
    id: 'inter',
    name: 'Inter Variable',
    category: 'sans',
    family: 'Inter Variable',
    bundled: false,
    cached: false,
    status: 'available',
    size_hint: '~105 KB',
    bytes: 0,
    description: '高辨识度经典界面字体',
  },
  {
    id: 'system-cjk',
    name: '系统默认黑体',
    category: 'cjk',
    family: '',
    bundled: true,
    cached: false,
    status: 'bundled',
    size_hint: '内置',
    bytes: 0,
    description: '调用系统自带中文字体，免下载',
  },
  {
    id: 'noto-sans-sc',
    name: '思源黑体 Variable',
    category: 'cjk',
    family: 'Noto Sans SC Variable',
    bundled: false,
    cached: false,
    status: 'available',
    size_hint: '~4.3 MB',
    bytes: 0,
    description: '笔画匀称的可变黑体，粗细可调',
  },
  {
    id: 'noto-serif-sc',
    name: '思源宋体 Variable',
    category: 'cjk',
    family: 'Noto Serif SC Variable',
    bundled: false,
    cached: false,
    status: 'available',
    size_hint: '~5.8 MB',
    bytes: 0,
    description: '书卷风可变宋体，建议粗细 470+',
  },
  {
    id: 'misans-vf',
    name: '小米 MiSans Variable',
    category: 'cjk',
    family: 'MiSans',
    bundled: false,
    cached: false,
    status: 'available',
    size_hint: '~5.2 MB',
    bytes: 0,
    description: '现代几何黑体，小字清晰锐利',
  },
  {
    id: 'chiron-goround-tc',
    name: '昭源圆体 Variable',
    category: 'cjk',
    family: 'Chiron GoRound TC Variable',
    bundled: false,
    cached: false,
    status: 'available',
    size_hint: '~16.5 MB',
    bytes: 0,
    description: '温润柔和的中文圆体',
  },
  {
    id: 'lxgw-wenkai-screen',
    name: '霞鹜文楷屏幕版',
    category: 'cjk',
    family: 'LXGW WenKai Screen R',
    bundled: false,
    cached: false,
    status: 'available',
    size_hint: '~4.3 MB',
    bytes: 0,
    description: '手书楷体风格，适合长文阅读',
  },
  {
    id: 'newsreader',
    name: 'Newsreader Variable',
    category: 'serif',
    family: 'Newsreader Variable',
    bundled: true,
    cached: false,
    status: 'bundled',
    size_hint: '内置',
    bytes: 0,
    description: '默认刊物风格衬线字体',
  },
  {
    id: 'literata',
    name: 'Literata Variable',
    category: 'serif',
    family: 'Literata Variable',
    bundled: false,
    cached: false,
    status: 'available',
    size_hint: '~125 KB',
    bytes: 0,
    description: '适合长文阅读的书籍衬线体',
  },
  {
    id: 'lora',
    name: 'Lora Variable',
    category: 'serif',
    family: 'Lora Variable',
    bundled: false,
    cached: false,
    status: 'available',
    size_hint: '~62 KB',
    bytes: 0,
    description: '柔和优雅的书写衬线字体',
  },
  {
    id: 'jetbrains-mono',
    name: 'JetBrains Mono',
    category: 'mono',
    family: 'JetBrains Mono',
    bundled: true,
    cached: false,
    status: 'bundled',
    size_hint: '内置',
    bytes: 0,
    description: '默认代码等宽字体',
  },
  {
    id: 'geist-mono',
    name: 'Geist Mono Variable',
    category: 'mono',
    family: 'Geist Mono Variable',
    bundled: false,
    cached: false,
    status: 'available',
    size_hint: '~70 KB',
    bytes: 0,
    description: '简洁锐利的代码等宽字体',
  },
  {
    id: 'fira-code',
    name: 'Fira Code Variable',
    category: 'mono',
    family: 'Fira Code Variable',
    bundled: false,
    cached: false,
    status: 'available',
    size_hint: '~110 KB',
    bytes: 0,
    description: '清晰耐看的开源代码字体',
  },
  {
    id: 'ibm-plex-mono',
    name: 'IBM Plex Mono',
    category: 'mono',
    family: 'IBM Plex Mono',
    bundled: false,
    cached: false,
    status: 'available',
    size_hint: '~110 KB',
    bytes: 0,
    description: '稳重清晰的工程等宽字体',
  },
];

const FONT_FAMILY_BY_ID: Record<string, string> = Object.fromEntries(
  BUILTIN_FONTS.map((f) => [f.id, f.family]),
);

const loadedCssIds = new Map<string, string>();
const inFlightLoads = new Map<string, Promise<boolean>>();

function quoteFamily(family: string): string {
  return family ? `'${family.replace(/'/g, '')}', ` : '';
}

export function resolveFontStacks(selection: {
  sansFont: string;
  cjkFont: string;
  serifFont: string;
  monoFont: string;
  proseStyle: 'sans' | 'serif';
}): {
  sans: string;
  display: string;
  mono: string;
  prose: string;
} {
  const sansPrefix =
    selection.sansFont !== 'plus-jakarta-sans'
      ? quoteFamily(FONT_FAMILY_BY_ID[selection.sansFont] ?? '')
      : '';
  const cjkPrefix =
    selection.cjkFont !== 'system-cjk'
      ? quoteFamily(FONT_FAMILY_BY_ID[selection.cjkFont] ?? '')
      : '';
  const serifPrefix =
    selection.serifFont !== 'newsreader'
      ? quoteFamily(FONT_FAMILY_BY_ID[selection.serifFont] ?? '')
      : '';
  const monoPrefix =
    selection.monoFont !== 'jetbrains-mono'
      ? quoteFamily(FONT_FAMILY_BY_ID[selection.monoFont] ?? '')
      : '';

  // Keep built-in Plus Jakarta Sans / Instrument Sans / Newsreader / JetBrains Mono in the stack
  // so Latin glyphs and fallback metrics remain deterministic at all times.
  const sans = `${sansPrefix}'Plus Jakarta Sans Variable', 'Instrument Sans Variable', 'Instrument Sans', ${cjkPrefix}ui-sans-serif, system-ui, 'Segoe UI', 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans SC', sans-serif`;
  const display = `${serifPrefix}'Newsreader Variable', 'Newsreader', Georgia, ${cjkPrefix}'Songti SC', 'Noto Serif SC', 'SimSun', serif`;
  const mono = `${monoPrefix}'JetBrains Mono', ui-monospace, 'Cascadia Mono', Consolas, ${cjkPrefix}'PingFang SC', 'Microsoft YaHei', 'Noto Sans SC', monospace`;
  const prose =
    selection.proseStyle === 'serif'
      ? `${serifPrefix}'Newsreader Variable', 'Newsreader', Georgia, ${cjkPrefix}'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', 'Noto Sans SC', serif`
      : sans;

  return { sans, display, mono, prose };
}

export async function ensureFontLoaded(fontId: string): Promise<boolean> {
  if (typeof document === 'undefined') return false;
  if (!fontId || fontId === 'plus-jakarta-sans' || fontId === 'instrument-sans' || fontId === 'system-cjk' || fontId === 'newsreader' || fontId === 'jetbrains-mono') {
    return true;
  }
  if (loadedCssIds.has(fontId)) return true;
  const existing = inFlightLoads.get(fontId);
  if (existing) return existing;

  const task = (async () => {
    try {
      const inline = !('__TAURI_INTERNALS__' in window);
      const res = await getBridgeClient().call('fonts.css', { id: fontId, inline });
      if (!res?.css) return false;
      loadedCssIds.set(fontId, res.css);
      let style = document.head.querySelector<HTMLStyleElement>(`style[data-nova-font-id="${fontId}"]`);
      if (!style) {
        style = document.createElement('style');
        style.dataset.novaFontId = fontId;
        document.head.appendChild(style);
      }
      style.textContent = res.css;
      return true;
    } catch {
      return false;
    } finally {
      inFlightLoads.delete(fontId);
    }
  })();

  inFlightLoads.set(fontId, task);
  return task;
}

export function clearLoadedFontCss(fontId: string): void {
  loadedCssIds.delete(fontId);
  if (typeof document !== 'undefined') {
    document.head.querySelector(`style[data-nova-font-id="${fontId}"]`)?.remove();
  }
}

export function useFontCatalog() {
  const [fonts, setFonts] = useState<FontCatalogItem[]>([...BUILTIN_FONTS]);
  const [cacheBytes, setCacheBytes] = useState(0);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState('');

  const refresh = useCallback(async () => {
    try {
      const data = await getBridgeClient().call('fonts.catalog', {});
      if (data?.fonts?.length) {
        setFonts(data.fonts as unknown as FontCatalogItem[]);
        setCacheBytes(data.cache_bytes ?? 0);
      }
    } catch {
      // Fallback gracefully when running in mock/offline environments without font_catalog
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const download = useCallback(async (id: string) => {
    setBusyId(id);
    setError('');
    try {
      const res = await getBridgeClient().call('fonts.download', { id });
      if (res?.catalog?.fonts) {
        setFonts(res.catalog.fonts as unknown as FontCatalogItem[]);
        setCacheBytes(res.catalog.cache_bytes ?? 0);
      } else {
        await refresh();
      }
      clearLoadedFontCss(id);
      await ensureFontLoaded(id);
      return true;
    } catch (err) {
      setError(String(err));
      return false;
    } finally {
      setBusyId(null);
    }
  }, [refresh]);

  const remove = useCallback(async (id: string) => {
    setBusyId(id);
    setError('');
    try {
      const res = await getBridgeClient().call('fonts.remove', { id });
      clearLoadedFontCss(id);
      if (res?.catalog?.fonts) {
        setFonts(res.catalog.fonts as unknown as FontCatalogItem[]);
        setCacheBytes(res.catalog.cache_bytes ?? 0);
      } else {
        await refresh();
      }
      return true;
    } catch (err) {
      setError(String(err));
      return false;
    } finally {
      setBusyId(null);
    }
  }, [refresh]);

  return { fonts, cacheBytes, busyId, error, refresh, download, remove };
}
