import type { ReadingPreferences } from '../../readingPreferences';
import { Button, ChevronRight, ICON_STROKE_WIDTH } from '../ui';

function weightLabel(v: number): string {
  if (v <= 370) return '纤细';
  if (v <= 420) return '标准';
  if (v <= 490) return '饱满';
  return '扎实';
}

function densityLabel(v: number): string {
  if (v <= 20) return '极紧凑';
  if (v <= 45) return '高容';
  if (v <= 70) return '均衡';
  return '舒朗';
}

function frameLabel(v: number): string {
  if (v <= 20) return '轻隐';
  if (v <= 65) return '微立体';
  return '厚实';
}

function gutterLabel(v: number): string {
  if (v <= 25) return '宽栏';
  if (v <= 65) return '均衡';
  return '书页';
}

export interface DensityControlsProps {
  prefs: ReadingPreferences;
  onUpdate: (patch: Partial<ReadingPreferences>) => void;
  onDensityChange: (density: number) => void;
  onReset: () => void;
  compact?: boolean;
}

export function DensityControls({
  prefs,
  onUpdate,
  onDensityChange,
  onReset,
  compact = false,
}: DensityControlsProps) {
  const sliders = [
    {
      id: 'fontSize',
      label: '正文字号',
      valueText: `${prefs.fontSize} px`,
      min: 11.5,
      max: 18,
      step: 0.25,
      value: prefs.fontSize,
      onChange: (v: number) => onUpdate({ fontSize: v }),
    },
    {
      id: 'fontWeight',
      label: '字体粗细',
      valueText: `${prefs.fontWeight} · ${weightLabel(prefs.fontWeight)}`,
      min: 340,
      max: 560,
      step: 10,
      value: prefs.fontWeight,
      onChange: (v: number) => onUpdate({ fontWeight: v }),
    },
    {
      id: 'density',
      label: '内容密度',
      valueText: `${prefs.density}% · ${densityLabel(prefs.density)}`,
      min: 0,
      max: 100,
      step: 1,
      value: prefs.density,
      onChange: (v: number) => onDensityChange(v),
    },
    {
      id: 'frameWeight',
      label: '边框质感',
      valueText: `${prefs.frameWeight}% · ${frameLabel(prefs.frameWeight)}`,
      min: 0,
      max: 100,
      step: 1,
      value: prefs.frameWeight,
      onChange: (v: number) => onUpdate({ frameWeight: v }),
    },
    {
      id: 'gutter',
      label: '页面留白',
      valueText: `${prefs.gutter}% · ${gutterLabel(prefs.gutter)}`,
      min: 0,
      max: 100,
      step: 1,
      value: prefs.gutter,
      onChange: (v: number) => onUpdate({ gutter: v }),
    },
  ] as const;

  const fineFields = [
    { key: 'message' as const, label: '消息间距', min: 0, max: 40, step: 1, unit: 'px' },
    { key: 'line' as const, label: '正文行距', min: 1.2, max: 2.2, step: 0.05, unit: '倍' },
    { key: 'paragraph' as const, label: '段落间距', min: 0, max: 24, step: 1, unit: 'px' },
  ];

  return (
    <div className={compact ? 'space-y-3 text-[12px] text-ink' : 'space-y-4 text-[12.5px] text-ink'}>
      <div className={compact ? 'space-y-3' : 'grid grid-cols-1 gap-x-6 gap-y-3.5 sm:grid-cols-2'}>
        {sliders.map((item) => (
          <label key={item.id} className="block">
            <span className="mb-1.5 flex items-center justify-between gap-2">
              <span className="font-medium text-ink">{item.label}</span>
              <output className="tabular-nums text-[11.5px] text-ink-soft">{item.valueText}</output>
            </span>
            <input
              aria-label={item.label}
              type="range"
              min={item.min}
              max={item.max}
              step={item.step}
              value={item.value}
              className="block h-1.5 w-full cursor-pointer rounded-full bg-well accent-selected-ink shadow-[var(--shadow-well)]"
              onChange={(event) => item.onChange(Number(event.target.value))}
            />
          </label>
        ))}
      </div>

      <details className="group rounded-[8px] border border-hairline/80 bg-well/60 px-3 py-2">
        <summary className="flex cursor-pointer list-none items-center gap-1.5 text-[11.5px] font-medium text-ink-soft select-none hover:text-ink">
          <ChevronRight
            size={12}
            strokeWidth={ICON_STROKE_WIDTH}
            className="shrink-0 transition-transform duration-[var(--kiki-motion-quick)] group-open:rotate-90"
          />
          <span>精细间距（消息 / 行距 / 段落）</span>
        </summary>
        <div className={compact ? 'mt-2.5 space-y-2.5 border-t border-hairline/70 pt-2.5' : 'mt-3 grid grid-cols-1 gap-3 border-t border-hairline/70 pt-3 sm:grid-cols-3'}>
          {fineFields.map((field) => (
            <label key={field.key} className="block">
              <span className="mb-1 flex justify-between gap-2 text-[11.5px]">
                <span className="text-ink-soft">{field.label}</span>
                <output className="tabular-nums text-ink-faint">
                  {prefs[field.key]} {field.unit}
                </output>
              </span>
              <input
                aria-label={field.label}
                type="range"
                min={field.min}
                max={field.max}
                step={field.step}
                value={prefs[field.key]}
                className="block h-1.5 w-full cursor-pointer rounded-full bg-well accent-selected-ink shadow-[var(--shadow-well)]"
                onChange={(event) =>
                  onUpdate({ [field.key]: Number(event.target.value) })
                }
              />
            </label>
          ))}
        </div>
      </details>

      <div className="flex items-center justify-between pt-0.5">
        <span className="text-[11px] text-ink-faint">
          修改自动保存并生效
        </span>
        <Button type="button" size="xs" variant="ghost" onClick={onReset}>
          恢复默认
        </Button>
      </div>
    </div>
  );
}
