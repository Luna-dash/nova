/** Channel creation form & existing channel connection card with vault migration. */
import { useState } from 'react';
import type { ModelConfiguration } from '../../api';
import { Badge, Button, Eye, EyeOff, Pencil, RefreshCw, ShieldCheck, Trash2, X } from '../ui';
import type { ChannelDraftState, FetchProbeState, VaultRefOption } from './types';

export interface ChannelConnectionCardProps {
  readonly mode: 'create' | 'edit';
  readonly selectedChannel: string;
  readonly channelIds: string[];
  readonly channelMeta?: ModelConfiguration['channels'][string];
  readonly channelFormOpen: boolean;
  readonly channelDraft: ChannelDraftState;
  readonly channelDirty: boolean;
  readonly vaultRefs: VaultRefOption[];
  readonly fetchState: FetchProbeState;
  readonly busy: boolean;
  readonly onToggleFormOpen: () => void;
  readonly onDraftChange: (updater: (prev: ChannelDraftState) => ChannelDraftState) => void;
  readonly onSave: () => void;
  readonly onCancelCreate: () => void;
  readonly onMigrateToVault: (cid: string) => void;
  readonly onDeleteChannel: (cid: string) => void;
  readonly onProbeDraft: () => void;
  readonly onCancelProbe: () => void;
}

