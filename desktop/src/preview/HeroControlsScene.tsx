import { useState } from 'react';
import {
  ArrowRight,
  Badge,
  Button,
  Card,
  Checkbox,
  ChevronDown,
  EmptyState,
  Folder,
  FolderOpen,
  IconButton,
  ImagePlus,
  Input,
  Notice,
  Plus,
  POPOVER_SURFACE_CLASS,
  Search,
  SegmentedControl,
  Select,
  Sparkles,
  Switch,
  Textarea,
  Well,
  X,
  type AgentAvatarVariant,
} from '../components/ui';
import { Wordmark } from '../components/layout/Wordmark';

export function HeroControlsScene({ avatar: _avatar }: { avatar: AgentAvatarVariant }) {
  const [workspaceMode, setWorkspaceMode] = useState<'temp' | 'local'>('local');
  const [segMode, setSegMode] = useState<'light' | 'dark' | 'system'>('light');
  const [checkedA, setCheckedA] = useState(true);
  const [checkedB, setCheckedB] = useState(false);
  const [switchA, setSwitchA] = useState(true);
  const [selectVal, setSelectVal] = useState('hybrid');

  return (
    <div className="grid min-h-full w-full grid-cols-1 gap-4 bg-canvas p-4 text-ink lg:grid-cols-12">
      {/* Left: Authentic /new Hero Stage */}
      <section className="relative col-span-1 flex min-h-0 flex-col justify-between overflow-hidden rounded-[12px] border border-hairline bg-paper p-6 shadow-[var(--kiki-sheet-shadow)] lg:col-span-6">
        {/* R3-Compliant Pure CSS Radial Ambient Glow (zero feGaussianBlur) */}
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0"
          style={{
            background:
              'radial-gradient(ellipse 75% 52% at 50% 38%, color-mix(in srgb, var(--color-accent) 9%, transparent), color-mix(in srgb, var(--color-amber-rule) 7%, transparent) 46%, transparent 74%)',
          }}
        />

        <div className="relative flex items-center justify-between">
          <Badge tone="neutral" size="sm">/new 新会话首页</Badge>
          <span className="font-mono text-[11px] text-ink-faint">HeroGlow · pure CSS radial</span>
        </div>

        <div className="relative mx-auto flex w-full max-w-[540px] flex-col items-center text-center">
          <Wordmark size="xl" />
          <p className="mt-3 text-[16px] font-medium text-ink">这次想完成什么？</p>

          {/* WorkspacePicker */}
          <div className="mt-5 flex flex-wrap items-center justify-center gap-2">
            <button
              type="button"
              onClick={() => setWorkspaceMode('temp')}
              className={`inline-flex h-8 items-center gap-1.5 rounded-full border px-3 text-[12.5px] transition-colors ${
                workspaceMode === 'temp'
                  ? 'border-selected-ink/60 bg-selected font-medium text-selected-ink shadow-[var(--shadow-rim-top)]'
                  : 'border-hairline bg-panel text-ink-soft shadow-[var(--shadow-rim-top)]'
              }`}
            >
              <Folder className="h-3.5 w-3.5" strokeWidth={1.75} />
              <span>临时工作区</span>
            </button>
            <button
              type="button"
              onClick={() => setWorkspaceMode('local')}
              className={`inline-flex h-8 items-center gap-1.5 rounded-full border px-3 text-[12.5px] transition-colors ${
                workspaceMode === 'local'
                  ? 'border-selected-ink/60 bg-selected font-medium text-selected-ink shadow-[var(--shadow-rim-top)]'
                  : 'border-hairline bg-panel text-ink-soft shadow-[var(--shadow-rim-top)]'
              }`}
            >
              <FolderOpen className="h-3.5 w-3.5" strokeWidth={1.75} />
              <span>C:\projects\nova</span>
              <ChevronDown className="h-3 w-3 opacity-70" strokeWidth={1.75} />
            </button>
          </div>

          {/* Hero Composer Card */}
          <div
            data-composer-card
            className="composer-card mt-4 w-full rounded-[18px] bg-panel p-4 text-left"
          >
            <div className="min-h-[54px] text-[13.5px] text-ink-faint">
              描述目标、要求和预期结果…
            </div>
            <div className="mt-3 flex items-center justify-between">
              <div className="flex items-center gap-2">
                <IconButton
                  size="xs"
                  variant="ghost"
                  aria-label="直接图片输入"
                  icon={<ImagePlus className="h-3.5 w-3.5" strokeWidth={1.75} />}
                />
                <span className="inline-flex h-6 items-center gap-1.5 rounded-[7px] border border-hairline bg-well px-2 font-mono text-[11px] text-ink shadow-[var(--shadow-well)]">
                  claude-sonnet-4 · high
                </span>
                <span className="inline-flex items-center gap-1 text-[11.5px] text-ink-faint">
                  <Sparkles className="h-3 w-3 text-accent" strokeWidth={1.75} />
                  委派模式
                </span>
              </div>
              <button
                type="button"
                aria-label="开始会话"
                className="inline-flex h-8 w-8 items-center justify-center rounded-full bg-accent text-on-accent shadow-[var(--shadow-rim-top)]"
              >
                <ArrowRight className="h-4 w-4" strokeWidth={2} />
              </button>
            </div>
          </div>

          <p className="mt-3 text-[12px] text-ink-faint">
            先选工作区，再描述目标；图片可直接粘贴或添加到消息中。
          </p>
        </div>

        {/* Starter Chips */}
        <div className="relative flex flex-wrap justify-center gap-2">
          <Badge tone="neutral" size="md">梳理架构依赖与测试基线</Badge>
          <Badge tone="neutral" size="md">审查安全边界与凭证配置</Badge>
          <Badge tone="accent" size="md">生成 R4 设计语言对比预览</Badge>
        </div>
      </section>

      {/* Right: Unified UI Primitives & DialogFrame / Popover Showcase */}
      <section className="col-span-1 flex min-h-0 min-w-0 flex-col gap-3 lg:col-span-6">
        {/* Buttons & Badges */}
        <Card elevation="raised" padding="md" className="space-y-2.5">
          <div className="flex items-center justify-between">
            <h2 className="text-[13px] font-semibold text-ink">
              共享控件原语（src/components/ui/）
            </h2>
            <span className="font-mono text-[10.5px] text-ink-faint">Button · IconButton · Badge</span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" variant="primary">主按钮 Primary</Button>
            <Button size="sm" variant="secondary">次按钮 Secondary</Button>
            <Button size="sm" variant="ghost">幽灵 Ghost</Button>
            <Button size="sm" variant="danger">描边警示 Danger</Button>
            <button type="button" className="btn btn-sm btn-danger">
              实心确认 .btn-danger
            </button>
            <IconButton
              size="xs"
              variant="secondary"
              aria-label="新增项"
              icon={<Plus className="h-3.5 w-3.5" strokeWidth={1.75} />}
            />
            <IconButton
              size="sm"
              variant="secondary"
              aria-label="搜索项"
              icon={<Search className="h-3.5 w-3.5" strokeWidth={1.75} />}
            />
            <IconButton
              size="md"
              variant="ghost"
              aria-label="关闭项"
              icon={<X className="h-4 w-4" strokeWidth={1.75} />}
            />
          </div>
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge tone="neutral" dot>neutral</Badge>
            <Badge tone="accent" dot>accent 需要你</Badge>
            <Badge tone="selected" dot>selected 选中</Badge>
            <Badge tone="success" dot>success 完成</Badge>
            <Badge tone="warning" dot>warning 提醒</Badge>
            <Badge tone="danger" dot>danger 异常</Badge>
          </div>
        </Card>

        {/* Form Inputs & Toggles */}
        <Card elevation="raised" padding="md" className="space-y-2.5">
          <div className="grid grid-cols-2 gap-2.5">
            <Input
              size="sm"
              readOnly
              value="C:\projects\nova"
              leadingIcon={<Search className="h-3.5 w-3.5" strokeWidth={1.75} />}
            />
            <Select
              size="sm"
              value={selectVal}
              onChange={(e) => setSelectVal(e.target.value)}
            >
              <option value="hybrid">hybrid（推荐平衡态）</option>
              <option value="tactile">tactile（纯实体微立体）</option>
              <option value="frosted">frosted（轻透浮层磨砂）</option>
            </Select>
          </div>
          <Textarea
            rows={2}
            readOnly
            value="统一采用 Z1/Z2 内凹槽（bg-well + --shadow-well）与 --color-selected-ink 键盘焦点环，杜绝原生灰色控件。"
            className="min-h-[54px] w-full resize-none text-[12px] leading-relaxed"
          />
          <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
            <SegmentedControl
              size="sm"
              ariaLabel="外观切换"
              choices={[
                { value: 'light', label: '浅色' },
                { value: 'dark', label: '深色' },
                { value: 'system', label: '跟随系统' },
              ]}
              value={segMode}
              onChange={setSegMode}
            />
            <div className="flex items-center gap-3">
              <Checkbox checked={checkedA} onChange={setCheckedA} label="已启用" />
              <Checkbox checked={checkedB} onChange={setCheckedB} label="仅本地" />
              <Switch
                size="sm"
                checked={switchA}
                onCheckedChange={setSwitchA}
                label="智能审批"
              />
            </div>
          </div>
        </Card>

        {/* Notice + EmptyState + DialogFrame / PopoverPreview */}
        <div className="grid min-h-0 flex-1 grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="flex flex-col gap-2.5">
            <Notice tone="info" title="规范校验提示">
              全部自定义按钮、选择框与复选框均已替换原生灰色控件。
            </Notice>
            <Notice tone="warning" title="待确认变更">
              不可逆删除操作请使用实心 <code>.btn-danger</code>。
            </Notice>
            <Well padding="sm" className="flex-1">
              <EmptyState
                compact
                title="暂无待处理产物"
                description="生成的文件与摘要会在此自动归档。"
              />
            </Well>
          </div>

          {/* Inline DialogFrame + PopoverSurface Representation */}
          <div className="relative flex flex-col justify-between rounded-[16px] border border-hairline bg-panel p-3.5 shadow-[var(--shadow-rim-top),var(--shadow-popover)]">
            <div>
              <div className="flex items-center justify-between border-b border-hairline pb-2">
                <span className="text-[13px] font-semibold text-ink">
                  DialogFrame 模态规范
                </span>
                <IconButton
                  size="xs"
                  variant="ghost"
                  aria-label="关闭弹窗示例"
                  icon={<X className="h-3.5 w-3.5" strokeWidth={1.75} />}
                />
              </div>
              <p className="mt-2 text-[12px] leading-relaxed text-ink-soft">
                支持 Portal 挂载、Tab 焦点环、Esc 优先关闭与背景防误触关闭。
              </p>
              <div className={`${POPOVER_SURFACE_CLASS} mt-2.5 p-2 text-[11px]`}>
                <div className="font-semibold text-ink">POPOVER_SURFACE_CLASS (Z3)</div>
                <div className="text-ink-faint">随 data-material 同步切换</div>
              </div>
            </div>
            <div className="mt-3 flex justify-end gap-2 border-t border-hairline pt-2.5">
              <Button size="xs" variant="secondary">取消</Button>
              <button type="button" className="btn btn-xs btn-danger">
                确认删除
              </button>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}
