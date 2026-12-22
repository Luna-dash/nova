# 个人记忆、历史回查与原始记录维护

NOVA 将记忆划分为三个正交平面，各平面唯一真相源互不重叠，禁止把派生索引、任务检查点或模型自述当作已验证事实或用户授权。上下文预算与压缩见 [上下文与审计](CONTEXT.md)。

| 平面 | 唯一真相源 | 职责与访问方式 |
|---|---|---|
| 原始记录（Episodic Log） | `<data-dir>/state/state.db` + `state.db.l4` | 不可变消息、调用与执行事实；通过 `context_find`（FTS5）/`context_page` 及 `history_database` 按需回查 |
| 工作上下文（Working Context） | `ContextManager` + `working_memory` + 可选 `task_checkpoint` | 当前会话的预算裁剪、压缩便签与隔离的任务锚点 |
| 长期记忆（Durable Memory） | `<data-dir>/memory/<id>.md`（归档于 `_archive/`） | 跨会话稳定偏好、环境事实、可复用操作手册与项目笔记；派生检索缓存位于 `<data-dir>/state/memory_index.db` |

## 长期记忆（原子 TOML+Markdown）

长期记忆存放在 `<data-dir>/memory/`（默认 `data/memory/`），每个条目是独立 UTF-8 Markdown 文件，头部使用 TOML Frontmatter（`+++` 分隔）：

```markdown
+++
id = "pref-response-style"
kind = "preference"
scope = "global"
title = "回复简洁直给"
summary = "优先给出结论与可执行步骤，避免冗长铺垫"
tags = ["style", "communication"]
basis = "user"
updated_at = "2026-12-03T12:00:00Z"
+++

回复默认保持简洁，直接给出结论、关键依据和下一步；仅在用户要求时展开长篇推导。
```

- **四种类型（`kind`）**：`preference`（偏好与铁律）、`fact`（环境/路径/服务等稳定事实）、`playbook`（可复用操作手册与排错 SOP）、`project`（工作区私有经验，不暴露给其他项目）。
- **作用域（`scope`）**：`global`（跨工作区可见）或 `project:<sha12>`（按规范化工作区真实路径派生的私域，仅同工作区可读可写；可选记录人类可读的 `workspace_name` 仅作展示）。
- **来源依据与有效性**：`basis`（`user` / `verified` / `inferred`）辅以可选 `basis_note`（≤ 200 字符出处说明）；易变事实可附加 `validity_check`（用前核对条件）与 `valid_until`（ISO-8601 UTC 或 `YYYY-MM-DD` 有效期）。到达有效期后**绝不自动删除**，而是自动标记 `applicability = "expired"` 提醒先核实现状。
- **置顶与别名**：支持可选 `pinned = true`（全局+当前项目合计最多 6 条、单条正文硬限 ≤ 300 字符、建议软目标 ≤ 250 估算 token，直接内联正文进目录并只读透传给子代理）与 `aliases`（最多 6 个口语/同义触发词，参与高权重索引）。
- **容量与防膨胀约束**：硬上限为 `preference` 2000 字符、`fact` 3000 字符、`playbook`/`project` 5000 字符；软目标按中英加权估算 token（非 ASCII ≈ 1.3 tok/字、ASCII 路径与命令 ≈ 0.3 tok/字），阈值为 `preference ≤ 600`、`fact ≤ 900`、`playbook`/`project ≤ 1500`、`pinned ≤ 250` tok，并在写入预览与健康体检中标出 `over_soft_target`；单文件上限 64 KiB，`summary` 上限 120 字符，`tags`/`aliases` 各最多 6 个。系统不提供后台静默自动提取/定时总结，也不会向空目录写入出厂规则模板；超过 **30 条**活跃记忆时在目录与健康报告中提示 `consider_tidy`，由用户显式整理。
- **派生检索缓存与命中统计**：`<data-dir>/state/memory_index.db`（schema v3）为可重建 SQLite FTS5 派生缓存，同时索引完整标识符与 `_`/`-` 拆分次词（保证 `memory_write` 与 `write` 均可命中），采用三级渐进召回（严格 `AND` 短语 → 平衡保留英文关键词的宽松 `OR` + 中文 bigram BM25 → 零命中子串回退），按目录签名与 `mtime_ns`/`size` 增量同步；`entry_stats` 记录活跃条目的 `memory_get` 命中次数与 `last_used_at`（`pinned` 条目不计入 `stale_unused`，仅作健康体检参考，绝不自动删除）。
- **可逆改动日志（Journal & Undo）**：`<data-dir>/state/memory_journal.jsonl` 自动保留最近 200 次新建、更新、归档、恢复、删除与撤销的原子前后快照；同目录跨实例共享锁保护，单步撤销先校验磁盘最新 `sha256`（冲突拒撤）及置顶上限。
- **安全边界**：拒绝目录/文件/索引/日志路径上的符号链接、Junction 和硬链接；主机写入校验明文密钥特征（放行 `credential://`、`$ENV_VAR` 等安全引用，覆盖标题、摘要、标签、别名、出处、复核条件、正文与归档原因）；普通文件工具读写记忆目录一律返回 `memory_tool_required`，防止跨项目穿透。

