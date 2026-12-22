# 现行文档导航

本目录只维护当前行为、操作和实现边界，不承载路线图、阶段报告、横评或滚动测试计数。

| 文档 | 职责 |
|---|---|
| [运行与核查](USAGE.md) | CLI、桌面操作、工作区、审批、可选能力及恢复 |
| [模型、渠道与角色](MODELS.md) | 配置、协议能力、思考参数、备用链与角色绑定 |
| [个人记忆](MEMORY.md) | 原子 TOML+Markdown 记忆、FTS5 检索、任务检查点与 L4 回收 |
| [上下文与审计](CONTEXT.md) | 触发水位与预算、微压缩、同步便签整理、投影与原文回查 |
| [当前架构](ARCHITECTURE.md) | 模块所有权、执行/恢复、插件装配及权限边界 |
| [工具接口](TOOL_INTERFACE.md) | 工具协议、基础/后台/联网/子代理工具与审批契约 |
| [持久项目](projects.md) | 可选项目账本（默认关闭）、领取、结算与可选审查 |
| [开发与验证](DEVELOPMENT.md) | 环境、本地测试、任务级评测、双远端同步与 AtomGit 发版 |
| [配置说明](credentials.md) | 加密凭证保险库、模型按次使用与渠道纳管 |
| [桌面使用](../desktop/README.md) / [桌面架构](../desktop/ARCHITECTURE.md) | 桌面专项行为与实现 |
| [桌面设计语言与 UI 规范](DESIGN_LANGUAGE.md) | 桌面端色彩体系、微立体质感、排版控件与本地隔离预览入口 |
| [协作工作台（实验）](WORKBENCH.md) | 可选 AGY 主导、NOVA 助理工作台（默认关闭） |

## 现行边界

- 审批模式默认 `trusted`（零 LLM 三层确定性护栏 + 人类可读审批卡），审批不是 OS 沙箱。
- 工作区根目录自动发现 `NOVA.md` / `AGENTS.md`（有界只读，可 `--no-auto-project-rules` 关闭，显式 `--project-rules` 优先）；长期记忆通过 `memory_write` 落盘或桌面管理页维护，不做后台静默提取。
- 子代理默认只读 `research` 或可写 `general`（受父权限约束），不递归委派、不自动唤醒已结束父任务、重启不自动调度。
- 非核心扩展（`projects`、`automation`、`workbench`、`novalink`、`skills`、`web.browser`、`codegraph`）默认关闭、按需启用。
- 离线测试不替代真实供应商、桌面实窗或长期负载验收；任务级评测与验证限制见 [开发与验证](DEVELOPMENT.md)。

## 维护规则

同一职责直接更新对应现行文档，不新增“最终版/修补版”。历史稿与验证证据保存在 Git 历史与外层归档，内层文档不依赖本机外层资料。
