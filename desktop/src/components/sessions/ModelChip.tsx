import { useState } from 'react';
/** ModelChip/EffortGauge from Kiki Composer.tsx; presentation retained, NOVA data adapted. */
import { SearchableSelect } from '../layout/SearchableSelect';
import { STATUS_SEGMENT_CLASS, STATUS_SEGMENT_ICON_CLASS, STATUS_SEGMENT_SET } from './ComposerControls';
import type { ModelSettings } from '../../api';

export function ModelChip({ catalog, model, effort, disabled, onChangeModel, onChangeEffort }: {
 catalog: ModelSettings | null; model: string; effort: string; disabled: boolean;
 onChangeModel: (model: string) => void; onChangeEffort: (effort: string) => void;
}) {
 const [showAll, setShowAll] = useState(false);
 const pool = catalog?.session_models;
 const option = catalog?.models.find(item => item.id === model);
 const modelOptions = (catalog?.models ?? []).filter(item => showAll || !pool || pool.includes(item.id) || item.id === model).map(item => ({ value: item.id, label: item.model, group: item.channel, keywords: item.id }));
 const hasCatalog = !!catalog?.models.length;
 const resolvedModelKey = model;
 const effectiveModel = model;
 const shortLabel = option?.model;
 const displayEfforts = option?.efforts ?? [];
 const showEffort = displayEfforts.length > 0;
 const modelSource = model === catalog?.default_profile ? 'default' : 'override';
 const title = model;
  return (
    <div className="flex min-w-0 [&>div]:min-w-0">
    <SearchableSelect
      id="composer-model-select"
      options={hasCatalog ? modelOptions : []}
      // With no catalog the raw value renders verbatim — the read-only label.
      value={hasCatalog ? (resolvedModelKey ?? model ?? '') : (effectiveModel ?? '')}
      onChange={onChangeModel}
      disabled={disabled}
      title={title}
      ariaLabel={'选择模型'}
      emptyText={'选择模型'}
      density="compact"
      placement="above"
      hideChevron
      panelMinWidth={384}
      buttonClassName={`${STATUS_SEGMENT_CLASS} max-w-full ${
        modelSource === 'override' ? STATUS_SEGMENT_SET : ''
      } disabled:cursor-not-allowed disabled:opacity-60`}
      triggerIcon={<EffortGauge efforts={displayEfforts} effort={showEffort ? effort : undefined} />}
      triggerLabel={shortLabel}
      triggerSuffix={
        showEffort ? (
          // Same segment, same quiet gap: the gauge already draws the depth,
          // the word names it. Narrow composers drop the word first.
          <span data-effort-label className="shrink-0 text-ink-faint capitalize @max-[24rem]/toolbar:hidden">
            {effort || '默认'}
          </span>
        ) : null
      }
      panelFooter={
        <>
        {pool && pool.length < (catalog?.models.length ?? 0) && <button type="button" disabled={disabled} className="w-full border-t border-hairline px-4 py-2 text-left text-xs text-ink-soft transition-colors hover:bg-hover hover:text-ink disabled:opacity-45" onClick={() => setShowAll(value => !value)}>{showAll ? '仅显示常用模型' : '临时显示全部模型'}</button>}
        {showEffort ? (
          <div className="flex items-center gap-2 border-t border-hairline py-2 pl-[18px] pr-3">
            <span className="shrink-0 text-[12px] font-medium text-ink-faint">
              {'思考'}
            </span>
            <div
              role="radiogroup"
              aria-label={'思考档位'}
              className="ml-auto flex items-center gap-0.5 rounded-[8px] border border-hairline/80 bg-well p-0.5 shadow-[var(--shadow-well)]"
            >
              {displayEfforts.map((level) => (
                <button
                  key={level}
                  type="button"
                  role="radio"
                  aria-checked={level === effort}
                  data-effort={level}
                  disabled={disabled}
                  onClick={() => { onChangeEffort(level); }}
                  className={`rounded-[6px] px-2 py-0.5 text-[12px] transition-colors focus-visible:ring-2 focus-visible:ring-selected-ink/40 focus-visible:outline-none ${
                    level === effort
                      ? 'bg-panel font-medium text-ink shadow-[var(--shadow-rim-top),var(--shadow-card)]'
                      : 'text-ink-soft hover:text-ink'
                  }`}
                >
                  <span className="capitalize">{level}</span>
                </button>
              ))}
            </div>
          </div>
        ) : null}

        </>
      }
    />
    </div>
  );
}

/**
 * The model segment's lead mark: three rising bars, filled up to the current
 * thinking depth. It says "this is the model and how hard it thinks" before a
 * word is read, and moving the effort visibly moves the mark. Without an
 * effort (no levels offered) every bar rests faint.
 */
function EffortGauge({
  efforts,
  effort,
}: {
  readonly efforts: readonly string[] | undefined;
  readonly effort: string | undefined;
}) {
  const index = effort === undefined || efforts === undefined ? -1 : efforts.indexOf(effort);
  const lit = index < 0 || efforts === undefined ? 0 : Math.max(1, Math.round(((index + 1) / efforts.length) * 3));
  return (
    <svg
      aria-hidden
      data-effort-gauge={lit}
      viewBox="0 0 16 16"
      className={`h-3.5 w-3.5 shrink-0 ${STATUS_SEGMENT_ICON_CLASS}`}
    >
      {[5, 8, 11].map((height, bar) => (
        <rect
          key={height}
          x={2.6 + bar * 4}
          y={13.2 - height}
          width={2.6}
          height={height}
          rx={1.1}
          fill="currentColor"
          opacity={bar < lit ? 1 : 0.28}
        />
      ))}
    </svg>
  );
}
