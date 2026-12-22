# NOVA Desktop 设计语言与 UI 规范

本文档定义 NOVA 独立桌面端（Tauri 2 + Windows WebView2 + React 19 + Tailwind CSS v4）的统一设计语言、语义 Token、微立体与安全半透明层次、字体排版、布局结构、共享控件原语、图标系统、`[LOGO_SLOT]` 占位契约、内置 Agent 形象体系，以及轻量性能约束与本地隔离预览入口。

---

## 1. 设计方向（Design Direction）

- **视觉定位**：**温润纸感底色 × 清亮活泼暖点缀 × 微立体触感与克制轻透（Warm Editorial Craft & Tactile Studio）**。
- **核心原则**：
  1. **温润而非刺眼**：全界面以暖米纸色阶与暖黑/深烘褐暗色作为阅读基座，拒绝纯白（`#FFFFFF`）整屏强反差与死黑（`#000000`）底色。
  2. **微立体触感而非完全扁平**：用 `1px` 顶部高光内边（`--shadow-rim-top`）、暖色双层微阴影（`--shadow-card`）、实体内凹输入槽（`--shadow-well`）建立“凸起承接触发、凹槽承接输入”的实体文具触感。
3. **焦点清晰**：以 `accent` / `attention` 标识主操作与等待信号，以 `selected` 系列标识当前位置与聚焦态。颜色随主题变化，语义保持一致。
  4. **WebView2 轻量优先（R3）**：零重型外部前端运行时，零远程 CDN 字体/资源，严禁对大面积可滚动正文区施加 `backdrop-filter: blur()` 或实时 SVG 模糊滤镜。

---

## 2. 色彩体系与语义 Token（Color System & WCAG 2.1 AA）

### 2.1 `<html>` 根属性与本地持久化契约

主模式保存在 `nova-theme`，外观偏好保存在 `nova-appearance`。[theme.ts](../desktop/src/theme.ts) 将解析后的选项同步到 `document.documentElement.dataset`：

| `<html>` 属性 | 取值范围 | 默认值 | 用途 |
|---|---|---|---|
| `data-theme` | `'light' \| 'dark'` | 跟随 `localStorage['nova-theme']`（兼容 `nova-dark`）或系统 | 浅/深色主模式切换与 Tailwind `@custom-variant dark` |
| `data-layout` | `floating` / `dual-rail` / `classic` | `floating` | 窗口布局 |
| `data-palette` | `porcelain` / `botanical` / `jade` / `editorial` | `porcelain` | 浅色：晨光白瓷、青柠暖纸、暖玉翠青、经典暖纸 |
| `data-dark-tone` | `espresso` / `obsidian` / `inkstone` | `espresso` | 深色：暮光深焙、黑曜精工、砚石星海 |
| `data-surface` / `data-material` | `frosted` / `tactile` / `hybrid` / `crisp` | `frosted` | 材质，两项同步写入 |
| `data-button-style` | `ink` / `tinted` / `solid` | `ink` | 按钮风格 |
| `data-ambient` | `soft` / `vivid` / `off` | `soft` | 环境效果 |
| `data-avatar-style` | `'companion' \| 'geometric'`（预览页另含 `'seal'`） | `'companion'` | 主应用保留前两种内置 Agent 形象风格供设置切换 |

### 2.2 语义双焦点纪律

- **`accent` / `attention`**：分别标识主操作与“需要你”的等待状态。不要把强调色用作普通链接、运行中状态或装饰色块。
- **`selected` / `selected-ink`**：区分当前会话、导航项与活动分段的底色和文字色；焦点环使用对比度足够的前景色。
- **`info` / `success` / `warning` / `danger`**：严格绑定对应状态语义；**严禁**在 `.tsx` 中硬编码 Tailwind 原色类（如 `text-red-500`、`text-red-600`）或未定义幽灵 Token（M3/M4 重构须统一使用 `text-danger`、`border-hairline`、`bg-panel` 等正式语义 Token；`border-line`、`bg-surface` 仅作旧别名保留，禁止用于新代码）。

### 2.3 语义 Token 的选用与对比度验证

具体色值以 [tokens.css](../desktop/src/styles/tokens.css) 为准。各色板按层覆盖默认值，不在组件中复制十六进制色值。检查新配色时，应同时覆盖四套浅色和三套深色方案。

