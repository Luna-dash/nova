import { useState } from 'react';
import {
  AgentAvatar,
  ArrowRight,
  Badge,
  Button,
  Check,
  ChevronDown,
  ChevronRight,
  FileText,
  FolderOpen,
  IconButton,
  ImagePlus,
  Input,
  PanelLeftClose,
  PanelRightClose,
  Plus,
  POPOVER_SURFACE_CLASS,
  Search,
  Settings,
  Sparkles,
  Switch,
  TOOL_ICONS,
  type AgentAvatarVariant,
} from '../components/ui';
import { Wordmark } from '../components/layout/Wordmark';
import {
  MOCK_SESSIONS,
  MOCK_SIDEBAR_TOOLS,
  MOCK_SUBAGENTS,
} from './mockData';

export interface WorkspaceSceneProps {
  avatar: AgentAvatarVariant;
  popover?: boolean;
  compact?: boolean;
}

function EffortGauge({ level = 3 }: { level?: 1 | 2 | 3 }) {
  return (
    <span className="inline-flex items-end gap-[2px]" aria-hidden="true">
      <span
        className={`w-[2.5px] rounded-full ${level >= 1 ? 'h-[5px] bg-selected-ink' : 'h-[5px] bg-hairline-strong'}`}
      />
      <span
        className={`w-[2.5px] rounded-full ${level >= 2 ? 'h-[8px] bg-selected-ink' : 'h-[8px] bg-hairline-strong'}`}
      />
      <span
        className={`w-[2.5px] rounded-full ${level >= 3 ? 'h-[11px] bg-selected-ink' : 'h-[11px] bg-hairline-strong'}`}
      />
    </span>
  );
}

