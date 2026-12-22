/** Remote workload message composer bar with staged upload chips and stop/send controls. */
import type { RemoteUploadDraft } from './remoteSessionState';

export interface RemoteComposerBarProps {
  prompt: string;
  stagedUploads: readonly RemoteUploadDraft[];
  busy: boolean;
  uploading: boolean;
  sending: boolean;
  onPromptChange: (value: string) => void;
  onRemoveUpload: (key: string) => void;
  onFileUpload: (files: FileList | null) => void;
  onStop: () => void;
  onSend: () => void;
}

export function RemoteComposerBar({
  prompt,
  stagedUploads,
  busy,
  uploading,
  sending,
  onPromptChange,
  onRemoveUpload,
  onFileUpload,
  onStop,
  onSend,
}: RemoteComposerBarProps) {
  return (
    <form
      className="nv-composer"
      onSubmit={e => {
        e.preventDefault();
        onSend();
      }}
    >
      {stagedUploads.length > 0 && (
        <div className="nv-row" style={{ flexWrap: 'wrap' }}>
          {stagedUploads.map(u => (
            <span key={u.key} className="nv-badge nv-upload-chip">
              <span>{u.name} ({Math.max(1, Math.round(u.size / 1024))} KB)</span>
              <button
                type="button"
                aria-label={`移除附件 ${u.name}`}
                className="nv-chip-x"
                onClick={() => onRemoveUpload(u.key)}
              >
                ×
              </button>
            </span>
          ))}
        </div>
      )}
      <textarea
        aria-label="发送消息"
        className="nv-textarea"
        placeholder={busy ? '任务运行中，发送将自动排队…' : '输入消息（Ctrl+Enter 发送）…'}
        value={prompt}
        onChange={e => onPromptChange(e.target.value)}
        onKeyDown={e => {
          if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
            e.preventDefault();
            onSend();
          }
        }}
      />
      <div className="nv-row" style={{ justifyContent: 'space-between' }}>
        <label className="nv-btn" style={{ display: 'inline-flex', alignItems: 'center', gap: '4px' }}>
          <input
            type="file"
            multiple
            hidden
            disabled={uploading}
            onChange={e => {
              onFileUpload(e.target.files);
              e.target.value = '';
            }}
          />
          {uploading ? '上传中…' : '添加附件'}
        </label>
        <div className="nv-row">
          {busy && (
            <button type="button" className="nv-btn is-danger" onClick={onStop}>
              停止
            </button>
          )}
          <button
            type="submit"
            className="nv-btn is-primary"
            disabled={sending || uploading || (!prompt.trim() && stagedUploads.length === 0)}
          >
            {busy ? '排队发送' : '发送'}
          </button>
        </div>
      </div>
    </form>
  );
}
