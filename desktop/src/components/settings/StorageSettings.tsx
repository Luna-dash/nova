import { useEffect, useState } from 'react';
import type { RetentionPolicyView, StorageStatusView } from '../../generated/bridgeContract';
import { getBridgeClient, useDomainStore } from '../../bridge';
import { getStorageStore } from '../../bridge/stores';
import {
  Badge,
  Button,
  Database,
  HardDrive,
  ICON_STROKE_WIDTH,
  Notice,
  RefreshCw,
  SegmentedControl,
  Switch,
  Trash2,
} from '../ui';

export function formatStorageBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

export function computeStorageSegments(status: StorageStatusView) {
  const segments = [
    { key: 'db', label: '对话与索引 (state.db)', bytes: status.db_bytes + status.wal_bytes, color: 'var(--color-accent)' },
    { key: 'l4', label: '冷归档载荷 (L4)', bytes: status.l4_bytes, color: '#3b82f6' },
    { key: 'checkpoints', label: '文件回滚快照', bytes: status.checkpoint_bytes, color: '#10b981' },
    { key: 'tasks', label: '附件与工作沙箱', bytes: status.attachment_bytes + status.tasks_bytes, color: '#f59e0b' },
  ];
  const total = Math.max(1, segments.reduce((sum, s) => sum + Math.max(0, s.bytes), 0));
  return segments.map((s) => ({
    ...s,
    percent: s.bytes > 0 ? Math.max(1.5, (s.bytes / total) * 100) : 0,
  }));
}

interface PreviewSummary {
  trashRoots: number;
  warmSessions: number;
  releasedCheckpoints: number;
  gcBytes: number;
  totalBytes: number;
}

function summarizeMaintainReport(report: Record<string, unknown>): PreviewSummary {
  const trash = (report.trash ?? {}) as Record<string, unknown>;
  const warm = (report.warm ?? {}) as Record<string, unknown>;
  const cp = (report.checkpoints ?? {}) as Record<string, unknown>;
  const gc = (report.gc ?? {}) as Record<string, unknown>;
  return {
    trashRoots: Number(trash.purged_roots ?? 0),
    warmSessions: Number(warm.sessions ?? 0),
    releasedCheckpoints: Number(cp.released_checkpoints ?? 0),
    gcBytes: Number(gc.total_reclaimable_bytes ?? 0),
    totalBytes: Number(report.total_reclaimed_bytes ?? 0),
  };
}

