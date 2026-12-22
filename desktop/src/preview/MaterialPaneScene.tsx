import { useState } from 'react';
import {
  AgentAvatar,
  Badge,
  Button,
  Card,
  Check,
  ChevronDown,
  Input,
  Notice,
  POPOVER_SURFACE_CLASS,
  SegmentedControl,
  Switch,
  Well,
  type AgentAvatarVariant,
} from '../components/ui';
import type { MaterialPreset } from '../theme';

export interface MaterialPaneSceneProps {
  material: MaterialPreset;
  avatar: AgentAvatarVariant;
}

export function MaterialPaneScene({ material, avatar }: MaterialPaneSceneProps) {
  const [segValue, setSegValue] = useState<'a' | 'b'>('a');
  const [toggleOn, setToggleOn] = useState(true);

  return (
    <div className="flex min-h-full w-full flex-col gap-3 bg-canvas p-3 text-ink select-none">
      {/* 1. Scrolled Transcript + Overlaid Translucent Header Band + Open Popover */}
      <div className="relative h-[348px] shrink-0 overflow-hidden rounded-[12px] border border-hairline bg-paper shadow-[var(--kiki-sheet-shadow)]">
        {/* Overlaid Z3 Header Band (sits directly OVER scrolled colorful elements) */}
        <header className="conversation-header-band absolute inset-x-0 top-0 z-10 flex h-[52px] items-center justify-between px-3.5">
          <div className="flex items-center gap-2">
            <span className="text-[12.5px] font-semibold text-ink">
              顶栏轻透层 · {material}
            </span>
            <Badge tone="selected" size="sm">Z3 Header</Badge>
          </div>
          <span className="font-mono text-[10.5px] text-ink-faint">sticky / overlay</span>
        </header>

        {/* High-Contrast Scrolled Content Passing Directly Behind Header Band */}
        <div className="space-y-2.5 px-3.5 pt-[18px] pb-3">
          {/* Row positioned right behind the 52px header band so translucency/blur is unmistakably visible */}
          <div className="flex items-center gap-2">
            <div className="rounded-[8px] bg-accent px-3 py-2 text-[12px] font-semibold text-on-accent">
              ACCENT BLOCK UNDER HEADER
            </div>
            <div className="flex-1 rounded-[8px] bg-shell px-3 py-2 font-mono text-[11.5px] text-shell-ink">
              <span className="text-shell-accent">const</span> blur = <span className="text-shell-info">&quot;Z3&quot;</span>;
            </div>
          </div>

          <div className="flex items-center justify-between rounded-[12px] bg-bubble-user px-3 py-2 text-[12px] text-ink">
            <span>用户气泡穿过顶栏下沿，验证背板透光与边缘锐度</span>
            <Badge tone="warning" size="sm">对比锚点</Badge>
          </div>

          {/* Colorful strip underneath the floating PopoverPanel */}
          <div className="relative pt-1">
            <div className="space-y-2 rounded-[10px] border border-hairline bg-well/80 p-2.5 shadow-[var(--shadow-well)]">
              <div className="flex flex-wrap items-center gap-1.5">
                <Badge tone="accent" size="md" dot>朱砂焦点</Badge>
                <Badge tone="selected" size="md" dot>晴空靛蓝</Badge>
                <Badge tone="success" size="md" dot>验证通过</Badge>
                <Badge tone="warning" size="md" dot>待决项</Badge>
              </div>
              <div className="flex items-center gap-2 rounded-[8px] bg-shell px-2.5 py-2 font-mono text-[11px] text-shell-ink">
                <span className="text-shell-success">●</span>
                <span>--surface-chrome-translucent / --backdrop-chrome-blur</span>
              </div>
              <div className="flex items-center gap-2">
                <AgentAvatar role="general" variant={avatar} size={28} status="done" />
                <AgentAvatar role="xiaomajiang" variant={avatar} size={28} status="working" />
                <AgentAvatar role="automation" variant={avatar} size={28} status="waiting" />
                <span className="text-[11.5px] text-ink-soft">底层彩色徽章与深色代码条</span>
              </div>
            </div>

            {/* Open Floating PopoverPanel Overlapping the Colorful Strip */}
            <div
              className={`${POPOVER_SURFACE_CLASS} absolute right-2 top-3 z-20 w-[238px] p-2.5`}
            >
              <div className="flex items-center justify-between border-b border-hairline pb-1.5">
                <span className="text-[11.5px] font-semibold text-ink">
                  浮层菜单 (Z3 Popover)
                </span>
                <ChevronDown className="h-3.5 w-3.5 text-ink-faint" strokeWidth={1.75} />
              </div>
              <div className="mt-1.5 space-y-1 text-[11.5px]">
                <div className="flex items-center justify-between rounded-[6px] bg-selected px-2 py-1 font-medium text-selected-ink">
                  <span>{material} 当前生效</span>
                  <Check className="h-3.5 w-3.5" strokeWidth={2} />
                </div>
                <div className="rounded-[6px] px-2 py-1 text-ink-soft">
                  背景透出度：{material === 'tactile' ? '0% (100% 实底)' : material === 'frosted' ? '16% (84% 磨砂)' : '8% (92% 平衡)'}
                </div>
                <div className="rounded-[6px] px-2 py-1 font-mono text-[10.5px] text-ink-faint">
                  blur: {material === 'tactile' ? 'none' : material === 'frosted' ? '10px' : '8px'}
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* 2. Z1 Recessed Wells vs Z2 Raised Specular Rim Showcase */}
      <Card elevation="raised" padding="md" className="flex-1 space-y-2.5">
        <div className="flex items-center justify-between">
          <span className="text-[12.5px] font-semibold text-ink">
            微立体高光与内凹槽 (Z1 / Z2)
          </span>
          <span className="font-mono text-[10.5px] text-ink-faint">
            rim-top + well
          </span>
        </div>

        <Well padding="sm" className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <SegmentedControl
              size="sm"
              ariaLabel="分段切换示例"
              choices={[
                { value: 'a', label: '立体凸起滑块' },
                { value: 'b', label: '内凹底槽' },
              ]}
              value={segValue}
              onChange={setSegValue}
            />
            <Switch
              size="sm"
              checked={toggleOn}
              onCheckedChange={setToggleOn}
              aria-label="立体开关"
            />
          </div>
          <Input
            size="sm"
            readOnly
            value="内凹输入槽 (--shadow-well)"
            className="text-[12px]"
          />
        </Well>

        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="primary">主操作按钮</Button>
          <Button size="sm" variant="secondary">次操作高光边</Button>
          <Button size="sm" variant="ghost">幽灵按钮</Button>
        </div>

        <Notice tone="info" title="R3 性能守则">
          静态卡片与正文区严禁 blur，仅 Z3 顶栏与浮层响应材质切换。
        </Notice>
      </Card>
    </div>
  );
}