### 三个主代理工具、确定性维护节奏与审批模型

长期记忆写入与检索工具仅装配给主代理（子代理仅只读继承当前工作区可见的 `pinned` 核心规则）：

- `memory_search(query?, scope?, kind?, include_archived?, limit?)`：零副作用全文检索或按类型/作用域列举，支持中文宽松召回与别名/标识符子词匹配，返回元数据、`applicability`、摘要、命中片段与 `sha256`（不直接倾倒长正文）。
- `memory_get(ids)`：按 ID 批量读取 1–10 条完整正文、有效性元信息与最新 `sha256`（仅对活跃条目计入派生命中统计）。
- `memory_write(action, ...)`：支持 `create` / `update` / `archive` / `restore`，并支持可选 `pinned`、`aliases`、`basis_note`、`validity_check`、`valid_until` 与 `superseded_by`（归档时指向替代的活跃条目）。
  - 独立于 `--enable-file-writes` 始终装配，使桌面与默认 CLI 均可正常维护记忆。
  - 始终开启 `requires_approval=True`：`trusted` 与 `auto` 模式下常规 `create`/`update`/`restore` 直接放行（`archive` 仍强制人工确认）；`ask` 模式逐次人工确认；`deny` 模式禁止。
  - `archive` 强制触发人工确认（`user_approval_when`），不可由审批模型代批；彻底物理删除仅限桌面/宿主显式人工确认接口，不向模型暴露。
  - `update` / `archive` / `restore` 强制校验 `expected_sha256` 乐观锁，文件变更后拒绝覆盖；`create` 预览自动附带相似已有条目提示（`similar_existing`）与字数增量/软目标信号；写入返回 `op_id` 日志回执。
  - 写入采用同目录临时文件 + `fsync` + `os.replace` 原子替换；归档移至 `_archive/<id>.md`，随时可 `restore` 恢复或按 `op_id` 撤销。
- **确定性维护节奏（`MemoryCadencePolicy`，零额外模型调用）**：通过原生 `HookRunner` 在三个确定性节点给主模型注入轻量提醒，默认开启且绝不静默代写——**M1**（真实用户输入及 `ask_user` 回复含明确长期偏好/纠偏信号，投递前不因中止丢失）、**M2**（仅在压缩前实际上下文达到 `prepare` 阈值且本窗口已有实质工作时提醒，默认跳过写入，避免压缩后误触发）、**M3**（长会话累计 ≥ 10 轮用户输入且 ≥ 24 步成功工作调用后提醒，默认跳过写入；`/memory tidy` 会话内自动静默 M2/M3）。

### 会话折叠目录注入（保 KV 缓存）

- 长期记忆不再塞入系统提示前缀（`prompt.assemble` 保持静态不变），避免编辑记忆破坏跨轮 Prompt Prefix KV Cache。
- `MemoryCatalogContributor` 通过 `ContextContributions` 在会话首次需要时追加一条 `memory_catalog`（最多 80 条活跃条目，置顶条目排在最前并直接内联 ≤ 300 字符短正文，其余仅含元数据与 `applicability` 提示；若存在归档替代链另附 `superseded` 映射），后续仅在磁盘记忆实际变化时追加精简 `memory_delta`（`upserted`/`removed`，以及退出展示窗口时的 `evicted` 与失效说明，提示先前展示版本可能过期需按需回读）；无变化时跨轮零重复注入。
- **零损显著性衰减排序（ACT-R 启发）**：超过 80 条目录窗口时，`Memory.catalog_entries()` 通过 `compute_entry_salience` 按 `pinned` 优先、类型半衰期、`log1p(hit_count)` 命中增益、当前作用域加权及 `expired` 惩罚对非置顶条目排序；长期未用的低显著性条目自然退出提示目录（健康体检报告 `low_salience_evicted` 与 `hit_count`），但磁盘 `.md` 文件**绝不自动修改或删除**，仍可通过 `memory_search` 全文召回。
- 上下文裁剪（`trimmed_seq`）推进导致早期目录消息退出工作窗口后，系统自动重新补发当前目录。目录消息按 `runtime_injection` 事件标记，不进入桌面聊天气泡、FTS5 历史检索或 Markdown 导出。

### 维护命令、迁移与桌面管理

