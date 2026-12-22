# 当前工具接口

本文维护工具协议、内建核心工具、可选插件工具及操作审批的现行契约。日常操作见 [运行手册](USAGE.md)，架构边界见 [架构契约](ARCHITECTURE.md)。

## 工具协议与进度通道

所有工具实现 `async execute(args, context) -> ToolResult`；工具不持有 Store 或 Runtime 可变状态，不充当对话控制器。

```python
async def execute(args, ctx):
    ctx.emit('开始执行')  # 同步、尽力展示；不要 await
    return ToolResult({'output': '...'}, success=True, effect='none')
```

- `context.run_id / call_id / tool_name` 由控制器绑定（`call_id` 为数据库内部 ID）。
- `context.emit(text) -> bool` 仅在所属事件循环线程同步调用；每调用限 200 条 / 每条 2000 字符 / 累计 32000 字符，不写 SQLite、不进模型上下文，观察者异常仅关闭进度出口而不影响工具结果。
- `Tool.output_limit` 自声明单工具预览上限；`Tool.concurrent_safe=True` 且无副作用、免审批的连续只读调用由控制器并发执行（上限 5）。
- `Tool.requires_approval` 声明写/执行类门禁；`Tool.requires_user_approval` / `user_approval_when(args)` 声明必须人工确认的权限扩展或高敏动作（`auto` 也不自动放行，`deny` 拒绝）。
- `ToolResult.success` 与 `effect`（`none` / `confirmed` / `unknown`）独立；出现未确认副作用（`unknown`）时停止批次余项并进入 `needs_review`（受管 `code_run` 超时且进程树已确认终止时允许模型继续恢复）。

## 原生基础工具与后台任务

- **文件读取与搜索**：无论是否启用 `code_run`，均注册原生 `list_files`、`file_read`、`search_text`（实际暴露仍受工具过滤/激活策略约束）。
  - `file_read`：1-based 按行读取（支持 UTF-8 / UTF-16 / GB18030，支持 `tail=true` 与 `next_read` / `next_start` 续读）。≤ 1 MB 文件返回完整字节 `sha256`、`total_lines` 与 `line_endings`（CRLF/LF/CR），并自动记录观测哈希；> 1 MB 至 ≤ 32 MiB 文件走流式只读模式（`read_only_large_file=true`、`sha256=null`，保持一致逻辑分行与 `line_endings` 统计，不可直接作为写回基准）。流式大文件读取为统计 `total_lines` 会扫描全文并强制单逻辑行上限 1,000,000 解码字符（不含行终止符）；即使只读前几行，若文件后部存在超长行也会拒绝，并通过 `code=file_too_large` 的结构化 `reason` 区分 `line_too_long`（`max_line_chars=1000000`）与 `file_size_limit`（`max_bytes=33554432`）。
  - `search_text`：支持 `output_mode="matches"|"files"|"counts"`（默认 `"matches"` 返回行片段；`"files"` 首命中即跳至下一文件仅返回文件列表；`"counts"` 返回各文件命中数并按密度降序）及可选 `whole_word=true`（施加 `[0-9A-Za-z_]` 标识符词边界断言，可与字面量或 `regex=true` 组合，避免短符号匹配混入子串噪音）；单次遍历受条目上限（25,000）、累计候选字节预算（64 MB）与 5 秒时限约束；跨目录遍历顺序依赖底层文件系统（不承诺跨目录有序）；主动策略排除（忽略目录、`.gitignore`、二进制文件、受限路径）仅计入 `skipped` 且不泄漏受限路径；已授权候选文件的编码失败（`unsupported_encoding`）、超大小上限（`file_too_large`）或读错误（`unreadable_files`）会显式记入 `reason` 并置 `truncated=true`。
