import {
  applyAppearance,
  applyTheme,
  DEFAULT_APPEARANCE,
  type AvatarStylePreset,
  type DarkTone,
  type MaterialPreset,
  type PalettePreset,
} from '../theme';

export type PreviewTheme = 'light' | 'dark';

export type PreviewScene =
  | 'workspace'
  | 'workspace-pane'
  | 'material-pane'
  | 'palette-compare'
  | 'material-compare'
  | 'avatar-compare'
  | 'dark-compare'
  | 'hero-controls';

export interface PreviewState {
  theme: PreviewTheme;
  darkTone: DarkTone;
  palette: PalettePreset;
  material: MaterialPreset;
  avatar: AvatarStylePreset;
  scene: PreviewScene;
  chrome: boolean;
  popover: boolean;
  motion: 'auto' | 'reduce';
}

export const DEFAULT_PREVIEW_STATE: PreviewState = {
  theme: 'light',
  darkTone: DEFAULT_APPEARANCE.darkTone,
  palette: DEFAULT_APPEARANCE.palette,
  material: DEFAULT_APPEARANCE.material,
  avatar: DEFAULT_APPEARANCE.avatarStyle,
  scene: 'workspace',
  chrome: true,
  popover: false,
  motion: 'auto',
};

const VALID_SCENES = new Set<PreviewScene>([
  'workspace',
  'workspace-pane',
  'material-pane',
  'palette-compare',
  'material-compare',
  'avatar-compare',
  'dark-compare',
  'hero-controls',
]);

export function parsePreviewParams(search: string): PreviewState {
  const params = new URLSearchParams(search);
  const theme = params.get('theme') === 'dark' ? 'dark' : 'light';
  const darkToneRaw = params.get('darkTone');
  const darkTone: DarkTone =
    darkToneRaw === 'inkstone' || darkToneRaw === 'espresso' || darkToneRaw === 'obsidian'
      ? darkToneRaw
      : DEFAULT_PREVIEW_STATE.darkTone;
  const paletteRaw = params.get('palette');
  const palette: PalettePreset =
    paletteRaw === 'porcelain' ||
    paletteRaw === 'botanical' ||
    paletteRaw === 'jade' ||
    paletteRaw === 'editorial'
      ? paletteRaw
      : paletteRaw === 'sunlit'
        ? 'jade'
        : paletteRaw === 'sage'
          ? 'botanical'
          : DEFAULT_PREVIEW_STATE.palette;
  const materialRaw = params.get('material');
  const material: MaterialPreset =
    materialRaw === 'tactile' ||
    materialRaw === 'frosted' ||
    materialRaw === 'hybrid' ||
    materialRaw === 'crisp'
      ? materialRaw
      : DEFAULT_PREVIEW_STATE.material;
  const avatarRaw = params.get('avatar');
  const avatar: AvatarStylePreset =
    avatarRaw === 'geometric' || avatarRaw === 'companion' || avatarRaw === 'seal'
      ? avatarRaw
      : DEFAULT_PREVIEW_STATE.avatar;
  const sceneRaw = params.get('scene') as PreviewScene | null;
  const scene: PreviewScene =
    sceneRaw && VALID_SCENES.has(sceneRaw) ? sceneRaw : DEFAULT_PREVIEW_STATE.scene;
  const chrome = params.get('chrome') !== '0';
  const popover = params.get('popover') === '1';
  const motion = params.get('motion') === 'reduce' ? 'reduce' : 'auto';

  return {
    theme,
    darkTone,
    palette,
    material,
    avatar,
    scene,
    chrome,
    popover,
    motion,
  };
}

export function buildPreviewQuery(
  state: PreviewState,
  overrides: Partial<PreviewState> = {},
): string {
  const next: PreviewState = { ...state, ...overrides };
  const params = new URLSearchParams();
  params.set('scene', next.scene);
  params.set('chrome', next.chrome ? '1' : '0');
  params.set('theme', next.theme);
  params.set('darkTone', next.darkTone);
  params.set('palette', next.palette);
  params.set('material', next.material);
  params.set('avatar', next.avatar);
  if (next.popover) params.set('popover', '1');
  if (next.motion === 'reduce') params.set('motion', 'reduce');
  return `?${params.toString()}`;
}

export function applyPreviewDomState(state: PreviewState): void {
  applyTheme(state.theme);
  applyAppearance({
    darkTone: state.darkTone,
    palette: state.palette,
    material: state.material,
    avatarStyle: state.avatar,
  });
  if (state.motion === 'reduce') {
    document.documentElement.dataset.kikiMotion = 'reduce';
  } else {
    delete document.documentElement.dataset.kikiMotion;
  }
}