- **CLI 体检、历史撤销与旧版无损迁移**：
  ```powershell
  python -m nova memory health
  python -m nova memory history --limit 20
  python -m nova memory undo <OP_ID>
  python -m nova memory migrate          # 仅预览计划生成的条目，不改文件
  python -m nova memory migrate --apply  # 先完整备份至 data/memory/_legacy_backup/，再转换
  ```
  旧版 `settings.toml` 中遗留的 `memory_review_*`、`memory_text_model`、`memory_laya_*` 等字段启动时静默忽略，保存设置时自动清理，不阻塞升级。
- **交互式整理与回滚（CLI）**：在 `nova chat` 中执行 `/memory health` 查看零模型健康报告（活跃/置顶/归档数、过期条目、长期未命中条目、近上限条目、疑似重复组、旧版文件）；执行 `/memory history [N]` 查看改动日志、`/memory undo <OP_ID>` 单步撤销；执行 `/memory tidy` 在空闲状态下发起一轮交互式整理任务，由主代理按需核对并经正常 `memory_write` 审批提交变更。
- **桌面记忆管理页**：侧栏「记忆」页、`/memories` 与 `/memory-tidy` 命令提供跨项目作用域筛选（全部/全局/当前项目/所有项目）、类型筛选、中文宽松搜索、置顶开关、别名/出处/复核有效期编辑、保存前相似条目实时提醒、归档（可选填原因与替代条目）、归档恢复、二次确认彻底删除、改动历史 Diff 与一键撤销、一键协同整理及旧版无损迁移。

## 任务检查点（隔离可选组件）

主模型可使用 `task_checkpoint(goal, acceptance, stage, verified, remaining, next, ledger?)` 持久化当前任务的阶段性认识。`TaskMemoryPolicy` 已与长期记忆彻底解耦，并移除了 6 步/30 步周期性催促钩子：

- 仅订阅 `input.applied`，在用户纠偏后标记 `needs_refresh=True`；不向模型发送周期性维护提醒。
- 同会话显式续接共享任务身份与检查点，新任务与新会话不自动继承。
- `ledger` 仅记录模型报告的回执，宿主不创建文件也不替代文件验收；检查点不裁剪历史、不发布长期记忆。

## 历史发现、全文回查与只读导出

- **内建 `context_find`（SQLite FTS5）**：`state.db`（schema v22）为正式对话消息维护无冗余正文存储的 `history_fts`（`content='', contentless_delete=1`），支持三级渐进召回（严格 `AND` 短语 → 宽松 `OR` + 中文二元组 bigram BM25 → 零命中子串回退），返回居中片段、`session_id` 与 `context_page` 定位符。支持 `scope='current'|'all'`（`all` 需已启用跨会话回读）与 `role` 过滤，自动排除软删除会话、`runtime_injection` 及维护消息。
- **`context_page(record_id)`**：按定位符精读完整消息、运行目录或调用记录；历史数据不构成新授权。
- **`history_database`（启用 `code_run` 时）**：提供只读 SQLite URI（`mode=ro`）与当前 `session_id`，供复杂统计或按需核查；只读约定不是 OS 沙箱。
- **只读会话导出与按日工作简报（CLI）**：需要人工留档、阅读完整对话或快速回顾近期每天触碰的文件与结论时，可执行只读 CLI 命令（不作为模型工具暴露，也不在对话期双写 Markdown）：
  ```powershell
  python -m nova session export <SESSION_ID> --out transcript.md
  python -m nova session journal --days 7                    # 零模型按日工作简报（Markdown/JSON）
  ```

## 分层存储治理、L0 帧去重与生命周期回收（Schema v30）

NOVA 采用零后台 LLM 开销的分层存储生命周期治理（`store/lifecycle.py` + `store/archive.py`），在控制磁盘体积的同时守住对话完整性、计费连续性与误删护栏：

