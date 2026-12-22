/** Safe cascade-delete & replacement confirmation dialog for models and channels. */
import { useMemo } from 'react';
import type { ModelConfiguration } from '../../api';
import { Button, DialogFrame, Notice } from '../ui';
import { findChannelReferences, findModelReferences } from './modelManagerLogic';
import type { DeleteModalState } from './types';

export interface DeleteModelDialogProps {
  readonly config: ModelConfiguration | null;
  readonly profiles: Record<string, Record<string, any>>;
  readonly profileIds: string[];
  readonly deleteModal: DeleteModalState | null;
  readonly busy: boolean;
  readonly onChange: (next: DeleteModalState | null) => void;
  readonly onConfirm: () => void;
}

export function DeleteModelDialog({
  config,
  profiles,
  profileIds,
  deleteModal,
  busy,
  onChange,
  onConfirm,
}: DeleteModelDialogProps) {
  const deleteModelRefs = useMemo(
    () => (deleteModal?.kind === 'model' ? findModelReferences(config, deleteModal.id) : null),
    [config, deleteModal],
  );
  const deleteChannelRefs = useMemo(
    () => (deleteModal?.kind === 'channel' ? findChannelReferences(config, deleteModal.id) : null),
    [config, deleteModal],
  );
  const deleteReplacementCandidates = useMemo(() => {
    if (!deleteModal) return [];
    if (deleteModal.kind === 'model') return profileIds.filter((id) => id !== deleteModal.id);
    return profileIds.filter((id) => profiles[id]?.channel !== deleteModal.id);
  }, [deleteModal, profileIds, profiles]);

  const missingMainReplacement =
    deleteModal !== null &&
    !deleteModal.replaceWith &&
    ((deleteModal.kind === 'model' && Boolean(deleteModelRefs?.hard.some((r) => r.key === 'selection.main'))) ||
      (deleteModal.kind === 'channel' && Boolean(deleteChannelRefs?.hard.some((r) => r.key === 'selection.main'))));

  return (
    <DialogFrame
      open={deleteModal !== null}
      onClose={() => !busy && onChange(null)}
      role="alertdialog"
      title={deleteModal?.kind === 'channel' ? `删除渠道「${deleteModal.id}」` : `删除模型「${deleteModal?.id}」`}
      maxWidth="480px"
      footer={
        deleteModal && (
          <div className="flex justify-end gap-2">
            <Button variant="secondary" size="sm" disabled={busy} onClick={() => onChange(null)}>
              取消
            </Button>
            <Button variant="danger" size="sm" disabled={busy || missingMainReplacement} onClick={onConfirm}>
              {deleteModal.replaceWith ? '替换引用并删除' : '确认删除'}
            </Button>
          </div>
        )
      }
    >
      {deleteModal?.kind === 'model' && deleteModelRefs && (
        <div className="space-y-3 text-[13px] text-ink-soft">
          <p>
            确认从配置中移除模型 <code className="font-mono text-ink">{deleteModal.id}</code>？
          </p>
          {deleteModelRefs.soft.length > 0 && (
            <Notice tone="info">将自动清理以下关联：{deleteModelRefs.soft.map((s) => s.label).join('、')}。</Notice>
          )}
          {deleteModelRefs.hard.length > 0 && (
            <div className="space-y-2 rounded-[10px] border border-hairline bg-well/60 p-3">
              <p className="font-medium text-ink">
                该模型正用于：{deleteModelRefs.hard.map((h) => h.label).join('、')}
              </p>
              {deleteReplacementCandidates.length > 0 ? (
                <label className="model-field !mb-0">
                  <span>选择替代模型（保存时自动切换并删除旧模型）</span>
                  <select
                    className="tool-field"
                    value={deleteModal.replaceWith}
                    onChange={(e) =>
                      onChange({
                        ...deleteModal,
                        replaceWith: e.target.value,
                        clearOptional: !e.target.value,
                      })
                    }
                  >
                    {!deleteModelRefs.hard.some((h) => h.key === 'selection.main') && (
                      <option value="">不指定替代（清空这些可选用途绑定）</option>
                    )}
                    {deleteReplacementCandidates.map((cid) => (
                      <option key={cid} value={cid}>
                        {cid} · {profiles[cid]?.channel}
                      </option>
                    ))}
                  </select>
                </label>
              ) : (
                <Notice tone="danger">这是最后一个模型，请先添加新模型后再删除。</Notice>
              )}
            </div>
          )}
        </div>
      )}
      {deleteModal?.kind === 'channel' && deleteChannelRefs && (
        <div className="space-y-3 text-[13px] text-ink-soft">
          <p>
            确认删除渠道 <code className="font-mono text-ink">{deleteModal.id}</code>？
            {deleteChannelRefs.modelIds.length > 0 &&
              ` 将同时删除该渠道下的 ${deleteChannelRefs.modelIds.length} 个模型（${deleteChannelRefs.modelIds.join('、')}）。`}
          </p>
          {deleteChannelRefs.hard.length > 0 && (
            <div className="space-y-2 rounded-[10px] border border-hairline bg-well/60 p-3">
              <p className="font-medium text-ink">
                该渠道下有模型正被引用：{deleteChannelRefs.hard.map((h) => `${h.label}(${h.profileId})`).join('、')}
              </p>
              {deleteReplacementCandidates.length > 0 ? (
                <label className="model-field !mb-0">
                  <span>选择其他渠道的替代模型</span>
                  <select
                    className="tool-field"
                    value={deleteModal.replaceWith}
                    onChange={(e) =>
                      onChange({
                        ...deleteModal,
                        replaceWith: e.target.value,
                        clearOptional: !e.target.value,
                      })
                    }
                  >
                    {!deleteChannelRefs.hard.some((h) => h.key === 'selection.main') && (
                      <option value="">不指定替代（清空可选用途绑定）</option>
                    )}
                    {deleteReplacementCandidates.map((cid) => (
                      <option key={cid} value={cid}>
                        {cid} · {profiles[cid]?.channel}
                      </option>
                    ))}
                  </select>
                </label>
              ) : (
                <Notice tone="danger">没有其他渠道的可用模型可供替代，请先添加替代模型。</Notice>
              )}
            </div>
          )}
        </div>
      )}
    </DialogFrame>
  );
}
