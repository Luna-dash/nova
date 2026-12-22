# NOVA Desktop

前端状态所有权、发送生命周期与后续拆分约束见 [ARCHITECTURE.md](ARCHITECTURE.md)；视觉 Token、排版与控件规范见 [DESIGN_LANGUAGE.md](../docs/DESIGN_LANGUAGE.md)。

基于 Kiki 桌面展示框架按减法移植与扩展：Tauri 2 + React 19 + Tailwind CSS 4（复用许可见 `LICENSE-KIKI`）。NOVA 业务状态在桥接边界适配，复用 Python 核心的 `Store`、`ExecutionHost`、`Controller`、配置与工具体系；同一个数据目录不能同时由 CLI 和桌面端排他占用。

## 运行与构建

需要 Python 3.12+（与 `pyproject.toml` 一致）及 NOVA 依赖、Node.js/pnpm、Rust；Windows 需要 WebView2、MSVC 和 Windows SDK。在本目录执行：

```powershell
pnpm install
pnpm desktop
```

纯浏览器前端热更新预览（不编译 Rust/Tauri；Vite 开发中间件按需拉起本机 `python -m nova.desktop --desktop-demo` 并使用隔离临时数据目录，可通过 `NOVA_DEV_LIVE=1`、`NOVA_DEV_DATA_DIR`、`NOVA_DEV_CONFIG_DIR` 覆盖）：

```powershell
pnpm dev
# 浏览器打开 http://127.0.0.1:1420（隔离设计对比页为 /design-preview.html）
# 或运行一键热预览链路冒烟检查（验握手/会话/模型/事件流）
pnpm smoke:dev
```

正式构建（内嵌前端资源，无需 Vite 服务）：

```powershell
pnpm tauri build --no-bundle
```

`src-tauri/target/release/nova-desktop.exe` 仍依赖 NOVA 源码与 Python 环境，不是捆绑解释器的独立安装包。移动可执行文件后请设置 `NOVA_ROOT`。

常用环境变量：
- `NOVA_ROOT`：NOVA 源码目录。
- `NOVA_PYTHON`：Python 可执行文件路径，默认 `python`。
- `NOVA_DATA_DIR`：原生宿主、字体协议、桌面错误日志与后端共用数据目录。优先取非空环境变量，其次读取源码根目录的 `.nova-data-dir` 文件（空白或读取失败会报错），否则使用源码根目录下的 `data/`。相对路径以源码根目录为准；更改后重启桌面应用。
- `NOVA_CONFIG_DIR`：显式传给后端的 `--config-dir`。浏览器开发桥优先取 `NOVA_DEV_CONFIG_DIR`，再取 `NOVA_CONFIG_DIR`；均未设置且使用临时数据目录时仍生成演示配置。
- `NOVA_DESKTOP_DEMO=1`：离线演示模式，不请求真实模型；须同时指定隔离的 `NOVA_DATA_DIR`。

## 通信底座与生命周期（`nova-bridge-2`）

- **协议契约**：采用 `nova-bridge-2` JSONL 信封（`v: 2`，`hello` / `req` / `cancel` / `shutdown` 与 `hello_ack` / `res` / `stream_chunk` / `stream_end` / `event` / `resync_required`），经 Tauri 命令 `bridge_hello` / `bridge_call` / `bridge_stream` / `bridge_cancel` 与统一事件通道 `nova-bridge-event` 通信（旧 `nova-desktop-1` 已退役）。TypeScript 契约由后端 Schema 自动生成并经 `DomainStore` 与 `BridgeTransport` 驱动游标增量同步。
- **同步与失联保护**：进入会话读取最近 120 条消息的有界快照，随后由事务后事件通知触发游标增量同步（辅以 5 秒兜底补查）；支持向前分页加载历史。同一会话读取串行，切换会话丢弃过期响应。后台进程异常断连时立即冻结发送/审批/回答入口并保留最后视图，不在原窗口自动重启或重放请求。
- **实时执行反馈**：主模型正文流（上限 32,000 字符）与工具 `context.emit(text)` 进度经内存 `live_revision`（约 250ms 节流）展示在过程区，不写 SQLite、不进模型上下文；重试替换旧片段，完成、停止或异常时清除。
- **关闭与桥接回收**：关闭主窗口时由原子门禁在后台线程执行单次清理并拒绝新请求，沿用 10 秒宽限期等待 Python 优雅收尾，超时后 `kill/wait` 兜底，完成后再退出宿主进程（不覆盖 OS 强杀后的外部孤儿进程）。

## 会话交互与控制

### 斜杠命令入口

在消息输入框输入 `/` 呼出命令候选菜单（按名称、中文说明或关键词筛选；↑/↓ 选择，Enter/Tab/点击补全，发送执行，Esc 关闭）。命令在前端本地类型化分发，不发给模型、不接收图片附件；发送以 `/` 开头的普通文本请用 `//` 转义：

| 命令 | 作用 |
|---|---|
| `/new` | 打开新会话输入页 |
| `/sessions` | 聚焦侧栏会话搜索 |
| `/status` | 打开当前会话控制台概览 |
| `/usage` | 打开用量统计看板 |
| `/memories` | 打开个人记忆管理页 |
| `/memory-tidy` | 在当前空闲会话发起交互式长期记忆整理 |
| `/compact` | 在当前空闲会话手动压缩并归档较早上下文 |
| `/rename <新名称>` | 修改当前会话名称 |
| `/stop` | 停止当前任务并暂停队列（不回滚已发生副作用） |

### 工作区、模型切换与分支恢复