- **L0 写时帧去重（消除 O(N²) 膨胀）**：新步骤写入 `steps.request_json` 时，`deduplicate_request` 对全部历史消息帧 `messages[:-1]` 及 `system`/`runtime_environment` 前缀帧（≥ 1024 字节）按 SHA-256 存入 `request_blobs`，同时保持末条消息兼容 L4 归档与旧库读取。`state.db.l4/<SHA256>.json.gz` 存根内嵌双投影（`image_projection` + `model_projection`）与 `blob_refs` 列表，使账单统计与图片索引无需解压 `.json.gz`，并保证 GC 绝不误删热引用的 `request_blobs`。
- **L1 → L2 温数据骨架化（`_nova_skeleton`）**：超过 `warm_after_days`（默认 30 天）且未受保护的已完成根会话树，剥离 `steps.request_json`、`code_outputs.streams_json` 与 `file_checkpoints` 底层大块载荷并写入 `_nova_skeleton` 存根；**完整保留** `messages` 正式对话、`history_fts` 全文检索、`accepted_image_refs` 与精确 `session_usage` 计费（`request_inspection.recorded()` 返回 `kind='skeletonized'`，`output_read` 返回 `output_expired_by_retention`）。
- **6 重确定性豁免护栏**：自动骨架化与自动驱逐严格跳过存在以下任一状态的会话树：`active`（运行/排队中）、`needs_review`（含未决 `unknown` 副作用）、`pinned`/`retained`（手动置顶或保留工作区）、`branch_parent`（存在存活分支子会话）、`project`/`automation`（绑定活跃项目或定时任务）及同目录 `workbench.sqlite`（只读探测 `rooms`/`tasks` 引用）。
- **回收站、28 表硬清除与计费守恒（`usage_rollups`）**：软删除（`deleted_at`）默认在回收站保留 `trash_retention_days`（14 天），支持按委托树完整恢复；硬清除前先将步骤用量聚合进 `usage_rollups`（`day_utc × workspace × profile_id`），随后清理 `history_fts` 虚表并按严格反外键顺序清除 28 张关联表及受管沙箱目录（绝不触碰用户工作区与 `source_path` 外部文件）。桌面「用量统计」自动合并实时 `steps` 与 `usage_rollups`。
- **L3 可选冷归档（`.bundle.json.gz`）**：`cold_archive_after_days` 默认为 `0`（不自动迁出主库）；显式开启或手动执行 `session archive-cold` 时导出包含 L4/blob 水合数据、受管附件（`attachments/att_*`）与有效检查点对象（`file-checkpoints/objects/<sha256>`）的自包含 v2 归档包（不打包外部 `source_path` 原文件），逐项校验 SHA-256 与字节数且缺失资产时 fail-closed 拒绝卸出；通过 `session restore <bundle>` 原子恢复并校验资产完整性，同步扣减对应 `usage_rollups` 桶防止重复计费（兼容旧版 v1 归档并校验其磁盘资产是否完整）。
- **双阶段 GC、增量回收与水位上限**：新库默认开启 `PRAGMA auto_vacuum=INCREMENTAL`（旧库执行 `records vacuum --apply` 后自动升级）；`gc_storage` 执行标记-清扫回收孤立 `request_blobs`、`state.db.l4`、`file-checkpoints/objects`、`att_*` 受管附件、孤立 `tasks/` 与 `runtime/` 目录及过期 `web-bridge-*.ws-secret`（保留安全宽限期），并完整消费 `PRAGMA incremental_vacuum(N)` 游标释放空闲页；超过 `max_storage_mib`（默认 2048 MiB）时优先回收已空闲 SQLite 页与截断 WAL，仅在真实占用仍超目标水位（85%）时才按最旧顺序降级会话（若旧库 `auto_vacuum != 2` 且扣除空闲页已达标，则标记 `needs_full_vacuum` 而不误伤新鲜会话）。`data/evals/` 离线评测产物仅支持手动 `records clean-evals` 清理，绝不自动删除。

默认参数位于 `settings.toml` 的 `[retention]` 段；桌面端「设置 → 存储与清理」与侧栏「已置顶 / 回收站」提供可视化管理。CLI 维护入口（破坏性操作均默认 dry-run，显式加 `--apply` 生效）：

```bat
python -m nova --data-dir "D:\NOVA数据目录" records status
python -m nova --data-dir "D:\NOVA数据目录" records maintain
python -m nova --data-dir "D:\NOVA数据目录" records maintain --apply
python -m nova --data-dir "D:\NOVA数据目录" records skeletonize --older-than-days 30 --apply
python -m nova --data-dir "D:\NOVA数据目录" records gc --apply
python -m nova --data-dir "D:\NOVA数据目录" records clean-evals --keep-latest 3 --apply
python -m nova --data-dir "D:\NOVA数据目录" records vacuum --apply
python -m nova --data-dir "D:\NOVA数据目录" session pin <SESSION_ID>
python -m nova --data-dir "D:\NOVA数据目录" session trash
python -m nova --data-dir "D:\NOVA数据目录" session restore <SESSION_ID|BUNDLE_PATH>
python -m nova --data-dir "D:\NOVA数据目录" session purge --older-than-days 14 --apply
python -m nova --data-dir "D:\NOVA数据目录" session archive-cold <SESSION_ID> --apply
```

**备份必须包含 `state.db` 与 `state.db.l4`（若启用冷归档则含 `archive/sessions/`），在停止写入后一起复制；不能只备份数据库，也不能把 `state.db.l4` 当缓存清理。** `state/memory_index.db` 则属于可重建派生缓存，删除后会自动从 `<data-dir>/memory/` 重建。
