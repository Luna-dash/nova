/** Shared external extension management section powered by NOVA Bridge v2 `extensions.*` public service. */
import { useState } from 'react';
import type { RuntimeOptions } from '../../api';
import type { ExtensionCheckUpdateOutput, ExtensionStatusView } from '../../generated/bridgeContract';
import { getBridgeClient, useDomainStore } from '../../bridge';
import { getExtensionsStore } from '../../bridge/stores';
import {
  Badge,
  Blocks,
  Button,
  Download,
  ICON_STROKE_WIDTH,
  Input,
  Notice,
  RefreshCw,
  Trash2,
} from '../ui';

const INSTALL_ORIGIN_LABELS: Record<string, string> = {
  release: '官方发行版',
  archive: '本地离线包',
  rollback: '回滚版本',
  system: '系统 PATH',
};

export function formatExtensionBytes(bytes: number): string {
  if (!bytes || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function extensionSourceBadge(ext: ExtensionStatusView): {
  label: string;
  tone: 'success' | 'warning' | 'neutral';
} {
  if (ext.source === 'managed') {
    const ver = ext.version ? ` v${ext.version}` : '';
    return ext.compatible
      ? { label: `托管版${ver}`, tone: 'success' }
      : { label: `托管版${ver}（不兼容）`, tone: 'warning' };
  }
  if (ext.source === 'system') {
    const ver = ext.version ? ` v${ext.version}` : '';
    return ext.compatible
      ? { label: `系统 PATH${ver}`, tone: 'neutral' }
      : { label: `系统 PATH${ver}（不兼容）`, tone: 'warning' };
  }
  return { label: '未安装', tone: 'neutral' };
}

export function extensionActionMode(
  ext: ExtensionStatusView,
  check?: ExtensionCheckUpdateOutput | null,
): 'install' | 'update' | 'up_to_date' {
  if (!ext.managed_installed) return 'install';
  if (check?.update_available && check.asset_available) return 'update';
  return 'up_to_date';
}

export function canRollbackExtension(ext: ExtensionStatusView): boolean {
  return Boolean(ext.managed_installed && ext.rollback_version && ext.rollback_version !== ext.version);
}

export function ExtensionsSection({
  embedded = false,
  runtime = null,
}: {
  embedded?: boolean;
  runtime?: RuntimeOptions | null;
}) {
  const client = getBridgeClient();
  const extensionsStore = getExtensionsStore();
  const snap = useDomainStore(extensionsStore);
  const view = snap.view;
  const extensions = view?.extensions ?? [];

  const [busyId, setBusyId] = useState<string | null>(null);
  const [busyAction, setBusyAction] = useState<string>('');
  const [checks, setChecks] = useState<Record<string, ExtensionCheckUpdateOutput>>({});
  const [importOpenId, setImportOpenId] = useState<string | null>(null);
  const [archivePath, setArchivePath] = useState('');
  const [confirmUninstallId, setConfirmUninstallId] = useState<string | null>(null);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');

  async function runAction<T>(extId: string, actionLabel: string, fn: () => Promise<T>): Promise<T | null> {
    if (busyId !== null) return null;
    setBusyId(extId);
    setBusyAction(actionLabel);
    setError('');
    setNotice('');
    try {
      return await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return null;
    } finally {
      setBusyId(null);
      setBusyAction('');
    }
  }

  async function handleCheckUpdate(ext: ExtensionStatusView) {
    const res = await runAction(ext.id, 'check', () => client.call('extensions.check_update', { id: ext.id }));
    if (!res) return;
    setChecks((prev) => ({ ...prev, [ext.id]: res }));
    if (!res.asset_available) {
      setNotice(`未在官方发行仓库找到适用于 ${res.platform} 的兼容版本。`);
    } else if (res.update_available && res.latest_compatible_version) {
      setNotice(`发现可安装/升级的兼容版本 v${res.latest_compatible_version}。`);
    } else {
      setNotice(`${ext.name} 已是当前兼容通道最新版本（v${res.latest_compatible_version || ext.version || '未知'}）。`);
    }
  }

  async function handleInstall(ext: ExtensionStatusView, localPath?: string) {
    const trimmed = localPath?.trim();
    const res = await runAction(ext.id, trimmed ? 'import' : 'install', () =>
      client.call(
        'extensions.install',
        trimmed ? { id: ext.id, archive_path: trimmed } : { id: ext.id },
        { timeoutMs: 180_000 },
      ),
    );
    if (!res) return;
    setImportOpenId(null);
    setArchivePath('');
    setConfirmUninstallId(null);
    setChecks((prev) => {
      const next = { ...prev };
      delete next[ext.id];
      return next;
    });
    await extensionsStore.refresh();
    setNotice(`${ext.name} 已安装并验签通过（v${res.extension.version || '未知'}）。`);
  }

  async function handleUpdate(ext: ExtensionStatusView) {
    const res = await runAction(ext.id, 'update', () =>
      client.call('extensions.update', { id: ext.id }, { timeoutMs: 180_000 }),
    );
    if (!res) return;
    setChecks((prev) => {
      const next = { ...prev };
      delete next[ext.id];
      return next;
    });
    await extensionsStore.refresh();
    setNotice(
      res.changed
        ? `${ext.name} 已升级至 v${res.extension.version || '未知'}（已保留上一版本以便回滚）。`
        : `${ext.name} 已是最新兼容版本，无需升级。`,
    );
  }

  async function handleRollback(ext: ExtensionStatusView) {
    const res = await runAction(ext.id, 'rollback', () =>
      client.call('extensions.rollback', { id: ext.id }, { timeoutMs: 60_000 }),
    );
    if (!res) return;
    await extensionsStore.refresh();
    setNotice(`${ext.name} 已回滚至 v${res.extension.version || '未知'}。`);
  }

  async function handleUninstall(ext: ExtensionStatusView) {
    const res = await runAction(ext.id, 'uninstall', () =>
      client.call('extensions.uninstall', { id: ext.id }, { timeoutMs: 30_000 }),
    );
    if (!res) return;
    setConfirmUninstallId(null);
    setChecks((prev) => {
      const next = { ...prev };
      delete next[ext.id];
      return next;
    });
    await extensionsStore.refresh();
    setNotice(
      res.changed
        ? `已卸载 ${ext.name} 的 NOVA 托管目录（项目工作区内的索引文件未受影响）。`
        : `${ext.name} 当前无托管目录需要清理。`,
    );
  }

  const totalBytes = view?.total_managed_bytes ?? 0;

  return (
    <div data-settings-subtopic="extensions">
      {embedded && (
        <div className="nova-settings-topic-head">
          <h3 className="nova-settings-topic-title">外置扩展服务</h3>
          <span className="text-[11.5px] text-ink-faint">
            托管目录独立隔离 · 激活前自动冒烟验签
            {totalBytes > 0 ? ` · 已占用 ${formatExtensionBytes(totalBytes)}` : ''}
          </span>
        </div>
      )}
      <div className={embedded ? 'nova-settings-card space-y-3.5 p-4 sm:p-5' : 'space-y-3.5 rounded-[12px] border border-hairline bg-well/40 p-4'}>
        {!embedded && (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <p className="text-[13.5px] font-semibold text-ink">外置扩展服务</p>
              <p className="mt-0.5 text-[11.5px] text-ink-faint">
                统一管理可选开源外置引擎的官方发行版下载、离线包导入、协议验签、回滚与卸载。
              </p>
            </div>
            {totalBytes > 0 && (
              <span className="text-[11px] tabular-nums text-ink-faint">已占用 {formatExtensionBytes(totalBytes)}</span>
            )}
          </div>
        )}

        {notice && <Notice tone="info">{notice}</Notice>}
        {(error || snap.error) && (
          <Notice tone="danger" role="alert">{error || snap.error?.message || '读取外置扩展状态失败'}</Notice>
        )}

        {extensions.length === 0 ? (
          <p className="text-[12px] text-ink-faint">
            {snap.status === 'loading' || snap.status === 'idle' ? '正在读取外置扩展列表…' : '当前无已注册的外置扩展。'}
          </p>
        ) : (
          <div className="space-y-3">
            {extensions.map((ext) => {
              const badge = extensionSourceBadge(ext);
              const check = checks[ext.id] ?? null;
              const mode = extensionActionMode(ext, check);
              const isBusy = busyId === ext.id || ext.busy;
              const anyBusy = busyId !== null || ext.busy;
              const runtimeFlagKey = ext.runtime_flag as keyof RuntimeOptions | null;
              const featureEnabled = runtimeFlagKey && runtime ? Boolean(runtime[runtimeFlagKey]) : null;
              const originLabel = ext.install_origin ? (INSTALL_ORIGIN_LABELS[ext.install_origin] || ext.install_origin) : null;

              return (
                <div
                  key={ext.id}
                  data-extension-card={ext.id}
                  className="space-y-2.5 rounded-[10px] border border-hairline bg-well/50 p-3.5"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <Blocks size={14} strokeWidth={ICON_STROKE_WIDTH} className="shrink-0 text-accent" />
                        <span className="text-[13px] font-medium text-ink">{ext.name}</span>
                        <Badge tone={badge.tone}>{badge.label}</Badge>
                        {ext.protocol_label && (
                          <Badge tone="neutral">{ext.protocol_label}</Badge>
                        )}
                        {featureEnabled === false && (
                          <Badge tone="neutral">扩展开关未开启</Badge>
                        )}
                      </div>
                      <p className="mt-1 text-[11.5px] leading-relaxed text-ink-faint">{ext.description}</p>
                      <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-ink-faint">
                        <span>平台：{ext.platform}</span>
                        {originLabel && <span>来源：{originLabel}</span>}
                        {ext.managed_installed && ext.managed_bytes > 0 && (
                          <span className="tabular-nums">体积：{formatExtensionBytes(ext.managed_bytes)}</span>
                        )}
                        {ext.source === 'managed' && ext.system_version && (
                          <span>系统兜底：v{ext.system_version}（托管版优先）</span>
                        )}
                        {canRollbackExtension(ext) && (
                          <span>可回滚：v{ext.rollback_version}</span>
                        )}
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                      {mode === 'install' && (
                        <Button
                          type="button"
                          size="sm"
                          variant="primary"
                          loading={isBusy && busyAction === 'install'}
                          disabled={anyBusy || !ext.platform_supported}
                          onClick={() => void handleInstall(ext)}
                        >
                          <Download size={12} strokeWidth={ICON_STROKE_WIDTH} />
                          一键安装
                        </Button>
                      )}
                      {mode === 'update' && check?.latest_compatible_version && (
                        <Button
                          type="button"
                          size="sm"
                          variant="primary"
                          loading={isBusy && busyAction === 'update'}
                          disabled={anyBusy}
                          onClick={() => void handleUpdate(ext)}
                        >
                          <Download size={12} strokeWidth={ICON_STROKE_WIDTH} />
                          升级到 v{check.latest_compatible_version}
                        </Button>
                      )}
                      <Button
                        type="button"
                        size="sm"
                        variant="secondary"
                        loading={isBusy && busyAction === 'check'}
                        disabled={anyBusy}
                        onClick={() => void handleCheckUpdate(ext)}
                      >
                        <RefreshCw size={12} strokeWidth={ICON_STROKE_WIDTH} />
                        检查更新
                      </Button>
                      {canRollbackExtension(ext) && (
                        <Button
                          type="button"
                          size="sm"
                          variant="secondary"
                          loading={isBusy && busyAction === 'rollback'}
                          disabled={anyBusy}
                          onClick={() => void handleRollback(ext)}
                        >
                          回滚至 v{ext.rollback_version}
                        </Button>
                      )}
                      <Button
                        type="button"
                        size="sm"
                        variant="ghost"
                        disabled={anyBusy}
                        onClick={() => {
                          setImportOpenId(importOpenId === ext.id ? null : ext.id);
                          setArchivePath('');
                          setConfirmUninstallId(null);
                        }}
                      >
                        导入本地包
                      </Button>
                      {ext.managed_installed && (
                        confirmUninstallId === ext.id ? (
                          <div className="flex items-center gap-1">
                            <Button
                              type="button"
                              size="sm"
                              variant="danger"
                              loading={isBusy && busyAction === 'uninstall'}
                              disabled={anyBusy}
                              onClick={() => void handleUninstall(ext)}
                            >
                              确认卸载
                            </Button>
                            <Button
                              type="button"
                              size="sm"
                              variant="ghost"
                              disabled={anyBusy}
                              onClick={() => setConfirmUninstallId(null)}
                            >
                              取消
                            </Button>
                          </div>
                        ) : (
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            disabled={anyBusy}
                            aria-label={`卸载 ${ext.name}`}
                            onClick={() => {
                              setConfirmUninstallId(ext.id);
                              setImportOpenId(null);
                            }}
                          >
                            <Trash2 size={12} strokeWidth={ICON_STROKE_WIDTH} />
                            卸载
                          </Button>
                        )
                      )}
                    </div>
                  </div>

                  {check && (
                    <div className="rounded-[8px] border border-hairline/80 bg-paper/70 px-2.5 py-1.5 text-[11px] text-ink-soft">
                      {check.asset_available ? (
                        <span>
                          兼容通道最新：<strong>v{check.latest_compatible_version}</strong>
                          {check.asset_size ? `（${formatExtensionBytes(check.asset_size)}）` : ''}
                          {check.latest_upstream_version && check.latest_upstream_version !== check.latest_compatible_version
                            ? ` · 上游最新 v${check.latest_upstream_version}（当前 NOVA 暂未兼容该大版本）`
                            : ''}
                        </span>
                      ) : (
                        <span>当前平台（{check.platform}）暂无匹配的官方兼容归档，可使用「导入本地包」离线安装。</span>
                      )}
                    </div>
                  )}

                  {ext.error && (
                    <p role="alert" className="text-[11px] text-danger">托管版本异常：{ext.error}</p>
                  )}

                  {importOpenId === ext.id && (
                    <form
                      onSubmit={(e) => {
                        e.preventDefault();
                        if (archivePath.trim()) void handleInstall(ext, archivePath);
                      }}
                      className="space-y-2 rounded-[8px] border border-hairline bg-paper p-2.5"
                    >
                      <p className="text-[11px] text-ink-faint">
                        输入官方发行归档的本地完整路径（支持 <code>.zip</code> / <code>.tar.gz</code> / <code>.tgz</code>），导入前将执行安全解压与隔离冒烟验签。
                      </p>
                      <div className="flex flex-wrap items-center gap-2">
                        <Input
                          size="sm"
                          value={archivePath}
                          disabled={anyBusy}
                          placeholder="例如 D:\downloads\codegraph-win32-x64.zip"
                          className="min-w-[240px] flex-1 font-mono"
                          onChange={(e) => setArchivePath(e.target.value)}
                        />
                        <Button
                          type="submit"
                          size="sm"
                          variant="primary"
                          loading={isBusy && busyAction === 'import'}
                          disabled={anyBusy || !archivePath.trim()}
                        >
                          确认导入
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          disabled={anyBusy}
                          onClick={() => {
                            setImportOpenId(null);
                            setArchivePath('');
                          }}
                        >
                          取消
                        </Button>
                      </div>
                    </form>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