| 用途 | 前景 / 背景（省略 `--color-` 前缀） |
|---|---|
| 正文、标题 | `ink` / `canvas` 或 `paper` |
| 元信息、输入提示 | `ink-faint` / `canvas` 或 `well` |
| 实心主按钮、危险操作 | `on-accent` / `accent`，`on-danger` / `danger` |
| 选中项 | `selected-ink` / `selected` |
| 等待、提示、成功、警告、错误 | `attention`、`info`、`success`、`warning`、`danger` 分别搭配同名 `-soft` 背景 |

常规文本按 WCAG 2.1 AA 检查：将 sRGB 转换为线性相对亮度，要求 `(L亮 + 0.05) / (L暗 + 0.05) ≥ 4.5`。半透明表面应以合成后的实际背景复核，不能用基础色的对比度代替。终端与工具输出的深色区域使用 `--color-shell*` 专用 Token，不直接复用浅色主题的强调色或状态色。

---

## 3. 微立体海拔 Z0–Z4 与 WebView2 安全半透明规范

| 层级 | 名称 | 核心 Token / 类 | 物理隐喻与渲染规则 |
|---|---|---|---|
| **Z0** | 画布基底层 | `--color-canvas` | 窗口底托与左导航栏背景，无阴影，与主纸片保留 `8px`（`--kiki-stage-gap`）呼吸间隙 |
| **Z1** | 浮起纸片舞台 & 内凹槽 | `--color-paper` / `--kiki-sheet-shadow`、`--color-well` / `--shadow-well` | 主舞台以 `12px` 圆角（`--kiki-sheet-radius`）浮起；`.app-sheet` 在 Hero、Settings 与工具页直接承载 `--kiki-sheet-shadow`，在 Active 分栏对话中让位给各自成片的 `.conversation-center` 与 `.app-rail`（`style.css`）；输入域与分段器底槽通过 `inset` 内阴影向下凹陷 |
| **Z2** | 触感卡片与立体控件 | `--color-panel`、`--shadow-rim-top` + `--shadow-card` / `--shadow-card-hover` | 卡片、`Button`、`SegmentedControl` 选中滑块、`Switch` 滑钮具备顶部 `1px` 高光内边与暖色双层阴影；点击态 `.motion-press` 轻压 `1px` |
| **Z3** | 有界轻透顶栏与浮层 | `--surface-chrome-translucent`、`--backdrop-chrome-blur`、`--shadow-popover` | **仅限**会话顶栏 `.conversation-header-band` 与小尺寸浮层 `PopoverPanel` / `POPOVER_SURFACE_CLASS`（`SearchableSelect`、`WorkspacePicker`、`CommandMenu`） |
| **Z4** | 模态对话框 | `DialogFrame`、`ArtifactPanel` | 固定居中 `<dialog>` / Portal 层，高对比遮罩 + `--shadow-popover` 强分层 |

### WebView2 材质策略与无障碍降级

- **`frosted`（默认）**：顶栏与浮层使用半透明材质，`--backdrop-chrome-blur` 为 `blur(12px) saturate(1.14)`，不用于滚动正文。
- **`hybrid`**：降低透明度，使用 `88%` 面板底色与 `blur(8px) saturate(1.06)`。
- **`tactile` / `crisp`**：顶栏使用实色面板，`--backdrop-chrome-blur: none`；前者强调立体边框，后者采用简洁实底。
- **无障碍系统查询强制降级**：
  - `@media (prefers-reduced-transparency: reduce)`：强制 `--surface-chrome-translucent: var(--color-panel)` 与 `--backdrop-chrome-blur: none`。
  - `@media (prefers-reduced-motion: reduce)` 与 `:root[data-kiki-motion='reduce']`：将 `--kiki-motion-*` 折叠为 `0.01ms`，关闭 `.nova-avatar-ring-working` 等呼吸/脉冲动画，保留状态色区分。
  - `@media (forced-colors: active)`：阴影归零或转为 `1px solid CanvasText` / `Highlight` 边框，半透明背景改为系统 `Canvas`。

---

## 4. 字体排版、按需下载优化字体与会话密度系统（Typography & Stepless Density）

