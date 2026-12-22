/** Remote workload session header: title/rename, runtime badges, and session-level selectors. */
import type { ApprovalMode, Snapshot, SubagentMode } from '../api';
import type { RemoteModelOption } from './remoteHelpers';

export interface RemoteSessionHeaderProps {
  selectedId: string;
  snapshot: Snapshot | null;
  renaming: boolean;
  renameDraft: string;
  busyAction: boolean;
  activeSubagentCount: number;
  modelOptions: RemoteModelOption[];
  activeProfileId: string;
  activeProfileMeta: RemoteModelOption | undefined;
  effortOptions: string[];
  onToggleMobileMenu: () => void;
  onRenameDraftChange: (value: string) => void;
  onStartRename: () => void;
  onCancelRename: () => void;
  onSubmitRename: () => void;
  onSelectModel: (profile: string, effort?: string | null) => void;
  onSelectApprovalMode: (mode: ApprovalMode) => void;
  onSelectSubagentMode: (mode: SubagentMode) => void;
  onDeleteSession: () => void;
}

export function RemoteSessionHeader({
  selectedId,
  snapshot,
  renaming,
  renameDraft,
  busyAction,
  activeSubagentCount,
  modelOptions,
  activeProfileId,
  activeProfileMeta,
  effortOptions,
  onToggleMobileMenu,
  onRenameDraftChange,
  onStartRename,
  onCancelRename,
  onSubmitRename,
  onSelectModel,
  onSelectApprovalMode,
  onSelectSubagentMode,
  onDeleteSession,
}: RemoteSessionHeaderProps) {
  return (
    <header className="nv-header">
      <div className="nv-row" style={{ minWidth: 0, flex: '1 1 200px' }}>
        <button
          type="button"
          className="nv-btn nv-mobile-only"
          onClick={onToggleMobileMenu}
        >
          会话
        </button>
        {renaming ? (
          <form
            className="nv-rename-form"
            onSubmit={e => {
              e.preventDefault();
              onSubmitRename();
            }}
          >
            <input
              aria-label="编辑会话名称"
              className="nv-input"
              value={renameDraft}
              autoFocus
              onChange={e => onRenameDraftChange(e.target.value)}
              onKeyDown={e => {
                if (e.key === 'Escape') onCancelRename();
              }}
            />
            <button type="submit" className="nv-btn is-primary" disabled={busyAction}>
              保存
            </button>
            <button type="button" className="nv-btn" onClick={onCancelRename}>
              取消
            </button>
          </form>
        ) : (
          <strong className="nv-header-title">
            {snapshot?.session?.title || snapshot?.session?.task_preview || 'NOVA 远程工作台'}
          </strong>
        )}
        {snapshot?.busy && <span className="nv-badge is-accent">运行中</span>}
        {snapshot && snapshot.queued_count > 0 && (
          <span className="nv-badge">排队 {snapshot.queued_count}</span>
        )}
        {activeSubagentCount > 0 && (
          <span className="nv-badge is-accent">子代理 {activeSubagentCount}</span>
        )}
      </div>
      {selectedId && (
        <div className="nv-row" style={{ flexWrap: 'wrap' }}>
          {modelOptions.length > 0 && (
            <select
              aria-label="模型选择"
              className="nv-select"
              value={activeProfileId}
              disabled={snapshot?.busy}
              onChange={e => onSelectModel(e.target.value)}
            >
              {modelOptions.map(opt => (
                <option key={opt.id} value={opt.id}>
                  {opt.id}
                </option>
              ))}
            </select>
          )}
          {effortOptions.length > 0 && (
            <select
              aria-label="思考强度"
              className="nv-select"
              value={snapshot?.model_selection?.effort || activeProfileMeta?.reasoning?.default || effortOptions[0]}
              disabled={snapshot?.busy}
              onChange={e => onSelectModel(activeProfileId, e.target.value)}
            >
              {effortOptions.map(ef => (
                <option key={ef} value={ef}>
                  强度: {ef}
                </option>
              ))}
            </select>
          )}
          <select
            aria-label="审批模式"
            className="nv-select"
            value={snapshot?.approval_mode || 'trusted'}
            disabled={snapshot?.busy}
            onChange={e => onSelectApprovalMode(e.target.value as ApprovalMode)}
          >
            <option value="trusted">标准审批</option>
            <option value="auto">自动放行</option>
          </select>
          <select
            aria-label="子代理模式"
            className="nv-select"
            value={snapshot?.subagents?.mode || 'auto'}
            disabled={snapshot?.busy}
            onChange={e => onSelectSubagentMode(e.target.value as SubagentMode)}
          >
            <option value="auto">子代理: 自动</option>
            <option value="off">子代理: 关闭</option>
          </select>
          <button
            type="button"
            aria-label="重命名会话"
            className="nv-btn"
            disabled={busyAction}
            onClick={onStartRename}
          >
            重命名会话
          </button>
          <button
            type="button"
            className="nv-btn is-danger"
            disabled={busyAction || snapshot?.busy}
            onClick={onDeleteSession}
          >
            删除
          </button>
        </div>
      )}
    </header>
  );
}
