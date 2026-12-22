# 开发与验证

安装与离线核查入口。文档整理不代表重新完成线上供应商、实窗或长时间负载验收。

## 环境与本地测试

工具进度展示及开发接口见 [工具接口](TOOL_INTERFACE.md)：run/resume 将进度写入 stderr，chat 使用现有展示出口；现有工具需主动调用 emit 才会产生进度。

Python 3.12+。依赖以 `pyproject.toml` 为准：jsonschema==4.26.0；OAI 可选依赖 openai==2.44.0。

```powershell
# 在 NOVA 仓库根目录运行
python -m pip install -e ".[oai]"
$env:PYTHONPATH = "$PWD\src"
python -X utf8 -m nova --help
python -X utf8 tests/run_tests.py
```

全量测试使用本地假模型/HTTP fixtures，无需真实密钥。后台非交互验收应显式将标准输入连接到 EOF（例如 Python `subprocess.run(..., stdin=subprocess.DEVNULL)`）；CLI 会根据 `stdin.isatty()` 自动启用交互，继承终端可能使提问场景等待输入。测试执行成功不等于安装包构建或真实供应商兼容性验收。日常改动先运行受影响入口，例如 `python -m pytest -q tests/test_control.py tests/test_hooks.py`；涉及持久化或跨入口流程再补相邻集成测试，交付前按风险决定是否跑全量。新增用例优先真实使用路径、既有故障和关键数据一致性，避免重复继承收集或无实际收益的边界排列组合。

## 链接安全验收

符号链接边界测试必须使用真实链接，不以 mock 或复制文件替代。普通 Windows 本地运行仅在创建链接明确返回 WinError 1314（缺少特权）时允许跳过；其他创建错误直接失败。设置 `NOVA_REQUIRE_SYMLINKS=1` 可禁止该跳过，CI 的 Linux `symlink-security` 任务使用此模式。

在支持符号链接的 Linux/WSL 环境安装项目后执行：

```sh
NOVA_REQUIRE_SYMLINKS=1 PYTHONPATH=src:tests python -m unittest -v \
  test_deliverables.DeliverableTests.test_link_to_external_file_denied \
  test_memory.MemoryTests.test_link_roots_and_linked_index_rejected \
  test_task_access.TaskAccessTests.test_link_replacement_rejected_on_resume
```

该命令应为 3 项通过、0 跳过；Linux 验收不替代 Windows 原生文件系统语义验证。

## 任务级评测

`evals/` 用固定的真实任务（编程、数据、办公、调研、长阅读、安全）驱动无头 `nova run`，用确定性判分统计通过率、步数、token 和耗时分解，用于比较改动前后的效果与成本。它会调用真实模型并产生费用，不进 CI；CI 只跑离线自检 `tests/test_evals_harness.py`。用法、指标口径和新增任务的规范见 [evals/README.md](../evals/README.md)。涉及提示、工具、上下文、审批或记忆策略的改动，建议在改动前后各跑一轮再用 `compare` 对比；里程碑用 `--repeat 3`。结果写入数据根的 `evals/`，不入库。

## 验证与维护边界

- 测试以实际退出码、用例结果和目标行为为依据；历史阶段通过记录不是当前版本的验收凭据。
- 本地 fixture 与离线假模型不证明真实供应商兼容、模型遵循、桌面实窗、跨屏 DPI 或长时负载质量。
- 旧数据库迁移使用与目标历史版本相符的 fixture 核验；当前 schema 的派生副本不代表真实历史布局，修复测试夹具不等于验收所有外部历史数据库。
- 默认阈值是实现配置，不是已实测最优值；费用、缓存收益、精确 token 与超长历史成本不能从字符估算推导。
- 变更工具、模型协议、持久化和权限边界时同步当前契约及对应测试；不要新增“最终版/修补版”或把流水追加进手册。
- 设计比较、阶段报告和验证原始记录留在外层归档或项目产物区，不作为内层运行依赖。

## 双远端同步与发版（GitHub + AtomGit）