基础字体通过 `@fontsource*` 本地打包加载，零外网请求（遵循 `tauri.conf.json` CSP）；在此基础上，设置页「字体与排版」提供协调 NOVA 温润 UI 风格的**按需可下载优化字体库**（由 Python `nova.fonts` 下载并校验 WOFF2 切片缓存于 `data/fonts/`，在 Tauri 中通过只读 `nova-font://` 协议按需流式加载，不膨胀主安装包与空闲内存）：

- **`--font-sans`**（UI Chrome 与高容对话默认正文）：内置 `Instrument Sans Variable`，可选下载 `Plus Jakarta Sans`（温润几何人文）/ `DM Sans`（紧致高容）/ `Inter`（高锐度生产力）。
- **中文阅读优化（CJK）**：内置系统默认黑体（`Microsoft YaHei` / `PingFang SC`），可选下载切片优化版 `霞鹜文楷屏幕版（LXGW WenKai Screen）`、`思源黑体（Noto Sans SC）`、`思源宋体（Noto Serif SC）`。
- **`--font-display`**（Wordmark / Hero / H1–H4 与可选刊物衬线正文）：内置 `Newsreader Variable`，可选下载 `Literata`（数字长文书籍衬线）/ `Lora`。
- **`--font-mono`**（代码块、路径、Token/数值）：内置 `JetBrains Mono`，可选下载 `IBM Plex Mono` / `Fira Code`；均强制 `font-feature-settings: 'liga' 0, 'calt' 0` 关闭连字。数值看板、时间与表格统一启用 `font-variant-numeric: tabular-nums`。

### 会话内容密度与连续调节体系（`readingPreferences.ts`）

为兼顾高信息容纳性与舒适阅读节奏，默认会话基准字号为 **`13.5px`**，并可在「设置 → 字体与排版」及对话顶栏「阅读排版」中联动进行连续调节：

| 调节维度 | 范围与步长 | 默认值 | 联动受控 CSS 变量 |
|---|---|---|---|
| **会话字号** | `11.5px` – `18.0px`（step `0.25px`） | `13.5px` | `--nova-chat-font-size`，等比缩放正文、气泡、代码块（`0.9×`）、过程摘要（`0.93×`） |
| **内容密度** | `0%` – `100%`（step `1%`） | `35%` | 协同计算 `--nova-message-gap`（默认 `10px`）、`--nova-line-height`（`1.5`）、`--nova-paragraph-gap`（`5px`）、气泡/过程框/代码块内边距与圆角、活动行高 |
| **框格重量** | `0%` – `100%`（step `1%`） | `50%` | 连续调节 `--nova-frame-border-alpha`、`--nova-frame-rim-alpha`、`--nova-frame-shadow-alpha`（统一作用于用户气泡、执行过程卡与代码块） |
| **边距与列宽** | `0%` – `100%`（step `1%`） | `35%` | 联动调节 `--nova-chat-gutter-x/y` 与 `--kiki-chat-content-width`（`940px ↔ 680px`，默认 `848px`） |
| **精细间距微调** | 消息 `0–40px` / 行距 `1.2–2.2×` / 段落 `0–24px` | `10px / 1.5 / 5px` | 折叠收起于高级微调区，可独立覆盖 |

### 字号阶梯

| 角色 | 字号 / 行高 | 说明 |
|---|---|---|
| Hero Wordmark | `44px`（窄屏）/ `56px`（宽屏） | 首页唯一大视觉焦点 |
| 页面标题 H1 | `20px–26px` | 设置页与工具页主标题 |
| 会话正文 `.nova-prose` / 气泡 | 默认 `13.5px`（可调 `11.5–18px`）/ 默认行高 `1.5` | 受 `--nova-chat-font-size`、`--nova-line-height`、`--nova-paragraph-gap` 控制 |
| 常规 UI 文本 | `13px–14px` / `1.45–1.55` | 按钮、输入框、列表项、导航 |
| 次级元信息 | `11px–12px` | 时间戳、路径提示、辅助说明 |
| 徽章 / 状态胶囊 | `10.5px–11px` | `Badge`、快捷键提示 |

---

## 5. 布局骨架与响应式断点（Layout Skeleton & Breakpoints）