export function StorageSettings({ onOpenTrash }: { onOpenTrash?: () => void } = {}) {
  const client = getBridgeClient();
  const store = getStorageStore();
  const snap = useDomainStore(store);
  const state = snap.view;
  const status = state?.status ?? null;
  const policy = state?.policy ?? null;
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [error, setError] = useState('');
  const [preview, setPreview] = useState<PreviewSummary | null>(null);
  const [confirmEvalClean, setConfirmEvalClean] = useState(false);

  useEffect(() => {
    void store.refresh({ background: false }).catch((err) => {
      setError(String(err));
    });
  }, [store]);

  useEffect(() => {
    if (snap.error) setError(snap.error.message);
  }, [snap.error]);

  async function refreshAll() {
    setError('');
    try {
      await store.refresh({ background: false });
    } catch (err) {
      setError(String(err));
    }
  }

  async function updatePolicy(patch: Partial<RetentionPolicyView>) {
    if (!state || busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await client.call('storage.update_policy', {
        revision: state.settings_revision,
        policy: patch as Record<string, unknown>,
      });
      await store.refresh({ background: false });
      setPreview(null);
      setNotice('存储策略已保存');
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  }

  async function scanReclaimable() {
    if (busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const res = await client.call('storage.preview_maintain', {});
      const summary = summarizeMaintainReport(res.report);
      setPreview(summary);
      setNotice(
        summary.totalBytes > 0
          ? `预计可释放约 ${formatStorageBytes(summary.totalBytes)}`
          : '当前没有需要立即清理的过期载荷',
      );
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  }

  async function applyMaintain() {
    if (busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const res = await client.call('storage.apply_maintain', {});
      const summary = summarizeMaintainReport(res.report);
      setPreview(null);
      await store.refresh({ background: false });
      setNotice(
        `已完成清理：回收站 ${summary.trashRoots} 个会话，温层瘦身 ${summary.warmSessions} 个会话，释放检查点 ${summary.releasedCheckpoints} 个，预计释放 ${formatStorageBytes(summary.totalBytes)}`,
      );
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  }

  async function runVacuum() {
    if (busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const res = await client.call('storage.vacuum', {});
      await store.refresh({ background: false });
      const dbBytes = Number((res.status as Record<string, unknown>)?.database_bytes ?? 0);
      setNotice(`数据库深度整理完成，当前 state.db 体积为 ${formatStorageBytes(dbBytes)}（已启用增量页回收）`);
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  }

  async function cleanEvals() {
    if (busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const res = await client.call('storage.clean_evals', { apply: true, keep_latest: 0, older_than_days: 0 });
      setConfirmEvalClean(false);
      await store.refresh({ background: false });
      const removed = Number((res.report as Record<string, unknown>)?.removed_bytes ?? 0);
      const count = Number((res.report as Record<string, unknown>)?.removed_runs ?? 0);
      setNotice(`已清理 ${count} 个离线评测目录，释放 ${formatStorageBytes(removed)}`);
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  }

  const segments = status ? computeStorageSegments(status) : [];
  const autoVacLabel =
    status?.auto_vacuum_mode === 2 ? '增量自动回收' : status?.auto_vacuum_mode === 1 ? '全量自动回收' : '待升级（执行一次整理即可启用）';

  return (
    <div id="st-card-storage" data-settings-card="st-card-storage" className="space-y-6">
      {error && <Notice tone="danger">{error}</Notice>}
      {notice && <Notice tone="info">{notice}</Notice>}

      <section data-settings-subtopic="storage-overview">
        <div className="nova-settings-topic-head">
          <h3 className="nova-settings-topic-title flex items-center gap-2">
            <HardDrive size={14} strokeWidth={ICON_STROKE_WIDTH} />
            存储占用总览
          </h3>
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => void refreshAll()}>
            <RefreshCw size={13} strokeWidth={ICON_STROKE_WIDTH} />
            刷新
          </Button>
        </div>

        <div className="nova-settings-card space-y-4 p-4 sm:p-5">
          {!status ? (
            <p className="text-[13px] text-ink-faint">正在读取本地存储占用…</p>
          ) : (
            <>
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <div>
                  <span className="text-[24px] font-semibold tabular-nums text-ink">
                    {formatStorageBytes(status.managed_state_bytes)}
                  </span>
                  <span className="ml-2 text-[12px] text-ink-faint">受管状态总占用</span>
                </div>
                <Badge tone={status.auto_vacuum_mode === 2 ? 'neutral' : 'accent'}>
                  {autoVacLabel}
                </Badge>
              </div>

              <div className="flex h-2.5 w-full overflow-hidden rounded-full bg-well" aria-label="存储占用分布">
                {segments.map((seg) =>
                  seg.percent > 0 ? (
                    <div
                      key={seg.key}
                      title={`${seg.label}: ${formatStorageBytes(seg.bytes)}`}
                      style={{ width: `${seg.percent}%`, backgroundColor: seg.color }}
                    />
                  ) : null,
                )}
              </div>

              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {segments.map((seg) => (
                  <div key={seg.key} className="flex items-center justify-between rounded-[8px] border border-hairline/70 bg-well/50 px-3 py-2 text-[12.5px]">
                    <span className="flex items-center gap-2 text-ink-soft">
                      <span className="h-2.5 w-2.5 shrink-0 rounded-full" style={{ backgroundColor: seg.color }} />
                      {seg.label}
                    </span>
                    <span className="font-medium tabular-nums text-ink">{formatStorageBytes(seg.bytes)}</span>
                  </div>
                ))}
              </div>

              <div className="grid grid-cols-2 gap-2 border-t border-hairline/70 pt-3 sm:grid-cols-4">
                <div className="rounded-[8px] bg-well/40 px-3 py-2">
                  <div className="text-[11px] text-ink-faint">活跃会话</div>
                  <div className="mt-0.5 text-[15px] font-semibold tabular-nums text-ink">{status.active_sessions_count}</div>
                </div>
                <div className="rounded-[8px] bg-well/40 px-3 py-2">
                  <div className="text-[11px] text-ink-faint">已温层瘦身</div>
                  <div className="mt-0.5 text-[15px] font-semibold tabular-nums text-ink">{status.warm_sessions_count}</div>
                </div>
                <div className="rounded-[8px] bg-well/40 px-3 py-2">
                  <div className="text-[11px] text-ink-faint">置顶保护</div>
                  <div className="mt-0.5 text-[15px] font-semibold tabular-nums text-ink">{status.pinned_sessions_count}</div>
                </div>
                <div className="flex items-center justify-between rounded-[8px] bg-well/40 px-3 py-2">
                  <div>
                    <div className="text-[11px] text-ink-faint">回收站</div>
                    <div className="mt-0.5 text-[15px] font-semibold tabular-nums text-ink">
                      {status.trash_sessions_count}
                      <span className="ml-1 text-[11px] font-normal text-ink-faint">
                        ({formatStorageBytes(status.trash_estimated_bytes)})
                      </span>
                    </div>
                  </div>
                  {onOpenTrash && (
                    <Button size="sm" variant="ghost" onClick={onOpenTrash} aria-label="打开回收站">
                      <Trash2 size={13} strokeWidth={ICON_STROKE_WIDTH} />
                    </Button>
                  )}
                </div>
              </div>

              <div className="flex flex-wrap gap-x-5 gap-y-1 text-[11.5px] text-ink-faint">
                <span>库内空闲页：{formatStorageBytes(status.free_page_bytes)}</span>
                <span>去重帧池 (blobs)：{formatStorageBytes(status.blob_bytes)}</span>
                <span>账单归并桶：{status.usage_rollups_count} 条</span>
                {status.cold_archives_count > 0 && (
                  <span>冷归档包：{status.cold_archives_count} 个 ({formatStorageBytes(status.cold_archives_bytes)})</span>
                )}
              </div>
            </>
          )}
        </div>
      </section>

      {policy && (
        <section data-settings-subtopic="storage-policy">
          <div className="nova-settings-topic-head">
            <h3 className="nova-settings-topic-title">自动生命周期策略</h3>
            <span className="text-[11.5px] text-ink-faint">零额外模型费用 · 默认永久保留聊天正文与用量账单</span>
          </div>

          <div className="nova-settings-card space-y-4 p-4 sm:p-5">
            <div className="flex items-center justify-between gap-4">
              <div>
                <div className="text-[13.5px] font-medium text-ink">启用自动存储维护</div>
                <div className="text-[12px] text-ink-faint">启动空闲与每 6 小时自动执行一次轻量清理，置顶、运行中、待核查与关联项目会话自动豁免</div>
              </div>
              <Switch
                checked={policy.enabled}
                disabled={busy}
                aria-label="启用自动存储维护"
                onCheckedChange={(checked) => void updatePolicy({ enabled: checked })}
              />
            </div>

            <div className="space-y-1.5 border-t border-hairline/70 pt-3.5">
              <div className="text-[13px] font-medium text-ink">底层载荷自动瘦身周期（温层骨架化）</div>
              <p className="text-[12px] text-ink-faint">
                仅清理早期出站请求快照、超长终端输出与旧文件回滚快照，<strong>永久保留聊天正文、全文检索与用量账单</strong>。
              </p>
              <SegmentedControl
                size="sm"
                ariaLabel="底层载荷自动瘦身周期"
                value={String(policy.warm_after_days)}
                choices={[
                  { value: '14', label: '14 天' },
                  { value: '30', label: '30 天 (默认)' },
                  { value: '90', label: '90 天' },
                  { value: '0', label: '不自动瘦身' },
                ]}
                onChange={(v) => void updatePolicy({ warm_after_days: Number(v) })}
              />
            </div>

            <div className="space-y-1.5 border-t border-hairline/70 pt-3.5">
              <div className="text-[13px] font-medium text-ink">回收站保留期</div>
              <p className="text-[12px] text-ink-faint">
                删除的会话先进入回收站并保留此天数，到期自动彻底清理；清理前会自动归并历史 Token 账单。
              </p>
              <SegmentedControl
                size="sm"
                ariaLabel="回收站保留期"
                value={String(policy.trash_retention_days)}
                choices={[
                  { value: '7', label: '7 天' },
                  { value: '14', label: '14 天 (默认)' },
                  { value: '30', label: '30 天' },
                  { value: '0', label: '仅手动清空' },
                ]}
                onChange={(v) => void updatePolicy({ trash_retention_days: Number(v) })}
              />
            </div>

            <div className="space-y-1.5 border-t border-hairline/70 pt-3.5">
              <div className="text-[13px] font-medium text-ink">状态目录软上限</div>
              <p className="text-[12px] text-ink-faint">
                超过上限时优先按最久未活动顺序执行温层瘦身并回收空闲页，直至回落至 85% 水位。
              </p>
              <SegmentedControl
                size="sm"
                ariaLabel="状态目录软上限"
                value={String(policy.max_storage_mib)}
                choices={[
                  { value: '1024', label: '1 GB' },
                  { value: '2048', label: '2 GB (默认)' },
                  { value: '5120', label: '5 GB' },
                  { value: '0', label: '不限制' },
                ]}
                onChange={(v) => void updatePolicy({ max_storage_mib: Number(v) })}
              />
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-hairline/70 pt-3.5 text-[12px] text-ink-faint">
              <span>文件回滚快照策略：每个工作区保留最近 {policy.checkpoint_max_turns} 次 / 最长 {policy.checkpoint_retention_days} 天</span>
              <span>自动冷卸载：{policy.cold_archive_after_days > 0 ? `${policy.cold_archive_after_days} 天` : '已关闭（对话常驻主库）'}</span>
            </div>
          </div>
        </section>
      )}

      <section data-settings-subtopic="storage-maintenance">
        <div className="nova-settings-topic-head">
          <h3 className="nova-settings-topic-title flex items-center gap-2">
            <Database size={14} strokeWidth={ICON_STROKE_WIDTH} />
            手动维护与深度整理
          </h3>
        </div>

        <div className="nova-settings-card space-y-4 p-4 sm:p-5">
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="secondary" disabled={busy} onClick={() => void scanReclaimable()}>
              扫描可释放空间
            </Button>
            <Button variant="primary" disabled={busy} onClick={() => void applyMaintain()}>
              立即执行清理
            </Button>
            <Button variant="secondary" disabled={busy} onClick={() => void runVacuum()}>
              深度整理数据库 (Vacuum)
            </Button>
          </div>

          {preview && (
            <div className="rounded-[10px] border border-hairline bg-well/60 px-3.5 py-2.5 text-[12.5px] text-ink-soft">
              预览结果：过期回收站 <strong className="text-ink">{preview.trashRoots}</strong> 个、
              待瘦身会话 <strong className="text-ink">{preview.warmSessions}</strong> 个、
              可释放快照 <strong className="text-ink">{preview.releasedCheckpoints}</strong> 个、
              孤儿对象 <strong className="text-ink">{formatStorageBytes(preview.gcBytes)}</strong>，
              预计合计释放 <strong className="text-ink">{formatStorageBytes(preview.totalBytes)}</strong>。
            </div>
          )}

          {status && status.evals_bytes > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-[10px] border border-hairline bg-well/40 px-3.5 py-3">
              <div className="min-w-0 flex-1">
                <div className="text-[13px] font-medium text-ink">
                  开发评测产物 (data/evals)
                  <span className="ml-2 font-normal tabular-nums text-ink-faint">
                    {status.evals_runs_count} 轮 · {formatStorageBytes(status.evals_bytes)}
                  </span>
                </div>
                <div className="mt-0.5 text-[12px] text-ink-faint">
                  仅限手动清理，绝不会随日常自动维护静默删除。
                </div>
              </div>
              {confirmEvalClean ? (
                <div className="flex items-center gap-2">
                  <Button size="sm" variant="ghost" disabled={busy} onClick={() => setConfirmEvalClean(false)}>取消</Button>
                  <button type="button" className="btn btn-danger btn-sm" disabled={busy} onClick={() => void cleanEvals()}>
                    确认清空
                  </button>
                </div>
              ) : (
                <Button size="sm" variant="secondary" disabled={busy} onClick={() => setConfirmEvalClean(true)}>
                  清理评测产物
                </Button>
              )}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
