/** Confirmation & diagnostic modal for cloud model-config sync (NVMS1). */
import { Button, DialogFrame, Notice } from '../ui';
import type { SyncDialogState } from './types';

export interface ModelSyncDialogProps {
  readonly dialog: SyncDialogState | null;
  readonly syncBusy: 'inspect' | 'upload' | 'fetch' | null;
  readonly onClose: () => void;
  readonly onConfirm: () => void;
}

export function ModelSyncDialog({ dialog, syncBusy, onClose, onConfirm }: ModelSyncDialogProps) {
  return (
    <DialogFrame
      open={dialog !== null}
      onClose={() => !syncBusy && onClose()}
      role={dialog?.mode === 'fetch' ? 'alertdialog' : 'dialog'}
      title={dialog?.title ?? '云端同步'}
      maxWidth="540px"
      footer={
        dialog && (
          <div className="flex justify-end gap-2">
            {dialog.mode === 'upload' || dialog.mode === 'fetch' ? (
              <>
                <Button variant="secondary" size="sm" disabled={syncBusy !== null} onClick={onClose}>
                  取消
                </Button>
                <Button
                  variant={dialog.tone === 'danger' ? 'danger' : 'primary'}
                  size="sm"
                  disabled={syncBusy !== null}
                  onClick={onConfirm}
                >
                  {syncBusy ? '处理中…' : (dialog.confirmLabel ?? '确认')}
                </Button>
              </>
            ) : (
              <Button variant="primary" size="sm" onClick={onClose}>
                知道了
              </Button>
            )}
          </div>
        )
      }
    >
      {dialog && (
        <div className="space-y-3 text-[13px] text-ink-soft">
          <p className="leading-relaxed text-ink">{dialog.message}</p>
          {dialog.overview && <pre className="mm-sync-diff-pre">{dialog.overview}</pre>}
          {dialog.diffText && (
            <div className="space-y-1">
              <div className="text-xs font-medium text-ink">
                {dialog.mode === 'upload'
                  ? '变更预览（本机 → 云端）'
                  : dialog.mode === 'fetch'
                    ? '变更预览（云端 → 本机）'
                    : '结构差异明细'}
              </div>
              <pre className="mm-sync-diff-pre">{dialog.diffText}</pre>
            </div>
          )}
          {dialog.warnings && dialog.warnings.length > 0 && (
            <Notice tone="warning">
              <div className="space-y-1 text-xs">
                {dialog.warnings.map((w, idx) => (
                  <div key={idx}>{w}</div>
                ))}
              </div>
            </Notice>
          )}
          {dialog.detail && (
            <details className="mm-disclosure">
              <summary>查看详细诊断信息</summary>
              <pre className="mm-sync-diff-pre mt-2">{dialog.detail}</pre>
            </details>
          )}
        </div>
      )}
    </DialogFrame>
  );
}
