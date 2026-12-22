# 当前架构与执行契约

本页只描述当前实现的所有权与关键不变量。操作、字段与参数分别由 [运行手册](USAGE.md)、[工具接口](TOOL_INTERFACE.md)、[模型配置](MODELS.md)、[上下文](CONTEXT.md) 和 [持久项目](projects.md) 维护，不重复记录阶段、测试计数或提交状态。

## 结构与所有权

- `core/controller.py` 独占单控制循环与运行状态；单步请求装配/恢复（`core/step_runner.py`）与工具批次派发/问答（`core/tool_batch.py`）为纯协作者模块，不另起调度循环；`runtime.py` 负责装配。
- `core/types.py` 定义请求、完整回复、工具调用、结果和上下文。模型不得直接派发工具；工具不持有 Store 或 Runtime 可变状态。
- `store/` 持久化输入、运行、原始消息、调用事实与审计；同一 home 由 `HomeLock` 排他打开，Store 由所属事件循环单写者持有。
- `model/` 负责协议、思考参数、故障归一化与计量投影；`tools/registry.py` 负责注册与参数校验，`tools/workspace.py` 负责文件访问边界。
- `execution.ExecutionHost` 统一前台 Controller、每会话 drain Task 与资源释放，供桌面、交互 CLI 与单次 CLI 共用。
- `tools/web_research/` 提供默认免审批的 `web_search`/`web_fetch`/`web_map`；`tools/web.py` 与 `tools/_web/` 提供可选浏览器桥接（`web_scan`/`web_execute_js`）；`tools/background.py` 提供随 `code_run` 挂载的延迟后台进程工具组（`bg_start`/`bg_status`/`bg_stop`）；核心与延迟工具组暴露统一由 `tools/activation.py` 管理。

## 输入、执行与恢复

- 接纳输入、领取输入、运行结束相互独立。`run` 可接纳新任务，`resume` 只领取指定 queued 输入，`cancel-input` 只取消未领取输入；非零退出不必然表示未接纳。
- 派发顺序固定为：保存完整模型回复与调用计划 → 校验与准入 → 保存派发意图 → 执行 → 保存结果。存储失败必须停止后续派发；协议破损不派发部分回复，单调用参数错误仅拒绝该项。连续只读、无副作用且 `concurrent_safe=True` 的工具调用可按上限 5 并发执行，其余串行。
- 单次回复触及 `output_limit` 且未派发工具时，控制器执行最多 1 次有界自动恢复（每 run 最多 2 次，附一次性精简提示，不扣减步数预算）；格式泄漏（DSML）与上下文超窗各有独立有界恢复路径。
- `steer` 在模型等待时中断旧请求，在工具在途时等待安全边界并跳过旧批次余项；`stop` 停止新派发并暂停队列，不是回滚。恢复不重放旧调用、不恢复旧审批；可能产生副作用但未确认的调用保守记为 `unknown` 并进入核查。`resolve-review` 仅保存人工说明并解除提醒，不将 `unknown` 改成 `confirmed`。
- 桌面后台断连冻结业务入口、停止同步并保留非实时视图，不在原窗口自动重启或补发输入；重开后沿用持久化恢复。

## 工作区、项目约定与权限

- 工作区路径在会话建立时解析并持久化，恢复不随 cwd 重绑。未显式指定 `--project-rules` 时自动发现工作区根目录 `NOVA.md` / `AGENTS.md`（上限 16 KiB / 4000 字符，可用 `--no-auto-project-rules` 关闭）；显式 `--project-rules` 优先并走严格四栏卡校验。项目约定仅作背景资料，不授予权限。
- 文件工具检查工作区、会话授权、`file_scope`、显式 deny、符号链接与受保护位置；正式记忆写入走独立工具路径。`code_run` / `bg_start` 是任意宿主执行，**不是 OS 沙箱**。
- `ApprovalPolicy`（`trusted` / `auto` / `ask` / `deny`）是可注入宿主安全策略，其中默认 `trusted` 走零 LLM 的三层确定性护栏（`core/guardrail.py`）；`core/approval_display.py` 生成人类可读审批卡，`approvals.ApprovalFacade` 统一向 CLI 与桌面提供快照和提交入口，最终授权仍由 Controller 在派发前按实时预览快照复核。批准不持久化，停止/纠偏/超时/重启即失效。

## 委派、子代理与可选项目账本

- `DelegationTools → DelegationService → DelegationHost → Controller` 复用既有运行器和 Store，公开 `research`（只读）与 `general`（可写 / 受控 `execute`）两套底座及 `subagent_scenarios.json` 预设场景。子代理继承父权限边界，不递归委派，也不注册项目管理工具。
- 关系、冻结模型/策略、尝试与邮箱回执持久化；父子消息仅在安全边界投递。消息、助手报告与历史结果均为待核验数据；父结束后不自动唤醒，重启不自动续跑。
- 持久项目账本默认关闭（`--enable-projects` / `enable_projects` 启用），是绑定工作区的显式 SQLite 协调账本，不充当第二调度器；`project_settle(outcome="done")` 可直接完成任务，Git 成果与独立审查按需使用。详见 [持久项目](projects.md)。

## 上下文与长期记忆

- `context/manager.py` 独占上下文整理与发布权，在模型请求前按预算执行可逆微压缩（含前缀冻结水印、冷缓存判定与热缓存 ROI 门禁）及进程内同步单次便签整理（`InProcessNoteBuilder`），不在工具在途时切换上下文。`Controller` 最终预算门禁统一使用与 `ContextManager` 同源的校准估算。详见 [上下文](CONTEXT.md)。
- `memory.py` 与 `memory_features.py` 管理原子 TOML+Markdown 长期记忆、可重建 SQLite FTS5 缓存（`state/memory_index.db`）、折叠目录注入（`MemoryCatalogContributor`，不改静态系统前缀）、M1/M2/M3 确定性维护节奏及隔离任务检查点。详见 [个人记忆](MEMORY.md)。
- `core/request_files.py` 定义请求级文件快照窄接口（支持异步 `start_async`/`finish_async`），默认由 runtime 注入 `FileCheckpoints`；结束快照仍在受管子工作和插件清理之后执行。
- 原始审计永不因裁剪删除（`history_fts` 提供全文检索，`state.db.l4` 提供冷归档）。任务检查点、压缩便签与长期记忆三平面正交，不可互相冒充。

## 插件装配与边界

- 可信宿主通过 `Plugin.describe() → PluginSpec → PluginAssembly` 统一装配工具、hook、上下文/提示贡献、延迟工具组（`ToolGroupSpec`）、`request_files`、`tool_visibility`、审批子节点与清理生命周期。装配前联合校验 ID 与能力冲突，停止与清理按声明逆序执行。
- 非核心扩展默认关闭、按需启用：`projects`（持久项目）、`automation`（定时任务/Reflect）、`workbench`（AGY 协作工作台）、`portal`（远程门户）、`skills`（全局只读技能目录）、`web.browser`（浏览器桥接）与 `codegraph`。桌面常驻宿主服务归属 `DesktopBridge`，与 Agent 核心零反向依赖。
- 离线测试与文档契约不替代真实供应商、桌面实窗或长期负载验收；未验收边界与维护纪律见 [开发与验证](DEVELOPMENT.md)。
