import { Badge, SegmentedControl, Switch } from '../components/ui';
import type {
  AvatarStylePreset,
  DarkTone,
  MaterialPreset,
  PalettePreset,
} from '../theme';
import type { PreviewScene, PreviewState, PreviewTheme } from './types';

export interface PreviewToolbarProps {
  state: PreviewState;
  onChange: (patch: Partial<PreviewState>) => void;
}

export function PreviewToolbar({ state, onChange }: PreviewToolbarProps) {
  return (
    <div className="flex shrink-0 flex-wrap items-center justify-between gap-2.5 border-b border-hairline bg-paper px-3.5 py-2 shadow-[var(--shadow-rim-top)]">
      {/* Left: Scene Switcher */}
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone="accent" size="sm">R4 预览</Badge>
        <SegmentedControl<PreviewScene>
          size="sm"
          ariaLabel="预览场景切换"
          value={state.scene}
          onChange={(scene) => onChange({ scene })}
          choices={[
            { value: 'workspace', label: '完整工作台' },
            { value: 'palette-compare', label: '浅色方案对比' },
            { value: 'material-compare', label: '材质层级对比' },
            { value: 'avatar-compare', label: 'Agent形象对比' },
            { value: 'dark-compare', label: '暗色基调对比' },
            { value: 'hero-controls', label: '首页与控件' },
          ]}
        />
      </div>

      {/* Right: 4 R4 Axis Switchers + Popover */}
      <div className="flex flex-wrap items-center gap-2">
        <SegmentedControl<PreviewTheme>
          size="sm"
          ariaLabel="明暗主题"
          value={state.theme}
          onChange={(theme) => onChange({ theme })}
          choices={[
            { value: 'light', label: '浅色' },
            { value: 'dark', label: '深色' },
          ]}
        />

        {state.theme === 'dark' && (
          <SegmentedControl<DarkTone>
            size="sm"
            ariaLabel="暗色基调"
            value={state.darkTone}
            onChange={(darkTone) => onChange({ darkTone })}
            choices={[
              { value: 'espresso', label: 'Espresso' },
              { value: 'obsidian', label: 'Obsidian' },
              { value: 'inkstone', label: 'Inkstone' },
            ]}
          />
        )}

        <SegmentedControl<PalettePreset>
          size="sm"
          ariaLabel="配色方案"
          value={state.palette}
          onChange={(palette) => onChange({ palette })}
          choices={[
            { value: 'porcelain', label: 'Porcelain' },
            { value: 'botanical', label: 'Botanical' },
            { value: 'jade', label: 'Jade' },
            { value: 'editorial', label: 'Editorial' },
          ]}
        />

        <SegmentedControl<MaterialPreset>
          size="sm"
          ariaLabel="材质层级"
          value={state.material}
          onChange={(material) => onChange({ material })}
          choices={[
            { value: 'frosted', label: 'Frosted' },
            { value: 'tactile', label: 'Tactile' },
            { value: 'hybrid', label: 'Hybrid' },
            { value: 'crisp', label: 'Crisp' },
          ]}
        />

        <SegmentedControl<AvatarStylePreset>
          size="sm"
          ariaLabel="Agent形象"
          value={state.avatar}
          onChange={(avatar) => onChange({ avatar })}
          choices={[
            { value: 'geometric', label: 'V1 几何' },
            { value: 'companion', label: 'V2 伙伴' },
            { value: 'seal', label: 'V3 印章' },
          ]}
        />

        {state.scene === 'workspace' && (
          <Switch
            size="sm"
            checked={state.popover}
            onCheckedChange={(popover) => onChange({ popover })}
            label="浮层示例"
          />
        )}
      </div>
    </div>
  );
}