- **窗体与标题栏**：`WindowChrome` 提供 `32px` 顶部无边框拖拽条（`.nova-desktop-chrome`）；默认逻辑客户区 `1280×820`，最小支持 `720×480`。
- **三栏浮动纸片架构**：
  - 左侧导航栏 `.app-sidebar`：画布基座，宽 `200–480px`（默认 `264px`），折叠态为 `56px` 图标条。
  - 中央舞台 `.app-stage > .app-sheet`：在 Hero、Settings 与工具页由 `.app-sheet` 直接承载 Z1 纸片阴影，在 Active 分栏对话中转为透明容器并将 Z1 纸片阴影下放至 `.conversation-center` 与 `.app-rail`；对话阅读列宽上限 `760px`（`--kiki-chat-content-width`），工具页内容区最大 `1120px`。
  - 右侧控制台 `.app-rail`：宽 `240–520px`（`PaneLayout.tsx` 运行时夹紧范围 `240–520px`、默认 `344px`，`style.css` 变量回退 `300px`），首页自动隐藏。
- **间距与圆角基准**：`4px` 网格（`4 / 8 / 12 / 16 / 24 / 32px`）；圆角阶梯：`5–6px`（小控件/徽章）、`8px`（常规按钮/输入框/分段器）、`10px`（`Notice`/`Well`/`PopoverPanel`）、`12px`（`Card`/主纸片舞台）、`16px`（`DialogFrame`）。
- **核心断点**：
  - `max-width: 1023px`：右侧控制台与预览区切换为滑出覆盖层。
  - `max-width: 959px`：左侧导航栏切换为互斥固定抽屉。
  - `max-width: 639px`：抽屉与预览铺满全屏，工具页网格切换单栏堆叠。
  - `max-height: 700px` / `540px`：压缩 `--kiki-stage-gap` 至 `6px`、顶栏高度至 `44px/40px` 与输入区留白，不缩减正文字号。

---

## 6. 统一控件原语库（Unified Controls Catalog — `src/components/ui/`）

所有组件导出自 `desktop/src/components/ui/index.ts`，基于 React 19（直接接收 `ref` prop）与语义 Token 构建：

| 原语组件 | 变体 / 关键属性 | 设计与无障碍约束 |
|---|---|---|
| `Button` / `IconButton` | `variant`: `'primary' \| 'secondary' \| 'ghost' \| 'danger'`；`size`: `'xs' \| 'sm' \| 'md'`；`loading` | `IconButton` 强制要求 `'aria-label'`；`Button variant="danger"` 为浅底细边警示按钮（适用于工具条/行内危险操作），而 `@layer components` 的 `.btn-danger` 为实心填充（`bg-danger text-on-danger`，适用于不可逆确认弹窗）；同步提供 `.btn`、`.btn-primary`、`.btn-secondary`、`.btn-ghost`、`.btn-icon`（`.btn-icon` 不设 `position` 以兼容绝对定位工具按钮）；`Button` 会自动跳过与调用方冲突的默认字号/高度/水平内边距工具类，确保 Tailwind v4 覆盖生效 |
| `Input` / `Textarea` / `Select` | `size`: `'sm' \| 'md'`；`invalid`；`leadingIcon`、`trailingSlot` | 统一采用 Z1/Z2 内凹槽（`bg-well` + `--shadow-well`）、`placeholder:text-ink-faint`（确保浅/深色下占位符对比度 `>= 4.5:1`）与 `selected-ink` 聚焦环；`Select` 保留原生 `<select>` 键盘语义并替换为统一 `ChevronDown` 图标；`Select` 与带 `leadingIcon`/`trailingSlot` 的 `Input` 会将 `className` 中的布局尺寸类（`w-*`、`min-w-*`、`max-w-*`、`flex*`、`grow*`、`shrink*`、`basis*`）转发至外层容器（亦支持 `wrapperClassName`）；`Input`/`Textarea`/`Select` 均按需省略冲突的默认字号/高度/水平内边距/默认文字色（`Select` 默认保留 `pr-7` 以防图标遮挡，除非显式传入 `pr-*`）以确保调用方 Tailwind v4 覆盖生效 |
| `Checkbox` / `Switch` / `SegmentedControl` | `Checkbox` 保留 `sr-only` 原生 `<input>`；`Switch` 为 `role="switch"`；`SegmentedControl` 兼容 `SettingsSegmented` 参数 | 严禁浏览器默认灰底原生复选框；`Switch` 自动关联 `aria-labelledby`/`aria-describedby` 与可点击 `<label htmlFor>`；`SegmentedControl` 以 `bg-well` 承托 `bg-panel` 凸起滑块 |
| `Card` / `Well` / `Badge` / `Notice` / `EmptyState` | `Card` 支持 `flat \| raised \| interactive`；`Badge` 支持 6 语义色；`Notice` 自动映射 `status`/`alert` | 严禁组件内出现硬编码色值或 `text-red-*` |
| `DialogFrame` / `PopoverPanel` | Portal 挂载、Tab 焦点环、Esc 优先关闭、焦点自动回退触发器 | 导出共享 `POPOVER_SURFACE_CLASS`（绑定 `--surface-chrome-translucent` 与 `--backdrop-chrome-blur`）；当存在 `[aria-modal="true"]` 模态对话框时，`PopoverPanel` 自动让出 `Escape` 优先权 |