export function ChannelConnectionCard({
  mode,
  selectedChannel,
  channelIds,
  channelMeta,
  channelFormOpen,
  channelDraft,
  channelDirty,
  vaultRefs,
  fetchState,
  busy,
  onToggleFormOpen,
  onDraftChange,
  onSave,
  onCancelCreate,
  onMigrateToVault,
  onDeleteChannel,
  onProbeDraft,
  onCancelProbe,
}: ChannelConnectionCardProps) {
  const [showApiKey, setShowApiKey] = useState(false);

  const apiKeyInputType =
    showApiKey || String(channelDraft.api_key ?? '').trim().startsWith('credential://') ? 'text' : 'password';

  if (mode === 'create' || !channelMeta) {
    return (
      <form
        className="mm-card"
        onSubmit={(e) => {
          e.preventDefault();
          onSave();
        }}
      >
        <div className="mm-card-head">
          <h2>新增渠道</h2>
          {channelIds.length > 0 && (
            <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={onCancelCreate}>
              取消
            </Button>
          )}
        </div>
        <fieldset className="mm-fieldset" disabled={busy}>
        <div className="mm-form-grid">
          <label className="model-field">
            <span>渠道标识</span>
            <input
              className="tool-field font-mono"
              aria-label="配置标识"
              placeholder="例如 axonhub / openai"
              required
              value={channelDraft.name ?? ''}
              onChange={(e) => onDraftChange((old) => ({ ...old, name: e.target.value }))}
            />
          </label>
          <label className="model-field">
            <span>接口地址（Base URL）</span>
            <input
              className="tool-field font-mono"
              aria-label="接口地址"
              placeholder="https://api.example.com/v1"
              required
              value={channelDraft.base_url ?? ''}
              onChange={(e) => onDraftChange((old) => ({ ...old, base_url: e.target.value }))}
            />
          </label>
        </div>
        <label className="model-field">
          <span>API Key 或保险库引用（credential://...）</span>
          <div className="mm-input-affix">
            <input
              className="tool-field font-mono"
              aria-label="API Key 或保险库引用"
              type={apiKeyInputType}
              autoComplete="off"
              required
              value={channelDraft.api_key ?? ''}
              onChange={(e) => onDraftChange((old) => ({ ...old, api_key: e.target.value }))}
            />
            <button
              type="button"
              className="mm-affix-btn"
              aria-label={showApiKey ? '隐藏密钥' : '显示密钥'}
              onClick={() => setShowApiKey((v) => !v)}
            >
              {showApiKey ? <EyeOff size={14} /> : <Eye size={14} />}
            </button>
          </div>
        </label>
        {vaultRefs.length > 0 && (
          <label className="model-field">
            <span>从本地保险库选择引用</span>
            <select
              className="tool-field"
              value={
                vaultRefs.some((item) => item.ref === String(channelDraft.api_key ?? '').trim())
                  ? String(channelDraft.api_key ?? '').trim()
                  : ''
              }
              onChange={(e) => {
                if (e.target.value) {
                  onDraftChange((old) => ({ ...old, api_key: e.target.value }));
                }
              }}
            >
              <option value="">不更改 / 手动输入</option>
              {vaultRefs.map((item) => (
                <option key={item.ref} value={item.ref}>
                  {item.label}
                </option>
              ))}
            </select>
          </label>
        )}
        <details className="mm-disclosure">
          <summary>高级连接项（驱动与超时）</summary>
          <div className="mm-form-grid mt-3">
            <label className="model-field">
              <span>驱动（留空默认 oai_models）</span>
              <input
                className="tool-field font-mono"
                placeholder="oai_models"
                value={channelDraft.driver ?? ''}
                onChange={(e) => onDraftChange((old) => ({ ...old, driver: e.target.value }))}
              />
            </label>
            <label className="model-field">
              <span>连接超时（秒）</span>
              <input
                className="tool-field"
                type="number"
                placeholder="15"
                value={channelDraft.connect_timeout ?? ''}
                onChange={(e) => onDraftChange((old) => ({ ...old, connect_timeout: e.target.value }))}
              />
            </label>
          </div>
        </details>
        <div className="mm-card-actions">
          <Button type="submit" variant="primary" size="sm" disabled={busy}>
            保存渠道
          </Button>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            disabled={busy || !String(channelDraft.base_url ?? '').trim() || fetchState.status === 'loading'}
            onClick={onProbeDraft}
          >
            <RefreshCw size={13} className={fetchState.status === 'loading' ? 'animate-spin' : ''} />
            <span>测试连接并探测模型</span>
          </Button>
          {fetchState.status === 'loading' && (
            <Button type="button" variant="ghost" size="sm" onClick={onCancelProbe}>
              <X size={13} />
              <span>取消探测</span>
            </Button>
          )}
        </div>
        {fetchState.status !== 'idle' && (
          <p className={fetchState.status === 'error' ? 'mm-inline-err mt-2' : 'mm-inline-ok mt-2'}>
            {fetchState.message || '正在探测端点…'}
          </p>
        )}
        </fieldset>
      </form>
    );
  }

  return (
    <div className="mm-card mm-channel-card">
      <div className="mm-channel-summary">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="mm-channel-title">{selectedChannel}</h2>
            {channelMeta.credential_source === 'vault' ? (
              <Badge tone="success">
                <ShieldCheck size={11} aria-hidden="true" />
                <span>保险库凭证</span>
              </Badge>
            ) : channelMeta.credential_configured ? (
              <Badge tone="neutral">明文密钥</Badge>
            ) : (
              <Badge tone="warning">未配置密钥</Badge>
            )}
          </div>
          <p className="mm-channel-url font-mono" title={channelMeta.base_url}>
            {channelMeta.base_url}
          </p>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          {channelMeta.credential_source === 'plaintext' && (
            <Button
              variant="secondary"
              size="sm"
              disabled={busy || channelDirty}
              onClick={() => onMigrateToVault(selectedChannel)}
            >
              <ShieldCheck size={13} aria-hidden="true" />
              <span>迁移至保险库</span>
            </Button>
          )}
          <Button variant="secondary" size="sm" onClick={onToggleFormOpen}>
            <Pencil size={13} aria-hidden="true" />
            <span>{channelFormOpen ? '收起连接设置' : '连接设置'}</span>
          </Button>
        </div>
      </div>

      {channelFormOpen && (
        <form
          className="mm-channel-form"
          onSubmit={(e) => {
            e.preventDefault();
            onSave();
          }}
        >
          <fieldset className="mm-fieldset" disabled={busy}>
          <div className="mm-form-grid">
            <label className="model-field">
              <span>接口地址（Base URL）</span>
              <input
                className="tool-field font-mono"
                aria-label="接口地址"
                required
                value={channelDraft.base_url ?? ''}
                onChange={(e) => onDraftChange((old) => ({ ...old, base_url: e.target.value }))}
              />
            </label>
            <label className="model-field">
              <span>API Key 或保险库引用（留空保留现有密钥）</span>
              <div className="mm-input-affix">
                <input
                  className="tool-field font-mono"
                  aria-label="API Key 或保险库引用（留空保留）"
                  type={apiKeyInputType}
                  autoComplete="off"
                  placeholder="留空则保持当前密钥不变"
                  value={channelDraft.api_key ?? ''}
                  onChange={(e) => onDraftChange((old) => ({ ...old, api_key: e.target.value }))}
                />
                <button
                  type="button"
                  className="mm-affix-btn"
                  aria-label={showApiKey ? '隐藏密钥' : '显示密钥'}
                  onClick={() => setShowApiKey((v) => !v)}
                >
                  {showApiKey ? <EyeOff size={14} /> : <Eye size={14} />}
                </button>
              </div>
            </label>
          </div>
          {vaultRefs.length > 0 && (
            <label className="model-field">
              <span>从本地保险库选择引用</span>
              <select
                className="tool-field"
                value={
                  vaultRefs.some((item) => item.ref === String(channelDraft.api_key ?? '').trim())
                    ? String(channelDraft.api_key ?? '').trim()
                    : ''
                }
                onChange={(e) => {
                  if (e.target.value) {
                    onDraftChange((old) => ({ ...old, api_key: e.target.value }));
                  }
                }}
              >
                <option value="">不更改 / 手动输入</option>
                {vaultRefs.map((item) => (
                  <option key={item.ref} value={item.ref}>
                    {item.label}
                  </option>
                ))}
              </select>
            </label>
          )}
          <div className="mm-form-grid">
            <label className="model-field">
              <span>驱动（留空默认 oai_models）</span>
              <input
                className="tool-field font-mono"
                aria-label="驱动"
                placeholder="oai_models"
                value={channelDraft.driver ?? ''}
                onChange={(e) => onDraftChange((old) => ({ ...old, driver: e.target.value }))}
              />
            </label>
            <label className="model-field">
              <span>连接超时（秒）</span>
              <input
                className="tool-field"
                aria-label="连接超时（秒）"
                type="number"
                placeholder="15"
                value={channelDraft.connect_timeout ?? ''}
                onChange={(e) => onDraftChange((old) => ({ ...old, connect_timeout: e.target.value }))}
              />
            </label>
          </div>
          <div className="mm-card-actions">
            <Button type="submit" variant="primary" size="sm" disabled={busy || !channelDirty}>
              保存连接设置
            </Button>
            <Button
              type="button"
              variant="danger"
              size="sm"
              disabled={busy}
              onClick={() => onDeleteChannel(selectedChannel)}
            >
              <Trash2 size={13} aria-hidden="true" />
              <span>删除渠道</span>
            </Button>
          </div>
          </fieldset>
        </form>
      )}
    </div>
  );
}
