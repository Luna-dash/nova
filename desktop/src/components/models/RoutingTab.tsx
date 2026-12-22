/** Purpose routing, fallback chains, context budget, and session model pool tab. */
import { Button, ChevronDown, ChevronUp, X } from '../ui';
import { PURPOSE_META } from './modelManagerLogic';
import type { RoutingDraftState } from './types';

export interface RoutingTabProps {
  readonly draft: RoutingDraftState;
  readonly dirty: boolean;
  readonly busy: boolean;
  readonly channelIds: string[];
  readonly profileIds: string[];
  readonly profiles: Record<string, Record<string, any>>;
  readonly onChange: (next: RoutingDraftState) => void;
  readonly onSave: () => void;
}

export function RoutingTab({
  draft,
  dirty,
  busy,
  channelIds,
  profileIds,
  profiles,
  onChange,
  onSave,
}: RoutingTabProps) {
  return (
    <form
      className="mm-card mm-routing-form"
      onSubmit={(e) => {
        e.preventDefault();
        onSave();
      }}
    >
      <h2>用途路由与备用链</h2>
      <fieldset className="mm-fieldset" disabled={busy}>
      <div className="mm-form-grid">
        {PURPOSE_META.map((item) => (
          <label className="model-field" key={item.key}>
            <span>{item.label}</span>
            <select
              className="tool-field"
              aria-label={item.label}
              value={draft.selection[item.key] ?? ''}
              onChange={(e) => {
                const nextSel = { ...draft.selection };
                if (e.target.value) nextSel[item.key] = e.target.value;
                else delete nextSel[item.key];
                onChange({ ...draft, selection: nextSel });
              }}
            >
              <option value="">{item.emptyLabel}</option>
              {profileIds.map((id) => (
                <option key={id} value={id}>
                  {id} · {profiles[id]?.channel}
                </option>
              ))}
            </select>
          </label>
        ))}
      </div>

      <h3>故障备用链（按顺序依次回退）</h3>
      <div className="mm-fallback-grid">
        {(
          [
            ['fallbackMain', '主模型备用链 (fallback.main)'] as const,
            ['fallbackCompaction', '整理模型备用链 (fallback.compaction)'] as const,
          ]
        ).map(([fieldKey, title]) => {
          const chain = draft[fieldKey];
          const available = profileIds.filter((id) => !chain.includes(id));
          return (
            <div key={fieldKey} className="mm-fallback-box">
              <div className="mm-fallback-head">{title}</div>
              {chain.length === 0 ? (
                <p className="text-xs text-ink-faint">未配置备用模型</p>
              ) : (
                <ul className="mm-fallback-list">
                  {chain.map((id, idx) => (
                    <li key={id} className="mm-fallback-item">
                      <span className="mm-fallback-order tabular-nums">{idx + 1}</span>
                      <span className="min-w-0 flex-1 truncate font-mono text-xs text-ink">{id}</span>
                      <button
                        type="button"
                        className="mm-icon-act"
                        disabled={idx === 0}
                        aria-label={`上移 ${id}`}
                        onClick={() => {
                          const next = [...chain];
                          [next[idx - 1], next[idx]] = [next[idx], next[idx - 1]];
                          onChange({ ...draft, [fieldKey]: next });
                        }}
                      >
                        <ChevronUp size={13} />
                      </button>
                      <button
                        type="button"
                        className="mm-icon-act"
                        disabled={idx === chain.length - 1}
                        aria-label={`下移 ${id}`}
                        onClick={() => {
                          const next = [...chain];
                          [next[idx], next[idx + 1]] = [next[idx + 1], next[idx]];
                          onChange({ ...draft, [fieldKey]: next });
                        }}
                      >
                        <ChevronDown size={13} />
                      </button>
                      <button
                        type="button"
                        className="mm-icon-act mm-icon-danger"
                        aria-label={`移除备用模型 ${id}`}
                        onClick={() => onChange({ ...draft, [fieldKey]: chain.filter((v) => v !== id) })}
                      >
                        <X size={13} />
                      </button>
                    </li>
                  ))}
                </ul>
              )}
              {available.length > 0 && (
                <select
                  className="tool-field mt-2"
                  aria-label={`向${title}添加模型`}
                  value=""
                  onChange={(e) => {
                    if (!e.target.value) return;
                    onChange({ ...draft, [fieldKey]: [...chain, e.target.value] });
                  }}
                >
                  <option value="">+ 添加备用模型…</option>
                  {available.map((id) => (
                    <option key={id} value={id}>
                      {id} · {profiles[id]?.channel}
                    </option>
                  ))}
                </select>
              )}
            </div>
          );
        })}
      </div>

      <div className="mm-form-grid mt-4">
        <label className="model-field">
          <span>故障冷却时间（秒）</span>
          <input
            className="tool-field"
            type="number"
            value={draft.fallbackCooldown}
            onChange={(e) => onChange({ ...draft, fallbackCooldown: e.target.value })}
          />
        </label>
        <label className="model-field">
          <span>全局上下文触发水位（留空默认 80K）</span>
          <input
            className="tool-field font-mono"
            aria-label="全局上下文触发水位"
            placeholder="默认 80K（如 64K / 80K / 120K）"
            value={draft.context_trigger}
            onChange={(e) => onChange({ ...draft, context_trigger: e.target.value })}
          />
        </label>
        <label className="model-field">
          <span>整理请求最大输出（compaction.max_tokens）</span>
          <input
            className="tool-field"
            type="number"
            placeholder="例如 4096"
            value={draft.compactionMaxTokens}
            onChange={(e) => onChange({ ...draft, compactionMaxTokens: e.target.value })}
          />
        </label>
      </div>

      <h3>
        会话常用池{' '}
        <small className="font-normal text-ink-faint">
          {draft.session_models.length} / {profileIds.length}
        </small>
      </h3>
      <p className="model-muted">也可在「渠道与模型」页直接用每行右侧开关即时切换。</p>
      <div className="model-inline-actions mb-2">
        <Button type="button" variant="secondary" size="sm" onClick={() => onChange({ ...draft, session_models: [...profileIds] })}>
          全选
        </Button>
        <Button type="button" variant="secondary" size="sm" onClick={() => onChange({ ...draft, session_models: [] })}>
          清空
        </Button>
      </div>
      <div className="model-pool">
        {channelIds.map((cid) => {
          const cids = profileIds.filter((id) => profiles[id]?.channel === cid);
          if (!cids.length) return null;
          const selected = draft.session_models;
          const allOn = cids.every((id) => selected.includes(id));
          return (
            <details key={cid} open>
              <summary>
                <span>{cid}</span>
                <small>
                  {cids.filter((id) => selected.includes(id)).length} / {cids.length}
                </small>
              </summary>
              <label>
                <input
                  type="checkbox"
                  className="tool-checkbox"
                  checked={allOn}
                  onChange={(e) => {
                    const next = e.target.checked
                      ? [...new Set([...selected, ...cids])]
                      : selected.filter((id) => !cids.includes(id));
                    onChange({ ...draft, session_models: next });
                  }}
                />
                <span>{allOn ? '移出整个渠道' : '加入整个渠道'}</span>
              </label>
              {cids.map((id) => (
                <label key={id}>
                  <input
                    type="checkbox"
                    className="tool-checkbox"
                    checked={selected.includes(id)}
                    onChange={(e) => {
                      const next = e.target.checked ? [...selected, id] : selected.filter((v) => v !== id);
                      onChange({ ...draft, session_models: next });
                    }}
                  />
                  <span>{id}</span>
                </label>
              ))}
            </details>
          );
        })}
      </div>

      <div className="mm-card-actions">
        <Button type="submit" variant="primary" size="md" disabled={busy || !dirty}>
          {busy ? '处理中…' : '保存用途与策略'}
        </Button>
        {dirty && <span className="text-xs text-ink-faint">有未保存修改</span>}
      </div>
      </fieldset>
    </form>
  );
}
