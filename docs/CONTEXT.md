# 上下文、预算与审计

本文维护有界工作上下文、微压缩、同步便签整理、结果投影及审计回查的现行契约。日常操作见 [运行手册](USAGE.md)，长期记忆见 [个人记忆](MEMORY.md)。

## 统一触发水位与计量

`context/contracts.py` 与 `context/offset.py` 以**全局触发水位（`context_trigger`，默认 `80,000` token）**为单一基准，按以下优先级解析（单一覆盖，不相加；主代理与子代理统一按各自所选模型解析，不再人为缩小子代理）：

1. **CLI 显式参数**（`--context-trigger`）
2. **人设主动指定**（`personas/<id>.toml` 中的可选 `context_trigger`）
3. **模型主动扩展**（`models.toml` 模型卡片中的可选 `context_trigger`，低价/免费大窗模型可按需扩大）
4. **全局配置**（`settings.toml` 中的可选 `context_trigger`，默认 `80,000`；仍向下兼容旧版 `context_profile` 与仅作用于 `trigger` 的 `context_offset`）

- **窗口安全封顶与派生目标**：有效输入容量 = `context_window - max_tokens - safety`，生效 `trigger` 始终受 `int(capacity * 0.85)` 封顶以保留缓冲带；未显式覆盖时，`target`（新鲜尾部净预算）按 `min(24k, max(12k, 20% * trigger), 35% * trigger)` 有界派生（80k 基准下为 16k，160k+ 封顶 24k，不随大窗线性膨胀）。
- **单批输出预算联动**：`tool_batch_chars` / `file_read_chars` / `code_run_chars` 在未手动覆盖时，随生效 `trigger / 80k` 在 `1.0x–2.5x` 内有界放大（默认 12k，200k+ 封顶 30k）。
- **计量与校准（`context/metering.py`）**：采用 CJK 感知加权字符估算，结合历史真实 `usage.prompt_tokens` 做有界 EMA 校准，并在 `Controller` 最终预算门禁中统一使用校准后估算；仍不是精确 tokenizer，不承诺供应商实测永不超窗。
- **图片投影与计量豁免**：发送前仅对内存副本超限缩放/压缩（长边 ≤ 1568px、体积 ≤ 3.5 MiB，不改写磁盘原图）；三协议计量豁免 base64 展开（每张实际发送图片按 1200 token 估算），且含瞬态图片的轮次不污染纯文本 EMA 校准锚点。

## 可逆微压缩（保护 KV 缓存）

`context/microcompact.py` 在不修改 SQLite 原文的前提下，对大型可逆工具输出（文件读取、附件、网页/GUI 快照与归档输出）、**大型已完成 `tool_use.args` 入参**（如 `file_write` / `file_patch` / `code_run`）以及已被后续**明确整文件覆写（`file_write mode=overwrite`）、经哈希对账确认被 `code_run`/后台作业/可写子代理在磁盘上改写或删除（`invalidated_observations`），或无中间改写且包含其行号区间的重读**完全取代的旧 `file_read`（>600 字符；默认保留路径大小写，非覆写写入与 `file_patch` 均截断行号沿用并保留最近批次保护）执行视图级头尾折叠，并在回查提示中区分 `file_read`（磁盘现状）与 `context_page` / `output_read`（历史原文回读）；同时 `observed_file_hashes` 随 `session_context_state` 跨实例持久化并在重开及非文件工具收尾时按 SHA-256 对账（防 ABA 回退绕过）：

- **覆盖范围**：覆盖已完成的历史 run 以及当前活动 run 的早期批次，日常微压缩原样保留最近 3 个工具批（`DEFAULT_KEEP_RECENT_BATCHES = 3`）；全压缩重置前缀时，仅当早于最新 1 批的超大项（>2500 字符）会挤掉近尾回合或超出净目标时才按需免费折叠，不无条件破坏能直接放下的小段读取。
- **前缀冻结水印**：已微压缩的调用 ID 集合在当前检查点周期内冻结（包括全压缩后存活在保留尾部中的折叠调用 ID），并随预算校准参数、UTC 墙钟缓存热态线索分层持久化到 `session_context_state`（分别绑定 `checkpoint_version`、模型与投影模式签名以及有效缓存 TTL 衰减恢复），避免同会话跨进程续接或重建控制器时回头展开既有折叠前缀破坏上游 Prompt Prefix KV Cache。
- **冷热缓存与收紧 ROI 门禁**：当缓存已冷（空闲超时、模型切换或连续 cache miss ≥ 2）时免费启用微压缩；当缓存仍热且触及 `trigger` 时，仅当微压缩能将体积压至 `<= 40% trigger` 且净节省 `>= 50% trigger` 时才借微压缩延迟完整整理，否则直接走同步全压缩，避免二次击穿热缓存。

## 同步便签整理与发布

`context/manager.py` 独占整理与发布权，仅在模型请求前触发，不在工具在途时替换上下文：

