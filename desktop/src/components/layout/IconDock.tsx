/** Permanent 52px Icon Dock for NOVA's `dual-rail` layout preset.
 *  Preserves all primary navigation landmarks, `data-nav-tool` selectors,
 *  `[LOGO_SLOT]`, Settings trigger and sidebar collapse/expand control. */
import type { RefObject } from 'react';
import {
  getToolIcon,
  ICON_STROKE_WIDTH,
  MessageSquare,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Settings,
  type ToolIconName,
} from '../ui';
import type { ToolPage } from '../tools/SidebarTools';
import type { DesktopFeatures } from '../../api';
import { getBuiltinFeatureRegistry } from '../../plugins/catalog';

export interface IconDockProps {
  activeTool: ToolPage | null;
  features?: DesktopFeatures;
  settingsOpen: boolean;
  sidebarOpen: boolean;
  nonSessionView: boolean;
  heroActive: boolean;
  onChatHome: () => void;
  onNewSession: () => void;
  onOpenTool: (page: ToolPage) => void;
  onOpenSettings: () => void;
  onToggleSidebar: () => void;
  settingsButtonRef: RefObject<HTMLButtonElement | null>;
}

export function IconDock({
  activeTool,
  features,
  settingsOpen,
  sidebarOpen,
  nonSessionView,
  heroActive,
  onChatHome,
  onNewSession,
  onOpenTool,
  onOpenSettings,
  onToggleSidebar,
  settingsButtonRef,
}: IconDockProps) {
  const inChat = !activeTool && !settingsOpen;

  return (
    <div className="nova-icon-dock" data-icon-dock>
      {/* Compact [LOGO_SLOT] brand mark / quick return to chat */}
      <button
        type="button"
        onClick={onChatHome}
        title="NOVA · 首页"
        aria-label="NOVA 首页"
        className="nova-dock-logo motion-press focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-selected-ink"
      >
        <span
          aria-hidden="true"
          className="inline-flex h-5 w-5 items-center justify-center rounded-[6px] text-[12px] font-extrabold tracking-tight text-accent"
        >
          N
        </span>
      </button>

      {/* Primary Workspace Navigation */}
      <nav
        aria-label="工具导航"
        data-primary-nav
        className="flex min-h-0 flex-1 flex-col items-center gap-1 overflow-y-auto py-1"
      >
        {(!sidebarOpen || nonSessionView) && (
          <button
            type="button"
            data-new-session
            onClick={onNewSession}
            title="新建会话 (Ctrl+N)"
            aria-label="新会话"
            aria-keyshortcuts="Control+N"
            aria-current={heroActive && inChat ? 'page' : undefined}
            className="nova-new-session-btn motion-press mb-1 flex h-8 w-8 shrink-0 items-center justify-center rounded-[10px]"
          >
            <Plus size={16} strokeWidth={2.1} />
          </button>
        )}

        <button
          type="button"
          data-dock-chat
          aria-label="对话会话"
          title="对话会话"
          aria-current={inChat ? 'page' : undefined}
          onClick={onChatHome}
          className={`nova-dock-btn motion-press ${inChat ? 'is-active' : ''}`}
        >
          <MessageSquare size={17} strokeWidth={ICON_STROKE_WIDTH} />
        </button>

        <span aria-hidden="true" className="my-1 h-px w-6 bg-hairline-strong/45" />

        {getBuiltinFeatureRegistry().navEntries({ features: features ?? {} }).map((plugin) => {
          const entry = plugin.navEntry!;
          const key = plugin.id;
          const label = entry.label;
          const disabled = Boolean(entry.disabled);
          const Icon = getToolIcon(entry.icon as ToolIconName);
          const active = !disabled && !settingsOpen && activeTool === key;
          return (
            <button
              key={key}
              type="button"
              data-nav-tool={key}
              disabled={disabled}
              aria-label={label}
              title={disabled ? `${label}（${entry.disabledTitle ?? '后端暂不支持'}）` : label}
              aria-current={active ? 'page' : undefined}
              onClick={() => {
                if (!disabled) onOpenTool(key as ToolPage);
              }}
              className={`nova-dock-btn motion-press ${active ? 'is-active' : ''}`}
            >
              <Icon size={17} strokeWidth={ICON_STROKE_WIDTH} />
            </button>
          );
        })}
      </nav>

      {/* Bottom Utility Cluster */}
      <div className="mt-auto flex shrink-0 flex-col items-center gap-1 pt-2" data-sidebar-footer>
        <button
          ref={settingsButtonRef}
          type="button"
          data-nav-settings
          aria-label="设置"
          title="外观与设置"
          aria-current={settingsOpen ? 'page' : undefined}
          onClick={onOpenSettings}
          className={`nova-dock-btn motion-press ${settingsOpen ? 'is-active' : ''}`}
        >
          <Settings size={17} strokeWidth={ICON_STROKE_WIDTH} />
        </button>

        {!nonSessionView && (
          <button
            type="button"
            data-sidebar-toggle={sidebarOpen ? 'collapse' : 'expand'}
            aria-label={sidebarOpen ? '收起侧栏' : '展开侧栏'}
            title={sidebarOpen ? '收起会话栏' : '展开会话栏'}
            aria-expanded={sidebarOpen}
            aria-controls="session-navigation"
            onClick={onToggleSidebar}
            className="nova-dock-btn motion-press"
          >
            {sidebarOpen ? (
              <PanelLeftClose size={16} strokeWidth={ICON_STROKE_WIDTH} />
            ) : (
              <PanelLeftOpen size={16} strokeWidth={ICON_STROKE_WIDTH} />
            )}
          </button>
        )}
      </div>
    </div>
  );
}
