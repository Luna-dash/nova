# NOVA

独立的 Python 个人全能智能体，包含命令行与桌面入口。Python 包为 `nova`，发行包为 `nova-agent`；环境变量使用 `NOVA_*`。

## Windows x64 便携版

从可信发行页下载 `nova-desktop-vX.Y.Z-win-x64.zip`，核对校验值，解压到**新的可写目录**，双击根目录 `NOVA.exe`。内含 Python、桌面核心后端和 OpenAI SDK，系统仍需 WebView2。Web、文档、GUI/OCR 和 NovaLink 的可选依赖未全量打入，依赖这些功能时请使用对应的开发环境。不要单独运行 `versions/` 中的程序，也不要覆盖旧目录。初次从旧单文件版或源码版迁移，请先完全退出并备份，将原数据根复制为新目录的 `data/`，确认没有环境变量指向原数据，再启动副本。

在「设置 → 桌面更新」手动检查并下载变化的组件，或选择同一发行渠道的更高版本完整 ZIP 离线升级。私仓未开放匿名读取时请先登录发行页自行下载。保存工作、完全退出，再从 `NOVA.exe` 启动。升级时会备份数据；启动未确认时不要直接切回旧程序，请按[恢复说明](docs/DEVELOPMENT.md#升级与恢复)处理。源码和独立 CLI 仍按原渠道维护。

## 开发与启动

需要 Python 3.12+。在本仓库运行：

```sh
python -m pip install -e ".[oai]"
python -m nova --help
```

Windows 可运行 `nova.cmd` 持续聊天（可用 `NOVA_PYTHON` 指定解释器）。将 [配置模板](examples/config) 中的 TOML 放到数据根的 `config/`，按 [模型与配置](docs/MODELS.md) 和 [凭证说明](docs/credentials.md) 配置渠道与模型；不提交真实凭证。

数据目录优先级为 `--data-dir` > `NOVA_DATA_DIR` > 检出目录内未入库的 `.nova-data-dir` > 安装目录 `data/`；旧 `--home` 仍直接指定状态目录（与 `--data-dir` 互斥）。

## NovaLink 远程连接（可选）

默认关闭，不预设服务器。安装 NovaLink 依赖后，在桌面设置的 NovaLink 区域填写并保存可信服务器地址（例如 `https://novalink.example.com`），再启用并配对。只接受 HTTPS 或本机回环 HTTP 地址，不含路径、查询参数或凭据。也可以在启动前设置 `NOVA_NOVALINK_ORIGIN`；已保存的地址优先，配置无效时不会改连其他服务器。

每个服务地址独立配对。升级时已保存的地址会保留，旧版未绑定服务器的配对记录不会自动沿用，请重新配对。切换服务器会关闭自动连接，切回已配对的服务器可继续使用该服务器的记录。

## 目录边界

```text
NOVA/                       # 本机资料区，不是 Git 根
├── nova/                   # 本仓库；代码、测试、评测与现行文档
│   ├── src/nova/
│   ├── tests/
│   ├── evals/
│   ├── desktop/
│   ├── tools/、examples/
│   └── docs/
├── references/             # 参考源码与来源索引；不是运行依赖
├── archive/                # 历史归档与整理前快照，非现行手册
└── data/                   # 私有配置、记忆和运行数据
```

公共仓库不依赖上层资料区；开发工具、构建与 Git 命令应在 `nova/` 内运行。

## 当前能力与边界

- **可靠执行内核**：SQLite 持久化、单控制循环（`Controller` + `step_runner` + `tool_batch`）、排队/纠偏/停止、问答、输出超限与上下文超窗有界恢复；支持 OAI Chat / Responses 与 Messages 协议及模型备用链。
- **实用工具与零 LLM 护栏**：显式工作区与自动发现 `NOVA.md`/`AGENTS.md`、文件读写、宿主代码执行与托管后台进程（`bg_start`/`bg_status`/`bg_stop`）、联网研究、默认 `trusted` 三层确定性护栏与人类可读审批卡。审批不是操作系统沙箱。
- **有界上下文与长期记忆**：统一触发水位（`context_trigger` 默认 80k token、新鲜尾部净预算默认 16k）、ROI 门禁可逆微压缩保护 KV 缓存、同步单次高保真便签、原子 TOML+Markdown 长期记忆与 FTS5 历史检索。
- **可插件化扩展**：子代理默认可用；`projects`、`automation`、`workbench`、`novalink`、`skills`、`web.browser`、`codegraph` 均默认关闭、按需启用。
- **桌面客户端**：桥接协议 `nova-bridge-2`，浏览器扩展协议 `nova-web-2`；重启不自动续跑或重放工具。

## 现行文档

从 [文档导航](docs/README.md) 开始：[运行手册](docs/USAGE.md)、[架构契约](docs/ARCHITECTURE.md)、[上下文与预算](docs/CONTEXT.md)、[工具接口](docs/TOOL_INTERFACE.md)、[模型配置](docs/MODELS.md)、[个人记忆](docs/MEMORY.md)、[开发与发版](docs/DEVELOPMENT.md) 与 [桌面说明](desktop/README.md)。

## 双远端与发版速查

- **双端同步**（GitHub + AtomGit 私有仓）：`git push all main`（GitHub 异常时可先 `git push atomgit main`）。
- **发版**：先配置签名、同步版本并通过验证，再选择云端双发或本机直传。见[开发与验证](docs/DEVELOPMENT.md#双远端同步与发版github--atomgit)。不要为同一版本重新打包或替换附件。