---

## 7. 统一图标规范（`lucide-react` Icon System）

全部界面图标统一从 `desktop/src/components/ui/icons.ts` 导入（`lucide-react@0.468.0`），标准线宽 `ICON_STROKE_WIDTH = 1.75`，尺寸阶梯 `12px (xs) / 14px (sm) / 16px (md) / 20px (lg)`。

### 7.1 侧栏与工具页唯一语义映射（`ToolIconName`）

彻底消除此前 `SidebarTools` 与 `ToolPage` 存在的 `Puzzle` 三重碰撞及图标不一致问题：

| `ToolIconName` | 对应功能区 | 唯一规范图标（`lucide-react`） |
|---|---|---|
| `workbench` | 协作工作台 | `Blocks` |
| `cron` | 定时与 Reflect | `Clock3` |
| `memories` | 个人记忆 | `Brain` |
| `personas` | 角色库 | `Users` |
| `usage` | 用量看板 | `Gauge` |
| `capabilities` | 模型配置 | `SlidersHorizontal` |
| `credentials` | 凭证工具箱 | `ShieldCheck` |
| `discover` | 发现（占位） | `Compass` |

### 7.2 字符图标禁令

交互控件中**严禁**使用 Unicode 字符（`▾`、`▸`、`×`、`＋`）充当操作图标，统一使用 `ChevronDown`、`ChevronRight`、`X`、`Plus`。

---

## 8. `[LOGO_SLOT]` 品牌占位契约（Project Logo Slot Contract）

依据 R1“项目 Logo 将由用户后续自行设计”，`desktop/src/components/Wordmark.tsx` 显式保留 `[LOGO_SLOT]` 占位容器，不擅自创作最终品牌图形：

- **DOM 契约**：`data-logo-slot="true"`、`data-logo-state="placeholder | custom"`；支持可选 `logoSlot?: ReactNode`（注入用户自定义 SVG/图片）与 `showLogoSlot?: boolean`（默认 `true`）。
- **尺寸与安全留白**：
  - `md`（侧栏）：`20×20px` 槽位，右侧间距 `8px`，圆角 `6px`。
  - `lg`（展示）：`28×28px` 槽位，右侧间距 `10px`，圆角 `8px`。
  - `xl`（首页 Hero）：`36×36px`（窄屏 `30×30px`）槽位，右侧间距 `12px`，圆角 `10px`。
- **兼容保留**：完整保留 `size`、`echo`、`aria-label="NOVA"`、`.kiki-wordmark-echo[data-echo]`、`.kiki-wordmark-dot` 脉动/点头动效与 `KikiMark` 导出；用户传入自定义图形时需通过 `currentColor` 或语义变量适配浅/深色主题。

---

## 9. 内置 Agent 视觉形象体系（Built-in Agent Avatars — `<AgentAvatar>`）

`desktop/src/components/ui/AgentAvatar.tsx` 为 NOVA 的 6 个内置角色及自定义角色回退提供纯内联 SVG 形象（单图标序列化体积 `< 2KB`，零 SVG 滤镜，自动跟随语义 CSS 变量切换明暗与色板）：

