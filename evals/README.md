# NOVA 任务级评测

用固定的真实任务衡量"改动后 NOVA 变好还是变差、贵了还是便宜了"。这是开发工具，不进入运行时，也不随 wheel 发布。CI 只运行离线自检（`tests/test_evals_harness.py`），不调用真实模型。

## 怎么跑

在内层仓库根目录执行，`PYTHONPATH` 指向 `src`：

```powershell
$env:PYTHONPATH = "$PWD\src"
python -X utf8 -m evals list                      # 查看任务
python -X utf8 -m evals tier0                     # Tier-0：零模型确定性机制回放与基线诊断（秒级、零费用）
python -X utf8 -m evals selfcheck                 # 判分器自检：fixture 必须失败、参考解必须通过
python -X utf8 -m evals run smoke --jobs 3        # Tier-1：只跑带 smoke 标签的快速回归任务，3 个并行
python -X utf8 -m evals run tier2 --repeat 3      # Tier-2：跨多次压缩、跨实例续接与子代理取证长程基准
python -X utf8 -m evals run --label baseline      # 全部任务各跑 1 次（真实模型，花钱）
python -X utf8 -m evals run --repeat 3 --label milestone   # 里程碑：每个任务 3 次
python -X utf8 -m evals run coding-* --profile default     # 指定类别或通配符
python -X utf8 -m evals compare <基线目录> <对比目录>
python -X utf8 -m evals regrade <套件目录>            # 修改判分器后重新判分，不调用模型
```

### 三层评测分工

| 层级 | 入口 | 模型开销 | 关注点 |
|---|---|---|---|
| **Tier-0 确定性机制基准** | `python -X utf8 -m evals tier0 [--json]` | 零（< 1 秒，纳入 CI） | 多轮压缩双游标与 `effect=unknown` 证据保留、热态与跨实例重开前缀一致性、微压缩与 `code_run` 文件观测保鲜、三平面全树成本账本对账 |
| **Tier-1 常规任务回归** | `python -X utf8 -m evals run smoke` / `batch2` | 中低 | 单任务工具链、编码修复、数据处理、权限审批与基础恢复 |
| **Tier-2 长程抗衰减基准** | `python -X utf8 -m evals run tier2 --repeat 3` | 中高 | 压低触发水位强制多次上下文压缩、同会话跨进程重启恢复、早期硬约束保持与中途规则修订（`long-compact-constraints`）、多模块脚本+补丁混合重构（`long-repo-refactor`）、四子系统误导草稿甄别与证据对账（`long-subagent-evidence`） |

- 结果默认写入数据根下的 `evals/<时间>-<label>-<id>/`，不入库。每次试验保留 `workspace/`、隔离的 `data/`（含 `state.db`）、`result.json`、`verdict.json` 和 `stderr.log`，方便事后复盘。
- 每次试验使用全新的 `--data-dir`，配置通过 `--config-dir` 引用正式配置目录（只引用，不复制凭据）；记忆为空，结果可复现。
- `--profile`：`default` 对齐桌面启动参数（`trusted` 审批 + 文件写入 + 子代理宿主执行）；`smart`、`auto` 只切换审批模式，用于对比。额外的 `nova run` 参数用 `--flag=--context-profile=compact` 这种形式透传。
- 试验以 `--interactive` 运行，由**模拟用户**应答：默认 `--user approve` 批准所有人工审批（模拟配合的用户），`--user deny` 全部拒绝；任务可通过 `user = "deny"` 覆盖单题策略。提问先按任务 `[[answers]]` 的正则匹配应答（支持 `text` 或 `option`），未命中才回复“请按你的判断继续”。人工审批与提问次数会写入报告。
- 支持 `--main-model <配置名>` 覆盖主模型（用于弱模型基线对比）。
- NOVA 的任务目录约定会把交付物放进会话 `results/`；判分器用 `Checker.out()` 先查工作区、再查 results，报告会列出哪些任务交付到了 results。

## 指标口径

| 指标 | 来源 |
|---|---|
| 通过率 / 得分 | 任务 `check.py` 的确定性判分；"全部重复通过"指同一任务所有重复都通过 |
| 步数、调用、token、费用 | 隔离 `state.db` 全执行树汇总：主代理 `steps` + 子代理 `steps` + 压缩便签 `context_note_attempt` 逐次模型调用（含重试与未发布候选）；按总 `cached_tokens / prompt_tokens` 统计输入缓存覆盖率，按套件总花费 / 通过试验数统计“单成功任务费用”，无上报用量的调用显式记入未知用量计数 |
| 模型时间 | `request_started` → 同 run 下一条 assistant `message` |
| 前置门控 | assistant 回复 → 本步首个 `dispatch_intent`（含审批与前置 hooks）；若调用全部被拦下未派发，则计到下一次请求开始 |
| 工具时间 | `dispatch_intent` → `call_result` 区间并集 |
| 其他 | run 墙钟减去以上三项（上下文准备/压缩、后置 hooks、持久化等） |

单次运行受模型随机性影响较大；下结论请用 `--repeat 3`，并对照任务明细看是哪项检查变了。

## 添加任务

`tasks/<id>/` 目录结构：

```text
task.toml   # id(=目录名)、category、prompt、tags、max_steps、timeout，可选 setup / serve / network / flags / user / kill_after_calls / [[answers]] / [[turns]]
fixture/    # 初始工作区（可选）
setup.py    # 可选：python setup.py <workspace>，确定性地生成初始文件
check.py    # python check.py <workspace> <result.json>，最后一行输出 {"passed", "score", "checks"}
solve.py    # 参考解：python solve.py <workspace>
reference_result.json  # 可选：判分需要检查最终回复时，自检用的参考回复
```

- 判分器使用 `evals.harness.checklib.Checker`，并加上 `@main_guard` 保证崩溃时也输出失败判定。
- `serve = "site"` 会把该目录作为本地站点，在 `127.0.0.1` 的随机端口上提供服务；prompt 中的 `{base_url}` 会被替换成实际地址。
- `[[turns]]` 支持多轮/跨会话任务（`session = "same"` 续接同一会话，`"new"` 在同数据目录下开新会话共享记忆）；`kill_after_calls = N` 在首轮第 `N+1` 次工具调用开始时强杀进程并在下一轮前执行 `nova recover`，用于测试崩溃恢复。判分器可通过 `Checker.turns` / `Checker.turn_result(i)` 读取各轮结果。
- **新增或修改任务后必须让 `selfcheck` 通过**：判分器对原始 fixture 必须判失败，对参考解必须判通过。
- 优先选择能稳定判分的真实需求；判分写成可读的分项检查，便于从报告直接看出失败原因。