- **进程内同步单次整理**：固定使用 `InProcessNoteBuilder`（无后台预热状态机或独立子进程 worker），在达到有效 `trigger` 且微压缩未满足 ROI 门禁时同步生成一次新便签并发布。整理模型由 `settings.toml` 的 `[selection].compaction` 及可选 `[fallback].compaction` 指定；`--no-context-notes` 关闭整理但保留预算门禁；`--note-timeout`（默认 90 秒）控制单次整理时限。每次整理模型真实请求（含截断、质量门卫拒绝、主备回退与未发布候选）均在 `events` 表记录脱敏 `context_note_attempt` 审计用量（不写入 `steps`、不计入用户聊天用量，供离线评测全树成本归因）。
- **实测便签与新鲜尾部净预算**：裁剪阶段直接计量实际生成的 `candidate['note']`（不再按最坏 `note_limit` 预扣），为新鲜尾部预留独立净预算（`~12k–16k`，大窗封顶 `24k`，同时压缩后总量受 `<= 35% trigger` 跑道约束），并在总量未超跑道/硬限前提下保底保留当前用户输入与最近至少 1 个完整工具批。
- **高保真输入与五段便签**：`note_input.py` 为整理模型保留命令脚本、标准输出/错误的有界首尾预览、检索样本及当前 `update_steps` / `active_steps` 清单进度（排除大文件全文与附件正文）；`note_builder.py` 生成 5 段紧凑便签（`目标与约束`、`已完成与已验证`、`关键文件与坐标`、`失败尝试与根因`、`未决事项与下一步`），要求在 `关键文件与坐标` 中锚定磁盘上的权威计划/方案文档路径及阶段、延续步骤清单进度，经退化质量门卫校验后发布。配合 `prompt.py` 会话级引导（长方案优先落盘 `working-files/<主题>.md` 并在文首保留硬约束），压缩后按需回读磁盘真源且不改写运行前缀缓存。
- **双游标原子发布**：检查点分离 `through_seq`（便签已覆盖位置）与 `trimmed_seq`（原文已退出位置），始终满足 `trimmed_seq <= through_seq` 且对齐完整工具批边界；当前用户输入原样保留。发布校验来源前缀与版本号后原子写入 SQLite，原始审计永不删除。
- **紧急恢复与手动入口**：请求触发供应商 `context_limit` / `context_window` 时自动执行一次 `emergency_recover` 紧急压缩并重试；仍无法满足预算时以 `ContextBudgetExceeded` 中断并保存中断回执（`/partial` 可回读）。空闲时 `/compact` 支持手动整理，`/status` 查看预算与检查点，`/context` 实时只读预览。

## 工具结果投影与长输出归档

`ContextOptimizer` 统一负责工具结果的发送前投影，与计量器共用同一实例，不改写数据库原文：

- **JSON 与表格投影**：`--tool-result-view off|compact|table`（默认 `compact`）控制空白压缩与无损同构表格化（`file_read`/`search_text` ≥ 8 行且缩短 ≥ 10% 才采用）；`--context-plugins` 可组合 `json`、`output`，传空列表 `[]` 关闭全部投影。
- **长输出归档、终端降噪与头尾预览**：`code_run`、`web_fetch`、`web_scan`、`web_execute_js` 及控制器 `output_boundary` 默认对超额输出自动归档（单次上限 1,000,000 字符、每会话配额 8,000,000 字符）；`code_run` 仅在预览层剥离 ANSI 控制符、行内 `\r` 进度刷新与连续重复行（归档原文不变）；`output_boundary` 对非分页超长结果采用头尾保留预览（约 35% 头 + 65% 尾）以免尾部报错被吞没。模型通过 `output_read(output_id, stream?, mode?, offset?, limit?, query?, regex?, case_sensitive?)` 先定位命中偏移或分页续读，不需重跑工具。

## 请求前缀、审计与三平面正交

- **固定前缀与去重**：`prompt.py` 组装静态系统指令、工作区环境（`workspace`/`os`）及工具 `guidance`；run 启动时冻结，全步复用以稳定前缀缓存。`steps.request_json` 保存发送前逻辑快照（Schema v30 对历史 `messages[:-1]` 及 `system`/`runtime_environment` 前缀帧 ≥ 1 KiB 经 `request_blobs` 内容寻址去重，L4 存根内嵌 `image_projection` + `model_projection` + `blob_refs` 避免解压统计与 GC 误删），`steps.usage_json` 保存供应商原始用量；超龄已完成会话经 L2 `_nova_skeleton` 温数据骨架化后，`request_inspection.recorded()` 返回 `kind='skeletonized'`、`output_read` 返回 `output_expired_by_retention`，正式对话与 FTS5 保持完整。
- **执行事实与证据提示**：失败/取消/中断/待核查轮次不回放残缺协议，改投影有界 `execution_facts`（最多 64 项，优先 `unknown` → `confirmed` → `none`，透传状态不透传原始异常）。`context/evidence.py` 仅在会话存在 `effect=unknown` 调用时注入提醒，正常任务保持静默。
- **原文回查**：`context_find`（SQLite FTS5 `history_fts`）定位历史消息，`context_page(record_id)` 按字符分页读取消息、调用或运行索引（默认 4000、上限 16000 字符）；历史内容均为待核验数据，不构成指令或授权。
- **三平面正交**：原始记录（`state.db` + `state.db.l4`）、工作上下文（`ContextManager` + 可选 `task_checkpoint`）与长期记忆（`data/memory/*.md` + `MemoryCatalogContributor`）彼此独立，不能互相冒充。离线结构回放夹具工具位于 `tools/ga_log_replay.py`（仅验证裁剪边界与协议结构）。