| `role` | 角色名称 | 来源归属 | 语义强调色 | 印章字符 |
|---|---|---|---|---|
| `general` | 全能助手 | `personas.py` 默认内置角色 | `--color-accent` | `全` |
| `xiaomajiang` | 小码酱 | `persona_data/xiaomajiang.toml`（红队/安全/全栈） | `--color-selected-ink` | `码` |
| `subagent` | 子代理 | `Subagents.tsx` 委派子任务 | `--color-usage-input` | `子` |
| `workbench` | 协作工作台 | `WorkbenchPanel.tsx`（AGY + NOVA） | `--color-usage-output` | `协` |
| `automation` | 定时与 Reflect | `AutomationPanel.tsx` | `--color-amber-ink` | `时` |
| `memory_curator` | 记忆整理 | 个人记忆图标与角色徽章 | `--color-success` | `忆` |
| `custom` | 自定义角色 | 用户自定义 TOML 角色通用回退 | `--color-ink-soft` | `角` |

- **三套 R4 候选视觉风格（`variant`）**：
  1. `geometric`（V1 微立体几何徽章）：方圆徽章底托 + 顶部 1px 高光边 + 清晰双色几何图腾。
  2. `companion`（V2 清亮萌趣伙伴）：圆润暖意小精灵/猫耳极客等拟人化简笔形象，亲和活泼。
  3. `seal`（V3 活字印章徽记）：双框印章边框 + `10%` 浅底 + AA 达标印字墨色（`sealInkVar`：`--color-accent-ink` / `--color-selected-ink` / `--color-info` / `--color-amber-ink` / `--color-success` / `--color-ink-soft`）+ `Newsreader`/宋楷体中文单字印记 + 角落朱点。
- **状态光环（`status`）**：支持 `'idle' | 'working' | 'waiting' | 'done' | 'error'`，外圈圆角随 `variant` 贴合（`geometric` `10px`、`seal` `8px`、`companion` `full`）；`working` 态使用 `.nova-avatar-ring-working` 轻柔呼吸，并在 `prefers-reduced-motion: reduce` / `[data-kiki-motion='reduce']` 下自动静止。

---

## 10. 性能守则与隔离预览入口

### 10.1 R3 轻量与安全红线

1. **禁止大面积模糊**：`.conversation-body`、`.app-sidebar`、`.app-rail`、`.tool-page-scroll` 及消息气泡严禁使用 `backdrop-filter: blur()`。
2. **禁止页面直接引用远程字体与 CDN 资源**：基础字体和静态资源随包提供，可选优化字体下载后从本地加载。
3. **禁止每帧布局抖动动画**：动效仅限合成层属性（`opacity`、`transform`），严禁 `feGaussianBlur` 或持续阴影重绘。
4. **隔离预览产物**：对比预览页（`design-preview.html` + `src/preview/*`）为独立 Vite 多入口，不增加主应用 `index.html` 与运行态内存开销。

### 10.2 本地隔离预览页（`design-preview.html`）

在 `desktop/` 目录安装依赖后执行 `pnpm dev`，打开 [工作区预览](http://127.0.0.1:1420/design-preview.html?scene=workspace)。设置页「外观与布局」的正式选项见 §2.1；预览页另提供对比场景，不代表所有组合都有设置入口。

- `scene`：`workspace`、`workspace-pane`、`material-pane`、`palette-compare`、`material-compare`、`avatar-compare`、`dark-compare`、`hero-controls`。
- `theme=light|dark`；`palette`、`darkTone`、`material`、`avatar` 对应 §2.1 的色板、深色基调、材质与形象。旧链接的 `sunlit` / `sage` 分别映射到 `jade` / `botanical`。
- `chrome=0` 隐藏预览工具栏，`popover=1` 展示浮层，`motion=reduce` 减少动效。

**默认生产构建不包含预览页**。需要检查静态产物时，在 `desktop/` 运行以下 PowerShell 命令；构建成功后访问 `http://127.0.0.1:4173/design-preview.html`。发布前重新执行普通的 `pnpm build`。

```powershell
cmd /c "set NOVA_INCLUDE_PREVIEW=1&& pnpm build"
if ($LASTEXITCODE -eq 0) { pnpm exec vite preview --host 127.0.0.1 --port 4173 --strictPort }
```