- **只读代码图导航（可选 `--enable-codegraph` / `enable_codegraph_plugin`，延迟工具组 `workspace_extra`）**：
  - `code_navigate`：只读打开工作区 `.codegraph/codegraph.db`（Schema v16，`?mode=ro&immutable=1` + `PRAGMA trusted_schema=OFF`，存在 `-wal`/`-shm`/`-journal` 时报 `index_busy`）。支持 `operation="find"`（精确名称/限定名）、`"search"`（基于 `nodes_fts` BM25 与子串回退的名称/限定名/签名/文档注释检索）、`"callers"` / `"callees"`（直接调用边，同名多候选报 `ambiguous`）与 `"outline"`（配合 `path` 返回单文件符号大纲，自动排除 `file`/`import` 节点）。匹配项在索引具备相应字段时附带 `end_line`、单行有界 `signature`（≤ 200 字符）及调用行号（`callers` 返回调用方文件内 `call_lines`，`callees` 返回锚点文件内 `caller_lines`）。所有返回节点均逐文件核对磁盘当前字节 `sha256 == content_hash` 与工作区路径权限，过期或无权条目自动剔除并置 `partial=true`；结果仅作非穷尽导航候选，重构改名/删改签名前仍须用 `search_text` 核验。
- **文件写入（`--enable-file-writes`）**：
  - `file_write`：默认 `mode=create`（排他新建不覆盖，默认不创建父目录，传 `create_parents=true` 才按需创建）；`overwrite`/`append`/`prepend` 校验 `expected_hash`（省略时自动校验本会话最近观测哈希防盲覆）。所有 NOVA 进程间通过目标级跨进程锁串行提交；修改既有文件默认仅允许在支持原子捕获被替换版本的本地文件系统（Windows NTFS `ReplaceFileW`、Linux 原生 `renameat2(RENAME_EXCHANGE)`、macOS `renamex_np(RENAME_SWAP)`）上执行「原子交换 + 被替换版本核验与补偿」（注意：交换与回滚间存在微秒级中间态可见窗口，不等同于无中间态可见的版本条件提交）。若检测到外部并发改写则尝试原子换回并报 `concurrent_modification` 与 `effect=unknown`（返回 `displaced_sha256`/`displaced_bytes`，仅在实测读到目标当前内容时才返回 `current_sha256`/`current_bytes`）；被交换出的旧文件默认保留，仅在字节核验确认可安全丢弃时才删除，无法确认可安全丢弃的版本（含读取/回滚异常或第三写者）均保留并报告 `conflict_backup` 实际路径，绝不推进观测哈希；若在旧版已确认安全删除后的最终目标核验阶段失败，不保证存在旧版备份，应重新读取目标文件确认状态。在不支持原子捕获的文件系统（如 WSL DrvFs/9p、部分网络盘）上，默认 fail-closed 拒绝修改既有文件（`atomic_capture_unsupported`、`changed=false`、`effect=none`、原件不动），新建文件的排他路径不受影响（仅宿主显式启用弱覆盖模式时才允许降级并标记 `external_race_protection=false`）。创建失败若已建出父目录，返回 `changed=false`、`parents_created=true` 与 `effect=unknown`。
  - `file_patch`：默认精确替换唯一匹配片段（保留未改字节、BOM 与原换行，纯 CRLF 文件可无歧义自动适配 LF 补丁，零次或多次/重叠匹配拒绝并返回 `matches`）；支持显式批量 `edits=[...]` 与 `replace_all=true`（`replacements` 报告实际非重叠替换次数）。沿用与 `file_write` 相同的版本校验与并发提交保障。
- **宿主代码执行（默认启用，`--disable-code-run` 关闭）**：
  - `code_run`：前台 Python / PowerShell，默认 60 秒（可选 0.1–900 秒），支持 `credential_env` 注入已解锁凭据并跨分块脱敏；预览与进度流确定性剥离 ANSI 控制序列、折叠行内 `\r` 进度覆盖及连续重复行（触发时标 `terminal_filtered=true`，`output_archive` 保持脱敏后原始字节不变）；仅继承白名单环境变量；采用 fail-closed 启动门控（未尝试放行前失败报 `effect=none`，已尝试放行后通信异常保守报 `effect=unknown`）；Windows 使用 Job Object 终止并核验活跃进程归零、POSIX 使用独立进程组终止并核验，仅确认受管进程树清空时返回 `process_tree_terminated=true`（允许超时恢复）。**不是 OS 沙箱**。
