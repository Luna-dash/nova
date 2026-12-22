/** Remote workload sidebar: session creation, project picker, search/filter, and starred list. */
import type { Session } from '../api';
import type { ProjectCatalogItem } from './remoteHelpers';

export interface RemoteSessionSidebarProps {
  mobileMenuOpen: boolean;
  busyAction: boolean;
  projects: ProjectCatalogItem[];
  selectedProjectId: string;
  search: string;
  filterMode: 'all' | 'starred';
  sessions: Session[];
  hasMore: boolean;
  refreshing: boolean;
  onLoadMore: () => void;
  selectedId: string;
  starredIds: Set<string>;
  sessionsLoading: boolean;
  remotePluginCount: number;
  onCreateSession: () => void;
  onCloseMobileMenu: () => void;
  onSelectProjectId: (id: string) => void;
  onSearchChange: (value: string) => void;
  onFilterModeChange: (mode: 'all' | 'starred') => void;
  onSelectSession: (id: string) => void;
  onToggleStar: (id: string) => void;
}

export function RemoteSessionSidebar({
  mobileMenuOpen,
  busyAction,
  projects,
  selectedProjectId,
  search,
  filterMode,
  sessions,
  hasMore,
  refreshing,
  onLoadMore,
  selectedId,
  starredIds,
  sessionsLoading,
  remotePluginCount,
  onCreateSession,
  onCloseMobileMenu,
  onSelectProjectId,
  onSearchChange,
  onFilterModeChange,
  onSelectSession,
  onToggleStar,
}: RemoteSessionSidebarProps) {
  return (
    <aside className={`nv-sidebar${mobileMenuOpen ? ' is-open' : ''}`} aria-label="会话列表">
      <div className="nv-sidebar-head">
        <div className="nv-row">
          <button
            type="button"
            className="nv-btn is-primary"
            style={{ flex: 1 }}
            disabled={busyAction}
            onClick={onCreateSession}
          >
            + 新建会话
          </button>
          <button
            type="button"
            className="nv-btn nv-mobile-only"
            onClick={onCloseMobileMenu}
          >
            关闭
          </button>
        </div>
        {projects.length > 0 && (
          <select
            aria-label="选择工作项目"
            className="nv-select"
            value={selectedProjectId}
            onChange={e => onSelectProjectId(e.target.value)}
          >
            <option value="">临时会话（Scratch）</option>
            {projects.map(p => (
              <option key={p.id} value={p.id}>
                {p.label}
              </option>
            ))}
          </select>
        )}
        <div className="nv-search-wrap">
          <input
            type="search"
            aria-label="搜索会话或工作区"
            className="nv-input"
            style={{ flex: 1, minWidth: 0 }}
            placeholder="搜索会话或工作区…"
            value={search}
            onChange={e => onSearchChange(e.target.value)}
          />
          {search && (
            <button
              type="button"
              aria-label="清空搜索"
              className="nv-icon-btn"
              onClick={() => onSearchChange('')}
            >
              ×
            </button>
          )}
        </div>
        <div className="nv-filter-bar">
          <button
            type="button"
            className={`nv-chip-btn${filterMode === 'all' ? ' is-active' : ''}`}
            onClick={() => onFilterModeChange('all')}
          >
            全部
          </button>
          <button
            type="button"
            className={`nv-chip-btn${filterMode === 'starred' ? ' is-active' : ''}`}
            onClick={() => onFilterModeChange('starred')}
          >
            收藏 ({starredIds.size})
          </button>
        </div>
      </div>
      <div className="nv-session-list">
        {sessions.map(item => {
          const starred = starredIds.has(item.id);
          return (
            <div
              key={item.id}
              className={`nv-session-item${item.id === selectedId ? ' is-active' : ''}`}
            >
              <button
                type="button"
                className="nv-session-select"
                onClick={() => onSelectSession(item.id)}
              >
                <span className="nv-session-title">
                  {item.title || item.task_preview || `会话 ${item.id.slice(0, 8)}`}
                </span>
                <span className="nv-session-meta">
                  <span>{item.workspace || 'Scratch'}</span>
                  <span>{item.status || 'idle'}</span>
                </span>
              </button>
              <button
                type="button"
                aria-label={starred ? '取消收藏会话' : '收藏会话'}
                title={starred ? '取消收藏' : '收藏'}
                className={`nv-star-btn${starred ? ' is-starred' : ''}`}
                onClick={e => {
                  e.stopPropagation();
                  onToggleStar(item.id);
                }}
              >
                {starred ? '★' : '☆'}
              </button>
            </div>
          );
        })}
        {hasMore && (
          <button type="button" className="nv-btn" disabled={refreshing} onClick={onLoadMore}>
            {refreshing ? '正在同步…' : '加载更多'}
          </button>
        )}
        {sessions.length === 0 && (
          <p style={{ padding: '12px', color: 'var(--nv-ink-faint)', fontSize: '12.5px' }}>
            {sessionsLoading ? '正在同步会话列表…' : '暂无匹配会话'}
          </p>
        )}
      </div>
      <div style={{ padding: '8px 12px', borderTop: '1px solid var(--nv-hairline)', fontSize: '11px', color: 'var(--nv-ink-faint)' }}>
        Bridge v2 · 远程插件 {remotePluginCount} 项
      </div>
    </aside>
  );
}