本仓采用 **GitHub（主 CI 与国际备用）+ AtomGit（国内高速同步与发行版下载）** 双远端策略，且 NOVA 仓库当前按私有仓管理：

- **远端约定**：`origin` 指向 GitHub（`Luna-dash/nova`），`atomgit` 指向 AtomGit（`lunadash/nova`），`all` 指向双端推送。
- **日常同步**：使用 `git push all main` 一次同步两端；若 GitHub 临时网络波动，可先 `git push atomgit main`，恢复后再补推 `origin`。避免同时在两端网页在线编辑造成分支分叉。
- **版本**：稳定版只接受 `vX.Y.Z` 标签。同步 `pyproject.toml`、`desktop/package.json`、`desktop/src-tauri/` 下的 `Cargo.toml`、`Cargo.lock`（本包条目）与 `tauri.conf.json`。使用干净检出，在同一提交构建桌面与 wheel。打包核对标签、包元数据和 EXE 自报版本。
- **信任**：用受控环境向打包步骤注入 `NOVA_RELEASE_SIGNING_KEY`（32 字节 Ed25519 种子的标准 Base64）；各版本使用同一正式密钥，测试密钥不混用。签名保护更新清单与各层，不能替代首次下载的可信来源。首装锁定公钥；更换公钥或根启动器请重新安装可信完整包。不要把签名材料、`ATOMGIT_TOKEN` 放进代码、命令或客户端。
- **云端**：配置同名 Actions Secret 后，从已审核提交推送对应标签到 GitHub；手动运行也必须选择匹配标签。工作流发布 GitHub Release，配置 `ATOMGIT_TOKEN` 后同步标签及同批附件至 AtomGit。不要在两端分别编译。已发布版本不可覆盖；部分发布失败先核对远端，不盲目重跑。
- **本机**：Windows x64 CPython 3.12、MSVC、Rust、pnpm，安装开发依赖并在 `desktop` 运行 `pnpm install --frozen-lockfile`。回仓库根目录运行以下预演（仍需签名、下载运行时与锁定依赖，输出目录必须为空）：

  ```powershell
  python -m pytest -q tests/test_portable_updates.py
  python tools/publish_atomgit_release.py --tag v0.1.1 --build --rebuild-desktop --dry-run
  ```

  验收后，授权直传时用 `--assets` 传入同批七个文件的显式路径，指定同一 `--tag`，按需 `--push-tag`（默认 `atomgit`）。附件为完整 ZIP、桌面/后端/运行时三层 ZIP、`nova-win-x64.json`、独立 CLI wheel 和 `SHA256SUMS.txt`。分层包不手工安装。发布前还需实际检查目标用户对发行列表与附件的读取权限；客户端不携带仓库凭证。

## 升级与恢复

- 仅从安装根目录 `NOVA.exe` 启动。在线检查 GitHub 和 AtomGit 稳定版；私仓或网络不可用时从可信发行页手动下载完整 ZIP，在设置中导入。只接受同一公钥签名的更高版本。升级期间保留旧版本，准备足够空间容纳新版本和完整数据副本。
- 暂存不会立即切换。关闭桌面和占用同一数据目录的 CLI，保持数据目录设置不变。下次启动复验文件、获取数据锁，将数据复制到 `updates/backups/<批次>/data`；新版桌面与后端握手确认后才切换 `current`。备份可能含敏感配置，按原数据同等保护。数据含链接或另设 `NOVA_CONFIG_DIR` / `NOVA_TEMP_DIR` 时请独立备份全部路径并在新目录迁移。
- 若提示试启动未确认，停止所有实例，保留故障目录与新增数据，不要手改 `current` 或清除 `updates/trial.json`。根据提示或该记录定位对应备份；将**原版本**完整包解压至另一空目录，复制对应备份的 `data/` 到该目录，取消外部数据、配置、临时目录覆盖并检查 `.nova-data-dir`，再运行新目录里的 `NOVA.exe`。核实历史会话和配置后再决定如何处理故障目录。备份之后写入的内容不会自动合并，切勿让旧程序直接打开升级后的数据库。