export function WorkspaceScene({
  avatar,
  popover = false,
  compact = false,
}: WorkspaceSceneProps) {
  const [selectedChoice, setSelectedChoice] = useState<'hybrid' | 'frosted'>('hybrid');
  const [autoApprove, setAutoApprove] = useState(true);

  if (compact) {
    return (
      <div className="flex h-full w-full bg-canvas p-2.5 text-ink">
        {/* Compact Sidebar */}
        <aside className="flex w-[144px] shrink-0 flex-col justify-between pr-2">
          <div className="space-y-2.5">
            <div className="flex items-center justify-between px-1 pt-0.5">
              <Wordmark size="md" />
            </div>

            <button
              type="button"
              className="row-interactive flex w-full items-center gap-1.5 px-2 py-1.5 text-[12px] font-medium text-ink"
            >
              <Plus className="h-3.5 w-3.5 text-accent" strokeWidth={1.75} />
              <span>新会话</span>
            </button>

            <div className="space-y-0.5">
              {MOCK_SIDEBAR_TOOLS.slice(0, 4).map((tool) => {
                const Icon = TOOL_ICONS[tool.id];
                return (
                  <div
                    key={tool.id}
                    className="row-interactive flex items-center gap-2 px-2 py-1 text-[11.5px] text-ink-soft"
                  >
                    <Icon className="h-3.5 w-3.5 shrink-0 text-ink-faint" strokeWidth={1.75} />
                    <span className="truncate">{tool.label}</span>
                  </div>
                );
              })}
            </div>

            <div className="rounded-[8px] border border-attention/25 bg-attention-soft/70 p-2">
              <div className="flex items-center justify-between text-[10.5px] font-semibold text-accent-ink">
                <span>需要你</span>
                <Badge tone="accent" size="sm">1</Badge>
              </div>
              <p className="mt-1 truncate text-[11px] text-ink">设计语言确认</p>
            </div>

            <div className="space-y-0.5 pt-0.5">
              <div className="px-2 text-[10px] font-medium uppercase tracking-wider text-section-ink">
                今天
              </div>
              {MOCK_SESSIONS.map((s) => (
                <div
                  key={s.id}
                  aria-current={s.selected ? 'page' : undefined}
                  className="row-interactive flex items-center gap-1.5 px-2 py-1.5 text-[11.5px]"
                >
                  <AgentAvatar role={s.role} variant={avatar} size={18} status={s.needsYou ? 'waiting' : 'idle'} />
                  <span className={`truncate ${s.selected ? 'font-medium text-ink' : 'text-ink-soft'}`}>
                    {s.title}
                  </span>
                </div>
              ))}
            </div>
          </div>

          <div className="flex items-center justify-between border-t border-hairline/70 px-1.5 pt-2 text-[11.5px] text-ink-soft">
            <span className="inline-flex items-center gap-1.5">
              <Settings className="h-3.5 w-3.5" strokeWidth={1.75} />
              设置
            </span>
            <Badge tone="selected" size="sm">v0.4</Badge>
          </div>
        </aside>

        {/* Compact Floating Paper Sheet */}
        <section className="relative flex min-w-0 flex-1 flex-col overflow-hidden rounded-[12px] border border-hairline/70 bg-paper shadow-[var(--kiki-sheet-shadow)]">
          <header className="conversation-header-band flex h-[44px] shrink-0 items-center justify-between px-3">
            <div className="flex min-w-0 items-center gap-2">
              <span className="truncate text-[12.5px] font-medium text-ink">
                NOVA 设计语言重构
              </span>
              <Badge tone="accent" size="sm" dot>等待回答</Badge>
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              <Badge tone="selected" size="sm">自动审批</Badge>
            </div>
          </header>

          <div className="flex-1 space-y-2.5 overflow-hidden px-3.5 py-3">
            {/* User bubble */}
            <div className="flex justify-end">
              <div className="max-w-[82%] rounded-[16px] bg-bubble-user px-3 py-2 text-[12.5px] leading-[1.45] text-ink">
                请统一亮暗色彩变量，并保留微立体与克制轻透质感。
              </div>
            </div>

            {/* Process summary */}
            <div className="flex items-center gap-2 rounded-[10px] border border-hairline bg-panel px-2.5 py-1.5 text-[11.5px] text-ink-soft shadow-[var(--shadow-rim-top)]">
              <ChevronRight className="h-3.5 w-3.5 text-ink-faint" strokeWidth={1.75} />
              <span>已核查 4 个核心文件 · WCAG AA 对比度全部 &gt;= 4.89:1</span>
            </div>

            {/* Assistant reply */}
            <div className="flex items-start gap-2.5">
              <AgentAvatar role="xiaomajiang" variant={avatar} size={28} status="working" />
              <div className="nova-prose min-w-0 flex-1 text-[12.5px] leading-[1.5]">
                <p className="m-0 text-ink">
                  已完成 <code>tokens.css</code> 语义收口：桌面卡片保持实体微立体，浮层与顶栏采用安全轻透。
                </p>
              </div>
            </div>

            {/* Needs You Card */}
            <div
              data-needs-you
              className="rounded-[10px] border border-hairline bg-panel p-2.5 shadow-[var(--shadow-rim-top),var(--shadow-card)]"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-1.5 text-[11.5px] font-semibold text-ink">
                  <span className="h-1.5 w-1.5 rounded-full bg-accent" />
                  <span>需要你的回答 · 小码酱</span>
                </div>
                <Badge tone="warning" size="sm">等待处理</Badge>
              </div>
              <p className="mt-1 text-[11.5px] text-ink-soft">
                确认默认材质基线是否采用 hybrid 平衡态？
              </p>
              <div className="mt-2 flex flex-wrap items-center gap-1.5">
                <Button
                  size="xs"
                  variant={selectedChoice === 'hybrid' ? 'primary' : 'secondary'}
                  onClick={() => setSelectedChoice('hybrid')}
                >
                  采用 hybrid
                </Button>
                <Button
                  size="xs"
                  variant={selectedChoice === 'frosted' ? 'primary' : 'secondary'}
                  onClick={() => setSelectedChoice('frosted')}
                >
                  采用 frosted
                </Button>
                <span className="ml-auto inline-flex items-center gap-1.5">
                  <Switch
                    size="sm"
                    checked={autoApprove}
                    onCheckedChange={setAutoApprove}
                    aria-label="智能审批"
                  />
                </span>
              </div>
            </div>
          </div>

          {/* Composer Card */}
          <div className="shrink-0 px-3 pb-3">
            <div
              data-composer-card
              className="composer-card rounded-[14px] bg-panel px-3 py-2"
            >
              <div className="text-[12px] text-ink-faint">描述目标、要求和预期结果…</div>
              <div className="mt-2 flex items-center justify-between">
                <div className="inline-flex items-center gap-2 text-[11px] text-ink-soft">
                  <span className="inline-flex items-center gap-1 rounded-[6px] bg-well px-2 py-0.5 font-mono text-[10.5px] text-ink">
                    <EffortGauge level={3} />
                    claude-sonnet-4 · high
                  </span>
                </div>
                <button
                  type="button"
                  aria-label="发送"
                  className="inline-flex h-6 w-6 items-center justify-center rounded-full bg-accent text-on-accent shadow-[var(--shadow-rim-top)]"
                >
                  <ArrowRight className="h-3.5 w-3.5" strokeWidth={2} />
                </button>
              </div>
            </div>
          </div>
        </section>
      </div>
    );
  }

  return (
    <div className="nova-desktop-chrome flex h-full w-full flex-col overflow-hidden bg-canvas text-ink select-none">
      {/* Decorative Tauri 2 Window Chrome (mocked, zero IPC) */}
      <div className="nova-window-chrome items-center justify-between px-3 text-[11.5px] text-ink-faint">
        <div className="flex items-center gap-2">
          <span className="inline-block h-2 w-2 rounded-full bg-accent/80" />
          <span className="font-medium text-ink-soft">NOVA Desktop</span>
          <span className="text-ink-faint" aria-hidden="true">/</span>
          <span className="font-mono text-[11px]">C:\projects\nova</span>
        </div>
        <div className="flex items-center gap-2">
          <Badge tone="neutral" size="sm">R4 Preview</Badge>
          <div className="flex items-center gap-1.5 pl-1" aria-hidden="true">
            <span className="h-2.5 w-2.5 rounded-full border border-hairline-strong bg-well" />
            <span className="h-2.5 w-2.5 rounded-full border border-hairline-strong bg-well" />
            <span className="h-2.5 w-2.5 rounded-full border border-danger/40 bg-danger-soft" />
          </div>
        </div>
      </div>

      {/* Main 3-Column App Shell */}
      <div className="flex min-h-0 flex-1">
        {/* Left Sidebar (Z0 Canvas) */}
        <aside
          className="app-sidebar px-2.5 pb-2.5 pt-1"
          style={{ ['--kiki-sidebar-width' as string]: '220px' }}
        >
          <div className="flex items-center justify-between px-1.5 py-1.5">
            <Wordmark size="md" />
            <IconButton
              size="xs"
              variant="ghost"
              aria-label="收起侧栏"
              icon={<PanelLeftClose className="h-3.5 w-3.5" strokeWidth={1.75} />}
            />
          </div>

          <button
            type="button"
            data-new-session
            className="row-interactive mt-1 flex w-full items-center gap-2 px-2.5 py-1.5 text-[13px] font-medium text-ink"
          >
            <Plus className="h-4 w-4 text-accent" strokeWidth={1.75} />
            <span>新会话</span>
          </button>

          {/* 7+1 Sidebar Tools */}
          <div className="mt-2 space-y-0.5">
            {MOCK_SIDEBAR_TOOLS.map((tool) => {
              const Icon = TOOL_ICONS[tool.id];
              return (
                <div
                  key={tool.id}
                  className={`row-interactive flex items-center justify-between px-2.5 py-1 text-[12.5px] ${
                    tool.disabled ? 'text-ink-faint opacity-65' : 'text-ink-soft'
                  }`}
                >
                  <span className="flex items-center gap-2 truncate">
                    <Icon className="h-3.5 w-3.5 shrink-0 text-ink-faint" strokeWidth={1.75} />
                    <span className="truncate">{tool.label}</span>
                  </span>
                  {tool.disabled && (
                    <span className="rounded bg-well px-1 py-[1px] text-[9.5px] text-ink-faint">
                      规划中
                    </span>
                  )}
                </div>
              );
            })}
          </div>

          {/* Search Input */}
          <div className="mt-2.5 px-0.5">
            <Input
              size="sm"
              readOnly
              value=""
              placeholder="搜索会话  Ctrl K"
              leadingIcon={<Search className="h-3.5 w-3.5" strokeWidth={1.75} />}
              className="text-[12px]"
            />
          </div>

          {/* Needs You Attention Box */}
          <div
            data-session-attention
            className="mt-2.5 rounded-[9px] border border-attention/25 bg-attention-soft/75 p-2"
          >
            <div className="flex items-center justify-between">
              <span className="text-[11px] font-semibold text-accent-ink">需要你</span>
              <Badge tone="accent" size="sm" dot>1 项</Badge>
            </div>
            <p className="mt-1 truncate text-[12px] font-medium text-ink">
              NOVA 设计语言重构与 tokens 校验
            </p>
          </div>

          {/* Grouped Session List */}
          <div className="mt-2.5 min-h-0 flex-1 space-y-2 overflow-hidden">
            {(['今天', '昨天'] as const).map((group) => (
              <div key={group} className="space-y-0.5">
                <div className="px-2 text-[10.5px] font-semibold tracking-wide text-section-ink">
                  {group}
                </div>
                {MOCK_SESSIONS.filter((s) => s.group === group).map((item) => (
                  <div
                    key={item.id}
                    aria-current={item.selected ? 'page' : undefined}
                    className="row-interactive flex items-center gap-2 px-2 py-1.5"
                  >
                    <AgentAvatar
                      role={item.role}
                      variant={avatar}
                      size={20}
                      status={item.needsYou ? 'waiting' : 'idle'}
                    />
                    <div className="min-w-0 flex-1">
                      <div
                        className={`truncate text-[12px] ${
                          item.selected ? 'font-medium text-ink' : 'text-ink-soft'
                        }`}
                      >
                        {item.title}
                      </div>
                      <div className="text-[10px] text-ink-faint">{item.time}</div>
                    </div>
                  </div>
                ))}
              </div>
            ))}
          </div>

          {/* Sidebar Footer */}
          <div className="mt-auto flex items-center justify-between border-t border-hairline/70 px-1.5 pt-2">
            <button
              type="button"
              data-nav-settings
              className="row-interactive inline-flex items-center gap-2 px-2 py-1 text-[12.5px] text-ink-soft"
            >
              <Settings className="h-3.5 w-3.5" strokeWidth={1.75} />
              <span>设置</span>
            </button>
            <span className="font-mono text-[10.5px] text-ink-faint">stdio · ok</span>
          </div>
        </aside>

        {/* Center Stage + Right Console Rail */}
        <div className="app-stage min-w-0 flex-1">
          <div className="app-sheet">
            <div className="artifact-host flex min-h-0 flex-1">
              <div className="artifact-main flex min-h-0 flex-1">
                <div className="conversation-shell" data-phase="active">
                  <div className="conversation-row">
                    {/* Center Conversation Paper Sheet (Z1) */}
                    <div className="conversation-center">
                      {/* Header Band (Z3 Translucent Chrome) */}
                      <header
                        className={`conversation-header-band flex h-[52px] shrink-0 items-center justify-between px-4 ${
                          popover ? 'absolute inset-x-0 top-0 z-10' : ''
                        }`}
                      >
                        <div className="flex min-w-0 items-center gap-2.5">
                          <h1 className="truncate text-[13px] font-medium text-ink">
                            NOVA 设计语言重构与 tokens 校验
                          </h1>
                          <Badge tone="accent" size="sm" dot data-header-status="waiting">
                            等待你的回答
                          </Badge>
                          <span className="hidden items-center gap-1 truncate font-mono text-[11px] text-ink-faint xl:inline-flex">
                            <FolderOpen className="h-3 w-3 shrink-0" strokeWidth={1.75} />
                            C:\projects\nova
                          </span>
                        </div>
                        <div className="flex shrink-0 items-center gap-1.5">
                          <Badge tone="selected" size="sm" data-auto-approval-chip>
                            自动审批中
                          </Badge>
                          <IconButton
                            size="xs"
                            variant="ghost"
                            aria-label="文件改动历史"
                            icon={<FileText className="h-3.5 w-3.5" strokeWidth={1.75} />}
                          />
                          <IconButton
                            size="xs"
                            variant="ghost"
                            aria-label="切换右侧控制台"
                            icon={<PanelRightClose className="h-3.5 w-3.5" strokeWidth={1.75} />}
                          />
                        </div>
                      </header>

                      {/* Transcript Body */}
                      <main
                        className={`min-h-0 flex-1 overflow-hidden px-5 ${
                          popover ? 'pt-3' : 'pt-4'
                        } pb-3`}
                      >
                        <div className="mx-auto flex max-w-[var(--kiki-chat-content-width)] flex-col gap-3">
                          {/* User Message Bubble */}
                          <div className="nova-user-message flex">
                            <div className="nova-message-body rounded-[18px] bg-bubble-user px-4 py-2.5 text-[13.5px] leading-[1.55] text-ink">
                              请建立 NOVA 桌面端的统一设计语言：保持温润纸感底色与清亮活泼点缀，带出微立体与安全轻透层次，并为 R4 提供渲染对比预览。
                            </div>
                          </div>

                          {/* Process Collapse Card */}
                          <div className="nova-process rounded-xl border border-hairline bg-panel px-3.5 py-2.5 shadow-[var(--shadow-rim-top),var(--shadow-card)]">
                            <div className="flex items-center justify-between text-[12px]">
                              <div className="flex items-center gap-2 font-medium text-ink">
                                <ChevronDown className="h-3.5 w-3.5 text-ink-faint" strokeWidth={1.75} />
                                <span>执行过程 · 4 步已完成</span>
                              </div>
                              <span className="font-mono text-[11px] tabular-nums text-ink-faint">
                                1.8s
                              </span>
                            </div>
                            <div className="mt-2 grid grid-cols-2 gap-2 text-[11.5px]">
                              <div className="flex items-center gap-1.5 rounded-[7px] bg-well px-2.5 py-1 text-ink-soft shadow-[var(--shadow-well)]">
                                <Check className="h-3 w-3 shrink-0 text-success" strokeWidth={2} />
                                <span className="truncate font-mono">read tokens.css</span>
                              </div>
                              <div className="flex items-center gap-1.5 rounded-[7px] bg-well px-2.5 py-1 text-ink-soft shadow-[var(--shadow-well)]">
                                <Check className="h-3 w-3 shrink-0 text-success" strokeWidth={2} />
                                <span className="truncate font-mono">verify WCAG AA</span>
                              </div>
                            </div>
                          </div>

                          {/* Assistant Prose Turn with AgentAvatar */}
                          <div className="flex items-start gap-3">
                            <AgentAvatar
                              role="xiaomajiang"
                              variant={avatar}
                              size={32}
                              status="working"
                            />
                            <div className="nova-prose min-w-0 flex-1 text-[14px] leading-[1.55]">
                              <p className="m-0 text-ink">
                                已完成 <strong>Z0–Z4 微立体层次</strong> 与语义 Token 统一：
                              </p>
                              <ul className="my-1.5 space-y-1 pl-4 text-[13px] text-ink-soft">
                                <li>
                                  <strong>静态卡片与控件</strong>：顶部 <code>1px</code> 高光内边 + 暖色微阴影 + 内凹输入槽（零整屏模糊）。
                                </li>
                                <li>
                                  <strong>有界轻透浮层</strong>：仅应用于顶栏 <code>.conversation-header-band</code> 与弹出菜单。
                                </li>
                              </ul>
                              <div className="mt-2 rounded-[9px] border border-shell-hairline bg-shell px-3 py-2 font-mono text-[11.5px] text-shell-ink">
                                <span className="text-shell-success">✓</span> pnpm exec tsc --noEmit &amp;&amp; pnpm build → 0 errors (118 tests pass)
                              </div>
                            </div>
                          </div>

                          {/* Needs You Tray */}
                          <div
                            data-needs-you
                            className="rounded-xl border border-hairline bg-panel p-3 shadow-[var(--shadow-rim-top),var(--shadow-card)]"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <div className="flex items-center gap-2 text-[12.5px] font-semibold text-ink">
                                <AgentAvatar role="general" variant={avatar} size={22} status="waiting" />
                                <span>需要你的回答 · 主代理</span>
                              </div>
                              <Badge tone="warning" size="sm">等待处理</Badge>
                            </div>
                            <p className="mt-1.5 text-[12.5px] text-ink-soft">
                              请结合 R4 渲染对比，确认默认材质预设与内置 Agent 形象风格：
                            </p>
                            <div className="mt-2.5 flex flex-wrap items-center gap-2">
                              <Button
                                size="xs"
                                variant={selectedChoice === 'hybrid' ? 'primary' : 'secondary'}
                                onClick={() => setSelectedChoice('hybrid')}
                              >
                                采纳 hybrid + companion
                              </Button>
                              <Button
                                size="xs"
                                variant={selectedChoice === 'frosted' ? 'primary' : 'secondary'}
                                onClick={() => setSelectedChoice('frosted')}
                              >
                                切换 frosted 轻透
                              </Button>
                              <Button size="xs" variant="ghost">
                                暂缓决断
                              </Button>
                            </div>
                          </div>
                        </div>
                      </main>

                      {/* Composer Seat */}
                      <div className="relative shrink-0 px-5 pb-4 pt-1">
                        {popover && (
                          <div
                            className={`${POPOVER_SURFACE_CLASS} absolute bottom-[88px] left-12 z-20 w-[268px] p-2`}
                          >
                            <div className="px-2 py-1 text-[10.5px] font-semibold text-section-ink">
                              切换对话模型与推理深度
                            </div>
                            <div className="mt-1 space-y-1">
                              <div className="flex items-center justify-between rounded-[7px] bg-selected px-2.5 py-1.5 text-[12px] font-medium text-selected-ink">
                                <span>claude-sonnet-4</span>
                                <Badge tone="selected" size="sm">high</Badge>
                              </div>
                              <div className="flex items-center justify-between rounded-[7px] px-2.5 py-1.5 text-[12px] text-ink-soft">
                                <span>gpt-5.2-codex</span>
                                <span className="font-mono text-[10.5px] text-ink-faint">medium</span>
                              </div>
                            </div>
                          </div>
                        )}
                        <div
                          data-composer-card
                          className="composer-card mx-auto max-w-[var(--kiki-chat-content-width)] rounded-[18px] bg-panel px-4 py-2.5"
                        >
                          <div className="text-[13px] text-ink-faint">
                            描述目标、要求和预期结果…
                          </div>
                          <div className="mt-2.5 flex items-center justify-between">
                            <div className="flex items-center gap-2">
                              <IconButton
                                size="xs"
                                variant="ghost"
                                aria-label="直接图片输入"
                                icon={<ImagePlus className="h-3.5 w-3.5" strokeWidth={1.75} />}
                              />
                              <button
                                type="button"
                                className="inline-flex h-6 items-center gap-1.5 rounded-[7px] border border-hairline/80 bg-well px-2 text-[11.5px] font-medium text-ink shadow-[var(--shadow-well)]"
                              >
                                <EffortGauge level={3} />
                                <span className="font-mono">claude-sonnet-4</span>
                                <span className="text-ink-faint">high</span>
                                <ChevronDown className="h-3 w-3 text-ink-faint" strokeWidth={1.75} />
                              </button>
                              <span className="inline-flex items-center gap-1 text-[11px] text-ink-faint">
                                <Sparkles className="h-3 w-3 text-accent" strokeWidth={1.75} />
                                委派模式
                              </span>
                            </div>
                            <button
                              type="button"
                              aria-label="发送消息"
                              className="motion-press inline-flex h-7 w-7 items-center justify-center rounded-full bg-accent text-on-accent shadow-[var(--shadow-rim-top)]"
                            >
                              <ArrowRight className="h-3.5 w-3.5" strokeWidth={2} />
                            </button>
                          </div>
                        </div>
                      </div>
                    </div>

                    {/* Right Session Console Rail (Z2 Sheet) */}
                    <div className="app-rail-shell">
                      <aside
                        id="session-inspector"
                        className="app-rail"
                        style={{ ['--kiki-rail-width' as string]: '304px' }}
                      >
                        <div className="flex h-[52px] shrink-0 items-center justify-between border-b border-hairline px-3.5">
                          <span className="text-[13px] font-medium text-ink">会话控制台</span>
                          <Badge tone="neutral" size="sm">M1 基线</Badge>
                        </div>

                        {/* 4-tab bar */}
                        <div className="grid grid-cols-4 gap-1 border-b border-hairline px-2.5 py-2 text-center text-[11.5px]">
                          <span className="rounded-[6px] bg-selected py-1 font-medium text-selected-ink">
                            概览
                          </span>
                          <span className="rounded-[6px] py-1 text-ink-soft">子代理</span>
                          <span className="rounded-[6px] py-1 text-ink-soft">产物</span>
                          <span className="rounded-[6px] py-1 text-ink-soft">配置</span>
                        </div>

                        <div className="flex-1 space-y-3 overflow-hidden p-3">
                          {/* Session Token Usage */}
                          <div className="rounded-[10px] border border-hairline bg-paper p-3 shadow-[var(--shadow-rim-top),var(--shadow-card)]">
                            <div className="flex items-center justify-between">
                              <span className="text-[12px] font-semibold text-ink">会话 Token</span>
                              <span className="text-[10.5px] text-ink-faint">累计用量</span>
                            </div>
                            <div className="mt-2 grid grid-cols-2 gap-2 font-mono text-[11.5px] tabular-nums">
                              <div className="rounded-[7px] bg-well px-2.5 py-1.5 shadow-[var(--shadow-well)]">
                                <div className="text-[10px] font-sans text-ink-faint">输入（含缓存）</div>
                                <div className="mt-0.5 font-semibold text-ink">24,680</div>
                              </div>
                              <div className="rounded-[7px] bg-well px-2.5 py-1.5 shadow-[var(--shadow-well)]">
                                <div className="text-[10px] font-sans text-ink-faint">输出</div>
                                <div className="mt-0.5 font-semibold text-ink">4,920</div>
                              </div>
                              <div className="rounded-[7px] bg-well px-2.5 py-1.5 shadow-[var(--shadow-well)]">
                                <div className="text-[10px] font-sans text-ink-faint">缓存读取</div>
                                <div className="mt-0.5 font-semibold text-selected-ink">18,400</div>
                              </div>
                              <div className="rounded-[7px] bg-well px-2.5 py-1.5 shadow-[var(--shadow-well)]">
                                <div className="text-[10px] font-sans text-ink-faint">缓存命中率</div>
                                <div className="mt-0.5 font-semibold text-success">74.6%</div>
                              </div>
                            </div>
                          </div>

                          {/* Subagents */}
                          <div className="space-y-2">
                            <div className="flex items-center justify-between px-0.5">
                              <span className="text-[12px] font-semibold text-ink">自主委派</span>
                              <Badge tone="neutral" size="sm">3 项</Badge>
                            </div>
                            {MOCK_SUBAGENTS.map((sub) => (
                              <article
                                key={sub.id}
                                data-subagent={sub.id}
                                className="rounded-[10px] border border-hairline bg-paper p-2.5 shadow-[var(--shadow-rim-top),var(--shadow-card)]"
                              >
                                <div className="flex items-center gap-2">
                                  <AgentAvatar
                                    role={sub.role}
                                    variant={avatar}
                                    size={26}
                                    status={sub.status}
                                  />
                                  <div className="min-w-0 flex-1">
                                    <div className="flex items-center justify-between gap-1">
                                      <span className="truncate text-[12px] font-medium text-ink">
                                        {sub.name}
                                      </span>
                                      <span className="font-mono text-[10.5px] tabular-nums text-ink-faint">
                                        {sub.tokens}
                                      </span>
                                    </div>
                                    <p className="mt-0.5 truncate text-[11px] text-ink-soft">
                                      {sub.task}
                                    </p>
                                  </div>
                                </div>
                              </article>
                            ))}
                          </div>

                          {/* Artifacts & Session Attributes */}
                          <div className="rounded-[10px] border border-hairline bg-paper p-2.5 shadow-[var(--shadow-rim-top),var(--shadow-card)]">
                            <div className="text-[11.5px] font-semibold text-ink">交付文件与属性</div>
                            <div className="mt-1.5 space-y-1 text-[11px]">
                              <div className="flex items-center justify-between text-ink-soft">
                                <span>交付产物</span>
                                <span className="font-mono text-selected-ink">DESIGN_LANGUAGE.md</span>
                              </div>
                              <div className="flex items-center justify-between text-ink-soft">
                                <span>审批策略</span>
                                <span className="font-medium text-ink">智能审批</span>
                              </div>
                            </div>
                          </div>
                        </div>
                      </aside>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
