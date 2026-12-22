# 运行与核查手册

常用入口：[安装与配置](#安装与配置) · [持续聊天](#持续聊天) · [审批与文件边界](#审批模式与文件边界) · [工作区与项目约定](#工作区外部授权与项目约定) · [核查与恢复](#核查与恢复)。

专项说明：[模型与角色](MODELS.md) · [上下文与预算](CONTEXT.md) · [个人记忆](MEMORY.md) · [工具接口](TOOL_INTERFACE.md) · [持久项目](projects.md) · [开发验证](DEVELOPMENT.md)。

## 安装与配置

需要 Python 3.12+，在仓库根目录安装依赖：

```powershell
python -m pip install -e ".[oai]"          # 或 ".[oai,native,web]" 启用 Messages 原生与浏览器桥接
python -X utf8 -m nova --help
```

数据目录优先级为 `--data-dir` > `NOVA_DATA_DIR` > 仓库根未入库标记 `.nova-data-dir` > 默认安装目录 `data/`。旧 `--home PATH` 仍直接指向原状态目录（与 `--data-dir` 互斥）。

```text
<data-dir>/
├── config/          # channels.toml / models.toml / settings.toml；personas/ 角色库及功能配置
├── cache/models/    # 可重建的模型目录缓存
├── state/           # state.db、owner.lock、附件、state.db.l4 归档与 memory_index.db
├── memory/          # 跨工作区原子 TOML+Markdown 个人记忆（归档于 _archive/）
├── archive/sessions/# 可选 L3 会话冷归档包（*.bundle.json.gz，默认不自动迁出）
├── tasks/           # 默认独立任务工作区 task-<ID>/ 与项目辅助目录 <session_id>/（均含 working-files/、results/）
└── runtime/         # 执行器临时脚本，正常结束后回收
```

复制 [配置模板](../examples/config) 到 `<data-dir>/config/`，按 [配置说明](MODELS.md) 与 [凭证工具箱](credentials.md) 填写三文件（不提交真实凭证）：

| 文件 | 用途 |
|---|---|
| `channels.toml` | 渠道地址、超时与 `api_key`（支持 `credential://` 保险库引用） |
| `models.toml` | 模型档案、渠道、协议、窗口、输出上限与思考预设 |
| `settings.toml` | `[selection]`（`main`/`compaction`）、`[fallback]`、`[retention]` 存储治理策略、上下文档位及顶层运行默认值 |

离线校验与目录查询：

```powershell
python -X utf8 -m nova models validate --json
python -X utf8 -m nova channels list --json
python -X utf8 -m nova models list --json
python -X utf8 -m nova channels refresh <CHANNEL> --json
```

## 持续聊天

Windows 可直接运行仓库根 `nova.cmd`（省略子命令默认进入 `chat`，支持 `NOVA_PYTHON` 指定解释器）；跨平台统一使用：

```powershell
python -X utf8 -m nova chat --workspace D:\my-project
python -X utf8 -m nova chat --session SESSION_ID     # 恢复已有会话（沿用持久化工作区）
```

| 交互命令 | 含义 |
|---|---|
| 普通正文 | 空闲时发起新任务；运行中作为补充消息；待答时不自动猜作答案 |
| `/task TEXT` 或 `+task TEXT` | 显式排队下一个任务 |
| `/steer TEXT` | 显式纠偏当前运行（模型等待时中断，工具在途时在安全边界切换） |
| `/answer QID TEXT` / `/choose QID OID` | 自由回答或单选 `ask_user` 候选项（子代理问题用 `/subanswer`） |
| `/approve CALL_ID` / `/deny CALL_ID` | 处理待确认操作（含主任务与活动子任务） |
| `/status` / `/context` / `/request [latest\|STEP_ID]` | 查看执行与预算状态、实时上下文预览、逻辑请求快照 |
| `/compact [retry]` | 空闲时手动触发上下文整理 |
| `/details` / `/partial` | 展开本轮工具详情 / 查看上下文中断回执与便签 |
| `/pin [on\|off]` / `/trash` | 置顶或取消置顶当前会话（免于自动降级/驱逐） / 查看回收站会话（桌面端提供「设置 → 存储与清理」与侧栏「已置顶 / 回收站」） |
| `/stop` / `/continue` | 停止并暂停队列（不回滚）/ 续接最近未完成任务 |
| `/exit` / Ctrl+C | 结束前台并收尾，不转后台 |

以 `/` 开头的普通文本用 `//` 转义。过程展示支持可选单行 `<summary>摘要</summary>`（≤ 30 字），执行状态由后端 `execution_status` 独立提供。

## 审批模式与文件边界

公开审批模式为三档，与原生文件访问范围 `file_scope`（`workspace` / `trusted_paths` / `full`）正交组合：

- **护栏放权（`trusted`，桌面与 CLI 默认）**：零额外 LLM 延迟。常规文件读写、本地开发脚本与常规记忆写操作直接执行；高危红线（递归删除、破坏性 Git、删库/系统破坏、下载执行、修改 `.ssh`/`.aws`/`.git/hooks`/私钥、凭据外传，以及同 run 被拒后的后续副作用）逐次弹出人工确认；登录态 `web_execute_js` 与 `credential_request` 支持勾选「本会话同类放行」。
- **完全放权（`auto`）**：跳过普通工具审批；声明 `requires_user_approval` / `user_approval_when` 的动作（如 `request_read_access`、`memory_write(action="archive")`）仍强制人工确认。
- **逐次确认（`ask`）**：所有需审批的写入/执行工具均人工确认。
- 历史会话或旧配置中的 `smart` 自动按 `trusted` 读取；独立审批模型槽位已移除。单次显式拒绝会立即撤销本会话全部临时放行许可。

**人类可读审批卡**：CLI 与桌面统一展示白话摘要、影响后果与关键事实（目标路径、脚本用途、危险模式），原始脚本或 diff 默认折叠可按需展开。批准仅绑定当前调用的实时预览快照，停止、纠偏、超时或重启均失效。

> 审批与 `--deny-path` 是尽力而为的防误操作护栏，**不是操作系统沙箱**。`code_run` / `bg_start` 与浏览器脚本可访问宿主权限内的其他资源，仅在可信环境开启自动或护栏执行。

## 工作区、外部授权与项目约定

- **工作区绑定**：省略 `--workspace` 时自动创建独立任务目录 `<data-dir>/tasks/task-<ID>/`（`--scratch` 兼容保留）；`--workspace PATH` 绑定已有目录，辅助产物存于 `<data-dir>/tasks/<session_id>/`。工作区路径随会话持久化，恢复时不随 cwd 重绑；`keep-workspace --session ID --name NAME` 可原地标记保留。
- **存放约定**：`working-files/` 与 `results/` 作为目录提示传给模型，不做路径重定向；退出不自动删除任务文件。
- **外部授权**：`--read-path PATH` 与 `--write-path PATH`（可重复）按会话持久化授权外部文件或目录；运行中模型可通过 `request_read_access(path, reason)` 申请最小只读范围（强制人工确认）。凭证文件名、符号链接、状态目录与 `--deny-path` 始终拒绝。
- **项目约定（自动发现 + 显式绑定）**：
  - 未传 `--project-rules` 时，自动读取工作区根目录的 `NOVA.md` 或 `AGENTS.md`（优先 `NOVA.md`，上限 16 KiB / 4000 字符自由 Markdown，超长按行截断；可用 `--no-auto-project-rules` 关闭）。
  - 显式传入 `--project-rules FILE.md` 时优先按严格四栏项目卡校验（`## 项目概况` / `## 目录入口` / `## 验证方式` / `## 项目约束`，≤ 8 KiB / 2000 字符），随会话持久化。
  - 项目约定计入固定前缀，每轮开始重新读取、轮内冻结；仅作为背景资料，不授予工具权限，不要放入秘密。

## 工具能力、图片与联网

- **代码执行与文件写入**：`run/resume/chat` 默认开启 `code_run`（Python/PowerShell，关闭用 `--disable-code-run`）与延迟后台进程组 `bg_start`/`bg_status`/`bg_stop`；原生只读工具 `list_files`/`file_read`/`search_text` 始终装配。写入工具 `file_write`/`file_patch` 需显式传 `--enable-file-writes`。
- **预览字符配额**：批次默认 `12,000` 字符（`--tool-batch-chars`），按剩余调用均分并向后回收余额；单次默认 `file_read` 12,000（`--file-read-chars`）、`code_run` 8,000（`--code-run-chars`），超额自动经 `output_boundary` 归档并用 `output_read` 续读。
- **图片输入与读取**：模型 `vision = true` 时直接发送压缩后的图片像素（发送并获有效响应后次轮转为 `[image:<id>]` 索引）；`vision = false` 时自动降级为工作区受控路径索引而不阻断发送。模型可用 `read_image(path | artifact_id)` 读取或回看图片。
- **联网研究（默认启用）**：`web_search`、`web_fetch`、`web_map` 通过 `<config-dir>/web_search.toml` 或桌面设置配置多账号池与代理（默认跟随系统代理），免审批只读。
- **浏览器桥接（可选 `--enable-web`）**：挂载延迟组 `browser`（`web_scan`、`web_execute_js`），需安装 `.[web]` 并在 Chromium 开发者模式加载 `src/nova/tools/_web/extension`（`NOVA WebLink`，协议 `nova-web-2`），随后在扩展弹窗粘贴本机 `<data-dir>/state/web-bridge-18765.ws-secret` 配对令牌（桌面「设置 → 运行时能力」支持一键复制；如需避开端口冲突可设 `NOVA_WEB_BRIDGE_PORT` 并在扩展弹窗填写相同端口）。

## 子代理（CLI 与桌面）

桌面新会话默认开启 `auto` 并跟随会话主模型（可在设置或右侧栏切为关闭或覆盖模型）；CLI 用 `--subagent-mode auto`（可选 `--subagent-model`、`--subagent-host-execute`）启用：

- **两套固定底座**：`research`（默认，只读本地文件、代码导航与联网调研）与 `general`（继承父写权限，显式开启宿主执行时支持受控 `code_run`），并支持在 `<config-dir>/subagent_scenarios.json` 自定义预设场景。
- **交互与核查**：支持运行中插话、动态共享 `directory_context`、定向回答子问题、审批子调用、停止子任务与分页查阅 `view="output"|"evidence"`。助手报告与历史记录均须主任务核对实际文件后交付；重启只展示历史，不自动续跑。

## 可选能力（默认关闭）

以下扩展按需在 CLI 或桌面「设置 → 运行时能力」显式开启，默认不挂载工具或常驻服务：

| 能力 | 开启方式 | 说明 |
|---|---|---|
| 持久项目账本 | `--enable-projects` / `enable_projects` | 多任务规划、领取、结算与可选 Git 审查，见 [projects.md](projects.md) |
| 定时任务与 Reflect | 桌面 `enable_automation` | 时间触发、文件/脚本观察与提醒/自动执行；脚本为宿主权限，非沙箱 |
| 协作工作台 | 桌面 `enable_workbench` | AGY 主导、NOVA 可选助理，见 [WORKBENCH.md](WORKBENCH.md) |
| NovaLink 远程访问 | 桌面「设置 → 远程连接」（需 `.[novalink]`） | 经配对在浏览器远程查看桌面会话、审批与交付物，见 [desktop/README.md](../desktop/README.md) |
| 技能目录 | `--enable-skills`（`--skills-dir`）/ `enable_skills` | 不新增工具；工作区 `<workspace>/.nova/skills` 优先于全局目录。全局默认 `<temp-dir>/skills`（通常即 `<data-dir>/skills`），可用 `--skills-dir` 覆盖 |
| CodeGraph 代码导航 | `--enable-codegraph` / `enable_codegraph_plugin` | 只读 `code_navigate` 需要 Schema v16 索引；托管安装与项目索引维护支持 CodeGraph 1.x（≥ 1.6.0） |
| 文件检查点与会话分支 | 桌面会话面板开关 | 请求起止快照预览/恢复（限工作区普通文件）与从历史消息原地分支会话 |

## 一次性任务、输出恢复与桌面产物

```powershell
python -X utf8 -m nova run --workspace D:\my-project --prompt "检查并修复测试" --interactive
python -X utf8 -m nova resume --session SESSION_ID --input INPUT_ID --interactive
python -X utf8 -m nova cancel-input --session SESSION_ID --input INPUT_ID
```

- **单次输出上限恢复**：当模型回复因 `output_limit`（`length`/`max_output_tokens`/`max_tokens`）被截断丢弃（未派发工具）时，控制器自动注入一次性精简提示并重试 1 次（每 run 最多恢复 2 次，不扣步数预算）；连续超限再按失败结束。
- **桌面产物卡与预览**：桌面仅根据成功的 `report_task.artifacts` 显示交付卡（支持 HTML 独立沙箱预览、Markdown、图片与文本，单产物上限 4 MiB），不扫描整个工作区。
- **桌面后台断连**：后台进程异常断开时冻结发送/审批/回答入口并保留最后视图，不自动重连或重放；重启桌面后先核查消息与工具状态再手动继续。

## 核查与恢复

```powershell
python -X utf8 -m nova sessions --limit 20
python -X utf8 -m nova inspect
python -X utf8 -m nova recover
python -X utf8 -m nova resolve-review --session SESSION_ID --run RUN_ID --note "已核查实际效果"
```

- `sessions` / `inspect` / `request` 不调用模型、不重放任务。已有 `state.db` 时，它们以只读方式打开主库，无需获取 home 独占锁，可在任务运行中查询；主库不存在时仍需获取独占锁并初始化。主库只读不等于文件系统零写入。
- 异常中断后的未知副作用保守记为 `unknown`（run 标为 `needs_review`）；`resolve-review` 仅记录人工核查说明并解除提醒，不将 `unknown` 改为 `confirmed`，也不自动续跑。

## 关键运行默认值

| 参数 | CLI / TOML 键 | 默认值 | 说明 |
|---|---|---|---|
| 连接 / 读取超时 | `--timeout` / `--read-timeout` | `5s` / `600s` | 持续流式数据不触发总超时 |
| 整任务时限 / 步数上限 | `--run-timeout` / `--max-steps` | `0`（不限） / `180` | `0` 表示仅手动或单步边界控制 |
| 问答与审批等待 | `--question-timeout` | `300s` | 不计入执行预算 |
| 模型瞬态重试与恢复预算 | `--model-retries` / `--model-retry-timeout` | `3` / `1200s` | 完整重发冻结请求，不重放已执行工具 |
| 上下文触发水位 | `--context-trigger` / `context_trigger` | `80,000` token | 单一基准自动派生新鲜尾部目标（兼容旧 `--context-profile` / `--context-offset`），详见 [CONTEXT.md](CONTEXT.md) |
| 存储治理与回收策略 | `[retention]` (`warm_after_days` / `trash_retention_days` / `max_storage_mib` / `cold_archive_after_days`) | `30d` / `14d` / `2048 MiB` / `0` | 自动温数据骨架化、回收站硬清除保留期、受管存储水位上限与冷归档阈值（`0` 不自动迁出），详见 [MEMORY.md](MEMORY.md) |
