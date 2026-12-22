import { useCallback, useEffect, useState } from 'react';
import type { DeletedSessionItem } from '../../api';
import { getBridgeClient } from '../../bridge';
import { formatStorageBytes } from '../settings/StorageSettings';
import {
  Button,
  DialogFrame,
  ICON_STROKE_WIDTH,
  Notice,
  RotateCcw,
  Trash2,
} from '../ui';

function deletedLabel(item: DeletedSessionItem): string {
  return item.title || item.workspace.split(/[\\/]/).filter(Boolean).pop() || '工作会话';
}

export function TrashDialog({
  open,
  onClose,
  onRestored,
}: {
  open: boolean;
  onClose: () => void;
  onRestored?: () => Promise<void> | void;
}) {
  const client = getBridgeClient();
  const [items, setItems] = useState<DeletedSessionItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [confirmClearAll, setConfirmClearAll] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const res = await client.call('sessions.list_deleted', {});
      setItems(res.deleted ?? []);
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }, [client]);

  useEffect(() => {
    if (open) {
      setNotice('');
      setConfirmClearAll(false);
      void load();
    }
  }, [open, load]);

  async function restoreOne(id: string) {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await client.call('sessions.restore', { session: id });
      setNotice('会话已恢复至会话列表');
      await load();
      await onRestored?.();
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  }

  async function purgeOne(id: string) {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const res = await client.call('sessions.purge', { sessions: [id], all_deleted: false });
      const reclaimed = Number(res.estimated_reclaimed_bytes ?? 0) + Number(res.sandbox_bytes_removed ?? 0);
      setNotice(`已彻底删除会话并释放约 ${formatStorageBytes(reclaimed)}`);
      await load();
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  }

  async function purgeAll() {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const res = await client.call('sessions.purge', { all_deleted: true });
      const reclaimed = Number(res.estimated_reclaimed_bytes ?? 0) + Number(res.sandbox_bytes_removed ?? 0);
      setConfirmClearAll(false);
      setNotice(`已清空 ${res.purged_roots} 个会话，预计释放 ${formatStorageBytes(reclaimed)}`);
      await load();
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  }

  if (!open) return null;
  const totalEstimated = items.reduce((sum, item) => sum + (item.estimated_bytes || 0), 0);

  return (
    <DialogFrame
      open
      onClose={onClose}
      title="回收站"
      titleId="trash-dialog-title"
      preventClose={busy}
      dataAttr="data-trash-dialog"
    >
      <div className="space-y-3">
        <p className="text-[12.5px] text-ink-faint">
          已删除的会话在此暂存，随时可恢复；彻底删除后历史 Token 账单仍会保留，且绝不会删除你的代码工作区文件。
        </p>
        {error && <Notice tone="danger">{error}</Notice>}
        {notice && <Notice tone="info">{notice}</Notice>}

        <div className="max-h-[340px] space-y-1.5 overflow-y-auto pr-1">
          {loading && !items.length && (
            <p className="py-6 text-center text-[13px] text-ink-faint">正在加载回收站…</p>
          )}
          {!loading && !items.length && (
            <p className="py-8 text-center text-[13px] text-ink-faint">回收站为空</p>
          )}
          {items.map((item) => (
            <div
              key={item.id}
              data-trash-row={item.id}
              className="flex items-center justify-between gap-3 rounded-[9px] border border-hairline bg-well/45 px-3 py-2.5"
            >
              <div className="min-w-0 flex-1">
                <div className="truncate text-[13px] font-medium text-ink">{deletedLabel(item)}</div>
                <div className="mt-0.5 flex flex-wrap gap-x-2 text-[11px] text-ink-faint">
                  <span className="truncate max-w-[200px]" title={item.workspace}>{item.workspace}</span>
                  <span>{item.message_count} 条消息</span>
                  <span className="tabular-nums">{formatStorageBytes(item.estimated_bytes)}</span>
                  <span>删于 {item.deleted_at.slice(0, 10)}</span>
                </div>
              </div>
              <div className="flex shrink-0 items-center gap-1">
                <Button size="sm" variant="secondary" disabled={busy} onClick={() => void restoreOne(item.id)}>
                  <RotateCcw size={12} strokeWidth={ICON_STROKE_WIDTH} />
                  恢复
                </Button>
                <Button size="sm" variant="ghost" disabled={busy} onClick={() => void purgeOne(item.id)} aria-label={`彻底删除 ${deletedLabel(item)}`}>
                  <Trash2 size={13} strokeWidth={ICON_STROKE_WIDTH} className="text-danger" />
                </Button>
              </div>
            </div>
          ))}
        </div>

        <div className="flex items-center justify-between gap-2 border-t border-hairline/70 pt-3">
          <span className="text-[12px] text-ink-faint">
            共 {items.length} 个 · 约 {formatStorageBytes(totalEstimated)}
          </span>
          <div className="flex items-center gap-2">
            {items.length > 0 && (
              confirmClearAll ? (
                <>
                  <Button size="sm" variant="ghost" disabled={busy} onClick={() => setConfirmClearAll(false)}>取消</Button>
                  <button type="button" className="btn btn-danger btn-sm" disabled={busy} onClick={() => void purgeAll()}>
                    确认清空
                  </button>
                </>
              ) : (
                <Button size="sm" variant="secondary" disabled={busy} onClick={() => setConfirmClearAll(true)}>
                  清空回收站
                </Button>
              )
            )}
            <Button size="sm" variant="primary" disabled={busy} onClick={onClose}>关闭</Button>
          </div>
        </div>
      </div>
    </DialogFrame>
  );
}
