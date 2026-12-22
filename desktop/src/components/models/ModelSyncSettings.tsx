/** NOVA Model Config Cloud Sync settings panel (NVMS1, GA-Hub sync UX parity). */
import { useEffect, useRef, useState } from 'react';
import { getBridgeClient, useDomainStore } from '../../bridge';
import { getModelSyncStore } from '../../bridge/stores';
import type { TestConnectionOutput } from '../../generated/bridgeContract';
import { formatSyncKeySourceLabel } from './modelSyncUi';
import {
  Badge,
  Button,
  Check,
  Cloud,
  Copy,
  ICON_STROKE_WIDTH,
  KeyRound,
  Notice,
  RefreshCw,
  SegmentedControl,
  Switch,
} from '../ui';

function formatIso(iso?: string | null): string {
  if (!iso) return '—';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString('zh-CN', { hour12: false });
}

export function ModelSyncSettings() {
  const client = getBridgeClient();
  const syncStore = getModelSyncStore();
  const syncSnap = useDomainStore(syncStore);
  const cfg = syncSnap.view;

  const [syncUrl, setSyncUrl] = useState('');
  const [readKeyInput, setReadKeyInput] = useState('');
  const [writeTokenInput, setWriteTokenInput] = useState('');
  const [importCodeInput, setImportCodeInput] = useState('');
  const [exportedCode, setExportedCode] = useState<string | null>(null);
  const [testResult, setTestResult] = useState<TestConnectionOutput | null>(null);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');

  const urlDirtyRef = useRef(false);
  const lastSyncedUrlRef = useRef<string | null>(null);

  useEffect(() => {
    if (!cfg) return;
    const nextUrl = cfg.sync_url || '';
    if (lastSyncedUrlRef.current === null || (!urlDirtyRef.current && lastSyncedUrlRef.current !== nextUrl)) {
      setSyncUrl(nextUrl);
    }
    lastSyncedUrlRef.current = nextUrl;
  }, [cfg]);

  useEffect(() => {
    if (syncSnap.error) setError(syncSnap.error.message);
  }, [syncSnap.error]);

  const runAction = async <T,>(
    tag: string,
    fn: () => Promise<T>,
    onSuccess?: (res: T) => string | void,
  ): Promise<T | null> => {
    setBusyAction(tag);
    setError('');
    setNotice('');
    try {
      const res = await fn();
      const msg = onSuccess?.(res);
      if (msg) setNotice(msg);
      return res;
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return null;
    } finally {
      setBusyAction(null);
    }
  };

  const handleSaveUrl = async (nextUrl: string) => {
    await runAction(
      'url',
      () => client.call('model_sync.save_config', { sync_url: nextUrl.trim() }),
      (saved) => {
        syncStore.acceptView(saved);
        urlDirtyRef.current = false;
        lastSyncedUrlRef.current = saved.sync_url;
        setSyncUrl(saved.sync_url);
        setTestResult(null);
        return saved.sync_url ? '同步服务域名已保存。' : '已清除同步服务域名配置。';
      },
    );
  };

  const handleTestConnection = async () => {
    await runAction(
      'test',
      () => client.call('model_sync.test_connection', {}),
      (res) => {
        setTestResult(res);
        void syncStore.refresh({ background: true });
        return res.ok ? '同步连接测试全部通过。' : '';
      },
    );
  };

  const handleSaveReadKey = async (clear = false) => {
    const val = readKeyInput.trim();
    if (!clear && !val) return;
    await runAction(
      'read_key',
      () => client.call('model_sync.save_key', clear ? { clear: true } : { sync_key: val }),
      (saved) => {
        syncStore.acceptView(saved);
        setReadKeyInput('');
        setExportedCode(null);
        setTestResult(null);
        return clear ? '已清除只读同步密钥。' : '只读同步密钥已安全存入 Windows 凭据管理器。';
      },
    );
  };

  const handleSaveWriteToken = async (clear = false) => {
    const val = writeTokenInput.trim();
    if (!clear && !val) return;
    await runAction(
      'write_token',
      () => client.call('model_sync.save_write_token', clear ? { clear: true } : { write_token: val }),
      (saved) => {
        syncStore.acceptView(saved);
        setWriteTokenInput('');
        setTestResult(null);
        return clear ? '已清除高级上传口令（已切回只读模式）。' : '高级上传口令已安全存入 Windows 凭据管理器。';
      },
    );
  };

  const handleExportOnboarding = async () => {
    await runAction(
      'export',
      () => client.call('model_sync.export_onboarding', {}),
      (res) => {
        setExportedCode(res.code);
        if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
          void navigator.clipboard.writeText(res.code).catch(() => {});
          return '已生成并复制只读设备接入码（不含高级上传口令）。';
        }
        return '已生成只读设备接入码，请从下方复制。';
      },
    );
  };

  const handleImportOnboarding = async () => {
    const code = importCodeInput.trim();
    if (!code) return;
    await runAction(
      'import',
      () => client.call('model_sync.import_onboarding', { code }),
      (saved) => {
        syncStore.acceptView(saved);
        urlDirtyRef.current = false;
        lastSyncedUrlRef.current = saved.sync_url;
        setSyncUrl(saved.sync_url);
        setImportCodeInput('');
        setExportedCode(null);
        setTestResult(null);
        return '已导入同步服务域名与只读同步密钥。';
      },
    );
  };

  const handleUpdateAutoSync = async (enabled: boolean, mode?: 'auto' | 'notify') => {
    await runAction(
      'auto',
      () => client.call('model_sync.configure_auto', mode ? { enabled, mode } : { enabled }),
      (saved) => {
        syncStore.acceptView(saved);
        return enabled ? '已更新每日自动同步策略。' : '已关闭每日自动同步。';
      },
    );
  };

  const configured = Boolean(cfg?.effective_url);
  const keyConfigured = Boolean(cfg?.key_configured);
  const writeConfigured = Boolean(cfg?.write_key_configured);
  const canUpload = Boolean(cfg?.can_upload);
  const auto = cfg?.auto_sync;

  return (
    <div className="space-y-4" data-model-sync-settings>
      {error && <Notice tone="danger">{error}</Notice>}
      {notice && <Notice tone="success">{notice}</Notice>}

      {/* Card 1: Sync Service URL + 4-step Connection Diagnostic */}
      <section className="rounded-[12px] border border-hairline bg-panel p-4 shadow-[var(--shadow-rim-top),var(--shadow-card)] space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Cloud size={16} strokeWidth={ICON_STROKE_WIDTH} className="text-ink-soft" aria-hidden="true" />
            <h3 className="text-[14px] font-semibold text-ink">同步服务域名</h3>
            {cfg && (
              <Badge tone={configured ? 'selected' : 'warning'} size="sm">
                {configured ? '已配置' : '未配置'}
              </Badge>
            )}
          </div>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            disabled={busyAction !== null || !configured}
            onClick={() => void handleTestConnection()}
          >
            <RefreshCw
              size={13}
              strokeWidth={ICON_STROKE_WIDTH}
              className={busyAction === 'test' ? 'animate-spin' : ''}
              aria-hidden="true"
            />
            <span>{busyAction === 'test' ? '测试中…' : '测试连接'}</span>
          </Button>
        </div>

        <p className="text-xs leading-relaxed text-ink-faint">
          兼容 GA-Hub 同款加密同步服务（直连 HTTPS，不走系统代理）。NOVA 使用独立派生槽位（NVMS1），与 GA-Hub 的 mykey 共享同一域名也不会互相覆盖。
        </p>

        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            void handleSaveUrl(syncUrl);
          }}
        >
          <input
            type="text"
            className="tool-field min-w-[16rem] flex-1 font-mono text-sm"
            aria-label="同步服务域名"
            placeholder="https://sync.example.com"
            value={syncUrl}
            disabled={busyAction === 'url'}
            onChange={(e) => {
              urlDirtyRef.current = true;
              setSyncUrl(e.target.value);
            }}
          />
          <Button type="submit" variant="primary" size="sm" disabled={busyAction !== null}>
            {busyAction === 'url' ? '保存中…' : '保存'}
          </Button>
          {syncUrl.trim() && (
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={busyAction !== null}
              onClick={() => {
                urlDirtyRef.current = true;
                setSyncUrl('');
                void handleSaveUrl('');
              }}
            >
              清空
            </Button>
          )}
        </form>

        {cfg?.env_url_override && (
          <p className="text-xs text-warning">
            检测到环境变量 <code className="font-mono">NOVA_MODEL_SYNC_URL</code> 覆盖（生效地址：<code className="font-mono">{cfg.effective_url}</code>）。
          </p>
        )}

        {testResult && (
          <div className="rounded-[9px] border border-hairline bg-well/65 p-3 space-y-1.5 text-xs" data-sync-test-result>
            {testResult.steps.map((step) => (
              <div key={step.id} className="flex items-start justify-between gap-3">
                <span className={step.ok ? 'font-medium text-ink' : 'font-medium text-danger'}>
                  {step.ok ? '✓' : '✗'} {step.label}
                </span>
                <span className="text-right text-ink-soft break-all">
                  {step.detail}
                  {step.request_id ? ` · ID ${step.request_id.slice(0, 8)}` : ''}
                </span>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Card 2: Read/Write Keys & Read-Only Onboarding Code */}
      <section className="rounded-[12px] border border-hairline bg-panel p-4 shadow-[var(--shadow-rim-top),var(--shadow-card)] space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <KeyRound size={16} strokeWidth={ICON_STROKE_WIDTH} className="text-ink-soft" aria-hidden="true" />
            <h3 className="text-[14px] font-semibold text-ink">同步权限与密钥（读写分离）</h3>
            {cfg && (
              <Badge tone={canUpload ? 'accent' : keyConfigured ? 'selected' : 'warning'} size="sm">
                {canUpload ? '读写权限（可上传）' : keyConfigured ? '只读权限（仅下载）' : '未配置'}
              </Badge>
            )}
          </div>
        </div>

        {/* Read-only key */}
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-medium text-ink">只读同步密钥（所有设备）</span>
            {cfg && (
              <Badge tone={keyConfigured ? 'neutral' : 'warning'} size="sm">
                {formatSyncKeySourceLabel(cfg.key_source)}
              </Badge>
            )}
            {cfg?.key_preview && <span className="font-mono text-[11px] text-ink-faint">{cfg.key_preview}</span>}
          </div>
          <p className="text-xs text-ink-faint">
            用于端到端加密/解密三份模型配置文件（channels / models / settings.toml），仅存入本机凭据管理器，不落明文配置。
          </p>
          <form
            className="flex flex-wrap items-center gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              void handleSaveReadKey(false);
            }}
          >
            <input
              type="password"
              autoComplete="off"
              className="tool-field min-w-[16rem] flex-1 font-mono text-sm"
              aria-label="只读同步密钥"
              placeholder={keyConfigured ? '输入新密钥以替换当前密钥' : '输入只读同步密钥'}
              value={readKeyInput}
              disabled={busyAction !== null}
              onChange={(e) => setReadKeyInput(e.target.value)}
            />
            <Button type="submit" variant="primary" size="sm" disabled={busyAction !== null || !readKeyInput.trim()}>
              保存密钥
            </Button>
            {keyConfigured && cfg?.key_source !== 'env' && (
              <Button type="button" variant="secondary" size="sm" disabled={busyAction !== null} onClick={() => void handleSaveReadKey(true)}>
                清除
              </Button>
            )}
          </form>
        </div>

        {/* Write token */}
        <div className="border-t border-hairline pt-3.5 space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-medium text-ink">高级上传口令（仅主设备）</span>
            {cfg && (
              <Badge tone={writeConfigured ? 'accent' : 'neutral'} size="sm">
                {formatSyncKeySourceLabel(cfg.write_key_source)}
              </Badge>
            )}
            {cfg?.write_key_preview && (
              <span className="font-mono text-[11px] text-ink-faint">{cfg.write_key_preview}</span>
            )}
          </div>
          <p className="text-xs text-ink-faint">
            与只读密钥完全独立；仅主设备填写后允许向云端写入，从设备留空即天然只读防误覆盖。
          </p>
          <form
            className="flex flex-wrap items-center gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              void handleSaveWriteToken(false);
            }}
          >
            <input
              type="password"
              autoComplete="off"
              className="tool-field min-w-[16rem] flex-1 font-mono text-sm"
              aria-label="高级上传口令"
              placeholder={writeConfigured ? '输入新口令以替换当前上传口令' : '留空则保持只读模式'}
              value={writeTokenInput}
              disabled={busyAction !== null}
              onChange={(e) => setWriteTokenInput(e.target.value)}
            />
            <Button type="submit" variant="primary" size="sm" disabled={busyAction !== null || !writeTokenInput.trim()}>
              保存口令
            </Button>
            {writeConfigured && cfg?.write_key_source !== 'env' && (
              <Button type="button" variant="secondary" size="sm" disabled={busyAction !== null} onClick={() => void handleSaveWriteToken(true)}>
                切回只读
              </Button>
            )}
          </form>
        </div>

        {/* Single read-only onboarding code */}
        <div className="border-t border-hairline pt-3.5 space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="text-xs font-medium text-ink">单码快速接入其他设备</div>
              <p className="text-xs text-ink-faint">
                接入码（<code className="font-mono">nvms1:...</code>）仅包含同步域名和只读密钥，绝不包含高级上传口令。
              </p>
            </div>
            <Button
              type="button"
              variant="secondary"
              size="sm"
              disabled={busyAction !== null || !configured || !keyConfigured}
              onClick={() => void handleExportOnboarding()}
            >
              <Copy size={13} strokeWidth={ICON_STROKE_WIDTH} aria-hidden="true" />
              <span>导出只读接入码</span>
            </Button>
          </div>

          {exportedCode && (
            <div className="rounded-[8px] border border-hairline bg-well p-2.5 space-y-1.5">
              <div className="flex items-center justify-between gap-2 text-[11px] text-ink-faint">
                <span className="inline-flex items-center gap-1 text-ink">
                  <Check size={12} aria-hidden="true" /> 只读接入码已生成
                </span>
                <button
                  type="button"
                  className="text-xs text-selected-ink hover:underline"
                  onClick={() => {
                    void navigator.clipboard?.writeText(exportedCode).catch(() => {});
                    setNotice('已复制只读接入码到剪贴板。');
                  }}
                >
                  重新复制
                </button>
              </div>
              <code className="block break-all font-mono text-[11px] text-ink">{exportedCode}</code>
            </div>
          )}

          <form
            className="flex flex-wrap items-center gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              void handleImportOnboarding();
            }}
          >
            <input
              type="password"
              autoComplete="off"
              className="tool-field min-w-[16rem] flex-1 font-mono text-sm"
              aria-label="导入只读接入码"
              placeholder="粘贴 nvms1:... 只读接入码一键配置域名与密钥"
              value={importCodeInput}
              disabled={busyAction !== null}
              onChange={(e) => setImportCodeInput(e.target.value)}
            />
            <Button type="submit" variant="secondary" size="sm" disabled={busyAction !== null || !importCodeInput.trim()}>
              {busyAction === 'import' ? '导入中…' : '导入接入码'}
            </Button>
          </form>
        </div>
      </section>

      {/* Card 3: Daily Auto-Sync */}
      <section className="rounded-[12px] border border-hairline bg-panel p-4 shadow-[var(--shadow-rim-top),var(--shadow-card)] space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-[14px] font-semibold text-ink">每日自动同步</h3>
            <p className="text-xs text-ink-faint">
              {auto?.schedule ?? '每天 12:00（本机时间）'}单次 ETag 条件检查，无变更不下载；覆盖前自动本地备份。
            </p>
          </div>
          <Switch
            checked={Boolean(auto?.enabled)}
            disabled={busyAction !== null || !cfg}
            aria-label="启用每日自动同步"
            onCheckedChange={(checked) => void handleUpdateAutoSync(checked, auto?.mode)}
          />
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
          <span className="text-xs text-ink-soft">发现云端新版本时</span>
          <SegmentedControl
            ariaLabel="每日自动同步模式"
            size="sm"
            disabled={busyAction !== null || !cfg}
            value={auto?.mode ?? 'auto'}
            choices={[
              { value: 'auto', label: '自动下载更新' },
              { value: 'notify', label: '仅检查并提醒' },
            ]}
            onChange={(val) => {
              if (val === 'auto' || val === 'notify') {
                void handleUpdateAutoSync(Boolean(auto?.enabled), val);
              }
            }}
          />
        </div>

        {auto && (
          <div className="rounded-[8px] border border-hairline bg-well/55 px-3 py-2 text-xs text-ink-soft space-y-1">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span>状态：{auto.message}</span>
              {auto.result === 'update_available' && <Badge tone="warning" size="sm">云端有新版本</Badge>}
            </div>
            <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-ink-faint tabular-nums">
              <span>上次检查：{formatIso(auto.last_checked)}</span>
              <span>上次更新：{formatIso(auto.last_updated)}</span>
              {auto.next_check && <span>下次计划：{formatIso(auto.next_check)}</span>}
            </div>
          </div>
        )}
      </section>
    </div>
  );
}