- **托管后台进程（延迟工具组 `background`，随 `code_run` 挂载）**：
  - `bg_start`：启动开发服务器、watcher 或长时任务（严格并发上限 8 个，默认运行上限 600 秒、最高 3600 秒，沿用 `code_execution` 审批、白名单环境、凭据脱敏与进程树终止确认）。以成功返回 `job_id` 作为交付边界：未交付前被停止或取消将立即回收本次新建作业（若无法确认回收则保留可追踪记录并触发复核）。
  - `bg_status`：查看进程状态、退出码及增量 stdout/stderr 日志（支持 `wait_seconds` 最多 30 秒等待就绪或退出，单日志上限 2 MiB，遵守批次 `output_limit`；日志写/读失败时降级继续消费进程管道并显式标记 `log_incomplete` / `*_log_error`，不阻塞脚本执行）。
  - `bg_stop`：显式终止指定后台进程并确认进程树回收。已交付后台作业归属会话，可跨 run 存活，桌面端配置重载重建空闲 Controller 不会终止作业。根进程退出时自动回收受管后代；处理 `max_runtime` 超时时，若已可见根进程退出码，则按 `exited` 而非 `timed_out` 报告。主动 `bg_stop`、运行超时、删除会话、关闭代码执行能力或退出宿主时，终止并回收整个受管进程树（单次 CLI 运行随宿主退出回收）。
- **单题问答（内建 `ask_user` v2）**：参数为 `question`（≤ 10,000 字符）和可选 `candidates`（≤ 12 项唯一非空字符串，每项 ≤ 1000 字符）。**必须独占一次工具批次**，混合批次在派发前整批拒绝（`question_requires_own_batch`）。`question_opened` 结构化事件包含 `id`、`text`、`options`、`selection_mode`（`single`/`text`）、`allow_free_text`。回答不构成工具审批授权。
- **只读外部路径申请**：`request_read_access(path, reason)` 强制人工确认（`requires_user_approval=True`），仅授予当前会话的只读文件权限，不能解除 `protected_path` 或 `--deny-path`。

## 长期记忆与历史回查工具

- **长期记忆（主代理专用，`memory` 组）**：`memory_search`、`memory_get`、`memory_write(action=create|update|archive|restore)`。`memory_write` 独立于 `--enable-file-writes` 装配；`trusted`/`auto` 放行常规写操作，`archive` 经 `user_approval_when` 强制人工确认，`ask` 全部确认，`deny` 禁止；更新/归档校验 `expected_sha256` 乐观锁。详见 [个人记忆](MEMORY.md)。
- **隔离任务检查点（可选）**：`task_checkpoint(goal, acceptance, stage, verified, remaining, next, ledger?)` 仅保存当前任务阶段性认识，不裁剪历史、不发布长期记忆。
- **历史回查与归档续读**：`context_find`（SQLite FTS5 `history_fts` + 子串回退）、`context_page(record_id)`、`output_read(output_id, mode="page"|"matches", ...)`（支持 `regex` / `case_sensitive` 过滤及轻量行号偏移索引），启用 `code_run` 时另提供只读 SQLite URI `history_database`。

## 联网搜索、浏览器桥接与桌面 GUI