- **工作区选择**：新建页提供“临时文件夹”（首次发送时创建 `<data-dir>/tasks/task-*`）与“选择本地文件夹”（系统目录选择器校验后即应用）双入口；会话创建后工作区路径持久化，续聊不随环境漂移。
- **主模型与思考档**：输入卡片集成 `ModelChip` / `EffortGauge` 单入口面板，支持从全局配置或常用池选择模型与声明的思考档位（原值保存进会话 `main_model_json`）；空闲会话切换模型将在下次发送时重建 `Controller`，运行中、有排队输入或待核查状态拒绝切换。
- **执行控制、问答与审批**：运行中支持排队新消息或立即纠偏（`steer`），停止后可显式放行排队任务。决策条集中展示 `ask_user` 单选/自由问答与人类可读审批卡；默认 `trusted` 护栏模式下，符合条件的受控外部调用支持勾选「本会话同类放行」（单次拒绝立即撤销全部临时放行）。
- **文件检查点与会话分支**：会话支持按需开启请求级文件检查点（预览差异、双向恢复工作区普通文件并向共享工作区会话同步失效提示，不撤销外部副作用），恢复前在「文件历史」中确认变更，恢复文件不回退对话。若要沿历史对话继续，使用用户消息上的「从此请求创建分支」。
- **交付产物与用户展示边界**：仅根据成功的 `report_task.artifacts` 渲染产物卡片（HTML 走独立 `nova-preview` 沙箱协议，单产物上限 4 MiB）。后台检查点、便签维护与事件序号不向聊天区暴露；正常完成静默收尾，仅在失败、中断或 `needs_review` 时渲染 `RecoveryPanel`。

### 图片附件

- 输入区支持选图、粘贴与拖拽（每条最多 8 张、单张 ≤ 20 MiB），草稿按会话内存隔离，发送失败保留重试，重启不恢复图片草稿。
- 本地文件图片保留源路径引用并校验 SHA-256 指纹（不复制入库，源文件变更或丢失时拒绝读取且不扩大同目录权限）；仅无源文件的剪贴板截图保存字节。模型开启布尔 `vision` 时直发压缩像素，关闭时仅传索引与受控路径。

## 左栏工具、项目面板与设置中心

左栏支持拖拽调宽（200–480px，可折叠为 56px 图标栏；窄窗低于 960px 自动转为互斥抽屉），右栏（240–520px）仅在进入具体会话后提供。会话顶部支持展开**项目进度面板**（创建/绑定同工作区持久项目、查看任务阻塞与验收并显式接续，详见 [projects.md](../docs/projects.md)）。

### 左栏工具导航

「更多工具」折叠状态保存在 `nova.sidebar.tools`；进入整窗工具页时自动隐藏会话右栏，返回后恢复会话与草稿：

- **协作工作台**（需开启 `enable_workbench`）：AGY（ACP）主导、NOVA 可选受控助理的双代理协作面板，详见 [WORKBENCH.md](../docs/WORKBENCH.md)。
- **定时任务**（需开启 `enable_automation`）：持久日程、条件观察与完成反馈（提醒模式或有界自动执行模式）。
- **记忆**：管理原子 TOML+Markdown 个人记忆，支持跨项目作用域/类型筛选、中文宽松搜索、置顶、复核有效期、归档恢复、二次确认物理删除、历史 Diff 单步撤销与一键协同整理，详见 [MEMORY.md](../docs/MEMORY.md)。
- **角色**：只读浏览内置与已导入角色库职责与说明。
- **用量**：汇总最近 500 次运行及全库累计供应商 Token 用量与缓存命中率，支持 7 天 / 30 天 / 全部 / 自定义区间与 2h / 日 / 周分桶图表（不估算金额）。
- **模型**：按「渠道 → 模型」可视化编辑、增删、配置常用池与用途路由（主对话/上下文整理/文本/图像），支持渠道明文密钥一键迁入保险库，后端校验后原子写回 TOML。
- **凭证工具箱**：管理 AES-256-GCM 加密服务卡片、字段历史版本回滚、加密备份导出、本地访问审计与 Windows 凭据管理器自动解锁，详见 [credentials.md](../docs/credentials.md)。
- **发现**：保留禁用占位入口，不伪装后端支持。

### 设置中心（左栏底部入口）

1. **外观与布局**：切换浅色/深色/跟随系统、选择布局、配色、材质与内置 Agent 形象。各项默认值见 [设计语言 §2.1](../docs/DESIGN_LANGUAGE.md)。
2. **字体与排版**：调节正文字号（默认 `13.5px`）、行距密度、框格重量与列宽边距，按需下载本地优化字体（与会话顶栏阅读排版同步）。
3. **权限与运行**：管理默认审批模式（`trusted` / `auto`）、文件范围（`workspace` / `trusted_paths` / `full`）、运行时能力开关、子代理默认模式/模型/预设场景，以及托管外部二进制扩展（如 CodeGraph 在线校验安装、离线导入、回滚与卸载）。
4. **联网与搜索**：配置 `web_search.toml` 搜索/抓取/地图多账号池、优先级顺序与网络代理。
5. **模型同步**：配置加密跨设备同步模型渠道、排序与用途路由。
6. **远程连接（NovaLink）**：在桌面实际使用的 Python 环境中，从仓库根目录执行 `python -m pip install -e ".[novalink]"`。启动真实模式桌面，点击「启用并前往网页配对」，在网页批准后桌面自动连接。通过 NovaLink 协议 v3 + Bridge v2 在网页或手机端远程查看会话、上传附件、预览产物、回复提问与处理审批（默认关闭，桌面不监听入站端口，节点凭据存于系统凭据管理器）。
