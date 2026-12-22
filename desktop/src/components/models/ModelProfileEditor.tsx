/** Inline model profile editor form (capacity presets, vision, reasoning efforts, timeouts & JSON params). */
import type { CatalogModelSummary } from '../../api';
import { Button } from '../ui';
import {
  CONTEXT_PRESETS,
  CONTEXT_TRIGGER_PRESETS,
  EFFORT_LEVELS,
  formatCapacity,
  OUTPUT_PRESETS,
  PROTOCOL_OPTIONS,
} from './modelManagerLogic';
import type { ModelDraftState } from './types';

export interface ModelProfileEditorProps {
  readonly draft: ModelDraftState;
  readonly selectedChannel: string;
  readonly channelIds: string[];
  readonly liveModels: CatalogModelSummary[];
  readonly defaults?: Record<string, any>;
  readonly busy: boolean;
  readonly onChange: (updater: (old: ModelDraftState | null) => ModelDraftState | null) => void;
  readonly onSubmit: () => void;
  readonly onCancel: () => void;
}

export function ModelProfileEditor({
  draft,
  selectedChannel,
  channelIds,
  liveModels,
  defaults,
  busy,
  onChange,
  onSubmit,
  onCancel,
}: ModelProfileEditorProps) {
  return (
    <form
      className="mm-model-editor"
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit();
      }}
    >
      <fieldset className="mm-fieldset" disabled={busy}>
      <div className="mm-form-grid">
        <label className="model-field">
          <span>配置标识（修改时自动同步所有引用）</span>
          <input
            className="tool-field font-mono"
            aria-label="配置标识"
            required
            value={draft.profileId}
            onChange={(e) => onChange((old) => (old ? { ...old, profileId: e.target.value } : old))}
          />
        </label>
        <label className="model-field">
          <span>上游模型 ID</span>
          <input
            className="tool-field font-mono"
            aria-label="上游模型 ID"
            list={`mm-live-ids-${selectedChannel}`}
            required
            value={draft.model_id}
            onChange={(e) => onChange((old) => (old ? { ...old, model_id: e.target.value } : old))}
          />
          {liveModels.length > 0 && (
            <datalist id={`mm-live-ids-${selectedChannel}`}>
              {liveModels.map((item) => (
                <option key={item.model_id} value={item.model_id} />
              ))}
            </datalist>
          )}
        </label>
        <label className="model-field">
          <span>所属渠道</span>
          <select
            className="tool-field"
            aria-label="所属渠道"
            value={draft.channel}
            onChange={(e) => onChange((old) => (old ? { ...old, channel: e.target.value } : old))}
          >
            {channelIds.map((cid) => (
              <option key={cid} value={cid}>
                {cid}
              </option>
            ))}
          </select>
        </label>
        <label className="model-field">
          <span>传输协议</span>
          <select
            className="tool-field"
            aria-label="协议"
            value={draft.protocol}
            onChange={(e) => onChange((old) => (old ? { ...old, protocol: e.target.value } : old))}
          >
            {PROTOCOL_OPTIONS.map((p) => (
              <option key={p.id} value={p.id}>
                {p.label} ({p.id})
              </option>
            ))}
          </select>
        </label>
      </div>

      {/* Capacity presets (leave blank = inherit defaults) */}
      <div className="mm-form-grid">
        <div className="model-field">
          <span>上下文窗口（留空继承默认 {formatCapacity(defaults?.context_window) || '128K'}）</span>
          <input
            className="tool-field font-mono"
            aria-label="上下文窗口"
            placeholder={`默认 ${formatCapacity(defaults?.context_window) || '128K'}`}
            value={draft.contextText}
            onChange={(e) => onChange((old) => (old ? { ...old, contextText: e.target.value } : old))}
          />
          <div className="mm-preset-row">
            <button
              type="button"
              className={`mm-preset-chip${draft.contextText === '' ? ' is-on' : ''}`}
              onClick={() => onChange((old) => (old ? { ...old, contextText: '' } : old))}
            >
              默认
            </button>
            {CONTEXT_PRESETS.map((n) => {
              const text = formatCapacity(n);
              return (
                <button
                  key={n}
                  type="button"
                  className={`mm-preset-chip${draft.contextText === text ? ' is-on' : ''}`}
                  onClick={() => onChange((old) => (old ? { ...old, contextText: text } : old))}
                >
                  {text}
                </button>
              );
            })}
          </div>
        </div>
        <div className="model-field">
          <span>最大输出 Token（留空继承默认 {formatCapacity(defaults?.max_tokens) || '32K'}）</span>
          <input
            className="tool-field font-mono"
            aria-label="最大输出 Token"
            placeholder={`默认 ${formatCapacity(defaults?.max_tokens) || '32K'}`}
            value={draft.maxTokensText}
            onChange={(e) => onChange((old) => (old ? { ...old, maxTokensText: e.target.value } : old))}
          />
          <div className="mm-preset-row">
            <button
              type="button"
              className={`mm-preset-chip${draft.maxTokensText === '' ? ' is-on' : ''}`}
              onClick={() => onChange((old) => (old ? { ...old, maxTokensText: '' } : old))}
            >
              默认
            </button>
            {OUTPUT_PRESETS.map((n) => {
              const text = formatCapacity(n);
              return (
                <button
                  key={n}
                  type="button"
                  className={`mm-preset-chip${draft.maxTokensText === text ? ' is-on' : ''}`}
                  onClick={() => onChange((old) => (old ? { ...old, maxTokensText: text } : old))}
                >
                  {text}
                </button>
              );
            })}
          </div>
        </div>
      </div>

      {/* Opt-in per-model context compaction trigger */}
      <div className="mm-form-grid">
        <div className="model-field">
          <span>专属上下文触发水位（留空跟随全局基准 80K，低价/免费模型可按需扩大）</span>
          <input
            className="tool-field font-mono"
            aria-label="专属上下文触发水位"
            placeholder="跟随全局默认（80K）"
            value={draft.contextTriggerText}
            onChange={(e) => onChange((old) => (old ? { ...old, contextTriggerText: e.target.value } : old))}
          />
          <div className="mm-preset-row">
            <button
              type="button"
              className={`mm-preset-chip${draft.contextTriggerText === '' ? ' is-on' : ''}`}
              onClick={() => onChange((old) => (old ? { ...old, contextTriggerText: '' } : old))}
            >
              跟随全局
            </button>
            {CONTEXT_TRIGGER_PRESETS.map((n) => {
              const text = formatCapacity(n);
              return (
                <button
                  key={n}
                  type="button"
                  className={`mm-preset-chip${draft.contextTriggerText === text ? ' is-on' : ''}`}
                  onClick={() => onChange((old) => (old ? { ...old, contextTriggerText: text } : old))}
                >
                  {text}
                </button>
              );
            })}
          </div>
        </div>
      </div>

      {/* Direct image input checkbox */}
      <label className="mb-3 flex cursor-pointer items-center gap-2.5 text-[13px] text-ink">
        <input
          aria-label="直接图片输入"
          type="checkbox"
          className="tool-checkbox"
          checked={draft.vision}
          onChange={(e) => onChange((old) => (old ? { ...old, vision: e.target.checked } : old))}
        />
        <span>直接图片输入（多模态视觉）</span>
      </label>

      {/* Visual reasoning efforts */}
      <div className="mm-reasoning-box">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label className="flex cursor-pointer items-center gap-2 text-[13px] font-medium text-ink">
            <input
              type="checkbox"
              className="tool-checkbox"
              checked={draft.reasoningEnabled}
              onChange={(e) => onChange((old) => (old ? { ...old, reasoningEnabled: e.target.checked } : old))}
            />
            <span>声明思考档位（Reasoning）</span>
          </label>
          {draft.reasoningEnabled && (
            <label className="flex items-center gap-2 text-xs text-ink-soft">
              <span>默认档位</span>
              <select
                className="mm-compact-select"
                aria-label="默认思考档位"
                value={draft.reasoningDefault}
                onChange={(e) => onChange((old) => (old ? { ...old, reasoningDefault: e.target.value } : old))}
              >
                {draft.reasoningOptions.map((lvl) => (
                  <option key={lvl} value={lvl}>
                    {lvl}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
        {draft.reasoningEnabled && (
          <div className="mm-effort-chips">
            {EFFORT_LEVELS.map((lvl) => {
              const active = draft.reasoningOptions.includes(lvl);
              return (
                <button
                  key={lvl}
                  type="button"
                  aria-pressed={active}
                  className={`mm-preset-chip${active ? ' is-on' : ''}`}
                  onClick={() => {
                    onChange((old) => {
                      if (!old) return old;
                      const has = old.reasoningOptions.includes(lvl);
                      if (has && old.reasoningOptions.length <= 1) return old;
                      const nextOpts = has
                        ? old.reasoningOptions.filter((v) => v !== lvl)
                        : EFFORT_LEVELS.filter((k) => k === lvl || old.reasoningOptions.includes(k));
                      const nextDef = nextOpts.includes(old.reasoningDefault) ? old.reasoningDefault : nextOpts[0];
                      return {
                        ...old,
                        reasoningOptions: nextOpts,
                        reasoningDefault: nextDef,
                      };
                    });
                  }}
                >
                  {lvl}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* Advanced timeouts & parameters JSON */}
      <details className="mm-disclosure">
        <summary>高级请求参数（超时与 parameters JSON）</summary>
        <div className="mm-form-grid mt-3">
          <label className="model-field">
            <span>连接超时（秒）</span>
            <input
              className="tool-field"
              type="number"
              placeholder={String(defaults?.timeout ?? 5)}
              value={draft.timeoutText}
              onChange={(e) => onChange((old) => (old ? { ...old, timeoutText: e.target.value } : old))}
            />
          </label>
          <label className="model-field">
            <span>读取超时（秒）</span>
            <input
              className="tool-field"
              type="number"
              placeholder={String(defaults?.read_timeout ?? 120)}
              value={draft.readTimeoutText}
              onChange={(e) => onChange((old) => (old ? { ...old, readTimeoutText: e.target.value } : old))}
            />
          </label>
        </div>
        <label className="model-field">
          <span>parameters（JSON 对象，留空则不写入）</span>
          <textarea
            className="tool-field font-mono"
            rows={4}
            spellCheck={false}
            placeholder='{"thinking_format": "openai"}'
            value={draft.parametersJson}
            onChange={(e) => onChange((old) => (old ? { ...old, parametersJson: e.target.value } : old))}
          />
        </label>
      </details>

      <div className="mm-card-actions">
        <Button type="submit" variant="primary" size="sm" disabled={busy}>
          保存修改
        </Button>
        <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={onCancel}>
          取消
        </Button>
      </div>
      </fieldset>
    </form>
  );
}