- **联网研究（默认启用，`web.research` 插件）**：`web_search`（核心）、`web_fetch`（核心，自动从直连升级至渲染抓取，超长正文自动归档）、`web_map`（延迟组 `web_extra`，仅在至少启用一个地图提供方时提供激活）。全部免审批只读，按 `<config-dir>/web_search.toml` 路由；账号冷却在搜索/抓取/地图间按配置目录作用域与凭据指纹统一结算隔离（不以明文密钥为键，换钥即失效）。`web_fetch` 在允许任意 `>=400` 响应回退前统一检视可判读正文，识别明确验证码/反爬门禁（不因冗长重复文本放行）与纯登录墙（按非表单独立正文、标题与重复度合判）并在直连终止（不转交第三方提取商）；无门禁证据的普通公共站错误码（如普通 403/429/502）与 JS 空壳仍按配置允许回退。
- **浏览器桥接（可选 `--enable-web`，延迟组 `browser`，子代理不继承）**：连接本机 Chromium 扩展（`nova-web-2` 协议，严格按会话隔离标签页与监控订阅；多标签未绑定会话时先列页或传 `switch_tab_id`，默认不劫持原生 `alert`/`confirm`/`prompt`，仅支持目标页显式一次性 `dialog(preset=true)` 并在消费/超时/导航/断连后失效）：
  - `web_scan`：免审批只读扫描，支持 `view="html"|"ax"|"text"`、`tabs_only`、`screenshot`/`full_page`；按统一 DOM 密码语义（`type=password`、`autocomplete` 含 `password`/`one-time-code`、`-webkit-text-security`）跨 HTML、AX（截断后代文本）与截图 PNG 内存区域统一脱敏，截图探测校验覆盖完整性，存在无法检视的可见入画 `sandbox`/跨域 iframe 或探测异常时 fail-closed 不附图并保留文字扫描。
  - `web_execute_js`：执行页面 JS、桥接命令或语义化 CDP 真实交互动作（`click`/`fill`/`type`/`press`/`scroll`/`monitor_*` 等）；所有语义动作在聚焦或派发前执行严格参数契约校验（`text` 必须为字符串，`clear`/`submit` 等标志位仅接受布尔值或缺省，`ref`/`selector`/完整有限 `x`/`y` 坐标三者最多提供一种，非法或冲突定位直接拒绝并报 `effect=none`，绝不静默退化到 `active_focus`；仅在完全未传定位参数时才允许 `active_focus`）；语义动作在派发前校验文档归属、命中归属与目标可编辑/可聚焦性（被遮挡、导航过期、不可检视 iframe、禁用/只读或无法无激活聚焦时中止并报 `effect=none`）；`fill`/`type`（含未传目标的复合输入，会在动作开始时解析并绑定当前真实焦点控件 `active_focus`，不可绑定/非编辑/不可检视 iframe 时派发前拒绝并报 `effect=none`；无编辑意图即 `clear=false` 且 `text=""` 时禁止 `submit=true`，需显式使用 `press(key="Enter")`）统一分阶段校验聚焦、全选/清空、写入与提交前的深层焦点归属及控件值一致性（`clear=true` 将 `Ctrl+A` 与 `Backspace` 拆步执行，删除前核对焦点与可观测全选范围，清空后对可校验控件核对已清空再写入），带目标的 `fill`/`type`/`press` 采用**非激活式聚焦**（不预发鼠标点击，避免按钮双击提交或复选框二次翻转）；值校验默认严格精确匹配（`type` 依据写入前真实值与选区 `[selectionStart, selectionEnd]` 构造唯一预期终值，无选区信息则标 `unverifiable`；原生 `number` 框按原始 `value` 严格比较；任意字符丢失、截断、位置错乱、正负号/小数点变化或大小写变更均判 `mismatch` 失败；仅保留全部请求字符且仅新增展示分隔符时标记诊断态 `formatted` 且 `value_matches=false`）；**自动提交 `submit=true` 收敛到唯一出口，仅当存在已执行的编辑意图、目标保持焦点且仍可编辑（未变禁用/只读）且 `value_match=exact` 与 `value_matches=true` 一致成立时才派发一次 `Enter`**（`formatted`/`mismatch`/`unverifiable` 或未知状态均在提交前止步并如实回报 `effect=unknown`、`dispatched_stages`、`requested_chars`/`actual_chars` 且不回显字段原文）；回执返回 `enter_dispatched`（并兼容保留 `submitted`），仅表示已派发 `Enter` 按键而非服务端业务成功，工具绝不因未观测到表单提交而自动补按；为保持真实浏览器事件与前端框架兼容（`isTrusted=true`），复合输入坚持使用原生 CDP 键盘与 `Input.insertText` 而不改用非可信 JS `value` 赋值，单次原生输入回调内部被页面脚本同步劫持焦点属于浏览器内核边界，工具在事后立即检测并中止提交、回报 `effect=unknown`。无目标单次 `press` 保留原生 `active_focus` 键盘语义；执行期报错报 `effect=unknown`；可选 `save_to_file` 在预览与派发前锁定文件存在态与 SHA-256 基线并复用条件写/排他新建（冲突报 `partial_failure`、明示切勿重放且不重放 JS）。归属 `browser_execute` 审批类（`trusted` 首次确认并支持本会话放行，`auto` 直接执行）；浏览器持用户登录态，**不受工作区隔离约束**。
- **宿主只读 GUI（可选 `--enable-gui`，延迟组 `gui`）**：Windows 提供 `gui_list_windows`、`gui_capture_window`、`gui_uia_snapshot` 与 `gui_ocr`，非 Windows 仅暴露图片/附件 `gui_ocr`。按标题查找命中多个窗口时返回 `ambiguous_window` 与候选 HWND 列表而非静默选首个；`backend="auto"` 仅使用窗口归属可信后端（`printwindow` → HWND 绑定 `wgc`），绝不静默退化到 `mss` 屏幕区域抓图（显式传 `backend="mss"` 时显式标记 `window_bound=false` 与 `capture_scope="screen_region"`）。

## 可选子代理工具

桌面端默认开启 `auto` 并跟随当前会话主模型；CLI 传入 `--subagent-mode auto`（及可选 `--subagent-model`）启用。默认首步暴露 `subagent_run`，首次派工后激活其余 3 个工具：

| 工具 | 参数与核心行为 |
|---|---|
| `subagent_run` | `task`、`role="research"\|"general"`、可选 `scenario`（预设场景，见 `subagent_scenarios.json`）、`mode="readonly"\|"writable"\|"execute"`、`background`（默认 `false` 前景等待；同轮多次调用并行）、`directory_context`、`work_attempt_id`、`task_card`；同调用重试幂等复用关系 |
| `subagent_send` | `delegation_id` + (`text` / `directory_context` / `envelope_id` 定向答复子问题)；支持运行中插话、动态扩目录与同轮结束后原上下文续聊 |
| `subagent_wait` | 等待后台子任务（`wait=true`）或查状态（`wait=false`）；支持 `view="output"\|"evidence"` 分页只读回取（含同父会话历史关系，终态 evidence 冻结至 `delegation_snapshots`） |
| `subagent_stop` | 取消并等待本轮指定子任务（含排队项）收拢，不回滚已发生副作用 |

- **能力与目录边界**：`research` 为只读本地文件 + 代码导航 + 联网检索；`general` 继承父任务文件写权限，在宿主显式开启执行时可用受控 `code_run`（沿用父审批护栏，非 OS 沙箱）。`directory_context` 支持指定子工作根、`access_paths`（最多 64 项，不得超越父权限）与 `results_dir`。子代理不可递归委派，也不注册项目管理或 `request_read_access`。
- **容量、检查点与收尾**：默认最多 32 个未结束关系，完成后释放槽位；只读 worker 默认每 50 步或 600 秒经 `subagent_progress` 上报进度。执行结束、结果邮件投递与可选项目结算彼此解耦，由宿主幂等补偿；父任务停止或退出时自动收拢全部子任务，重启不自动续跑。

## 操作审批契约

公开审批模式为 **`trusted`**（默认护栏放权）、**`auto`**（完全放权）与 **`ask`**（逐调用人工确认）；内部另保留 `deny` 供门禁与测试使用。旧会话/配置中的 `smart` 自动按 `trusted` 读取，不再依赖独立审批模型。

- **`trusted` 三层确定性护栏（`core/guardrail.py`，零额外 LLM 调用）**：
  1. **直接放行**：常规工作区文件读写、本地开发脚本、常规长期记忆写操作等。
  2. **硬红线逐次人工确认（不支持本会话免批）**：递归/破坏性删除、破坏性 Git、删库/系统破坏、联网下载执行、修改 `.ssh`/`.aws`/`.gnupg`/`.git/hooks`/私钥文件、凭据结合网络/外传风险，以及同 run 内用户显式拒绝后的后续副作用调用。
  3. **受控外部动作（支持本会话同类放行）**：登录态 `web_execute_js`（未命中硬红线保存路径）与固定 `credential_request`；单次显式拒绝会立即撤销当前会话全部临时放行许可。
- **人类可读审批卡与快照绑定**：`core/approval_display.py` 为 CLI 与桌面统一生成白话摘要、风险后果、关键事实及默认折叠的脚本/diff 详情。批准绑定当前内部 `call_id`、工具版本、参数与实时预览快照，批准后重新核对无变化才无 yield 进入派发意图事务；停止、纠偏、超时或重启均使批准失效。等待审批不扣减执行超时，受 `--question-timeout` 约束。

## 可选项目账本工具（默认关闭）

仅在显式开启项目能力（`--enable-projects` / `enable_projects`）且会话绑定项目时，为主代理注册核心账本工具 `project_status / plan / adjust / claim / settle / revise` 及可选审查与证据工具 `project_artifact / review_prepare / review / rework / refresh / worktree / validation`（子代理不注册；暂停/取消等项目控制属用户/CLI/桌面入口）。变更强制校验版本号，`project_settle` 与 `project_artifact` 强制校验领取回执中的 `attempt`；`project_settle(outcome="done")` 可直接结算并解锁依赖，不强制 Git 或独立审查。详见 [持久项目](projects.md)。
