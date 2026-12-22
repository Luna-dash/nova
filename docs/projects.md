# 持久项目与任务协作

项目是可选的 SQLite 协调账本，绑定已解析工作区；不创建后台运行、不扩大文件、网络或执行权限。任务与尝试状态以 Store 为准，不从进度文档反推。

## 创建、绑定与接续

`nova project create --workspace PATH --goal GOAL --criterion CRITERION` 创建项目；`nova project bind --session SESSION --id PROJECT` 绑定同工作区空闲会话；`nova project show --session SESSION` 查询。`run/chat/resume --project PROJECT` 可显式关联；`run --continue-project` 显式接续，不可同时提供 `--prompt`。创建、查询、绑定不调用模型，继续才进入既有运行器。桌面入口位于项目进度面板。

暂停、取消、未核查未知效果或仍在执行的领取会阻止接续；已终止执行但账本仍 active 的尝试应先核查后显式结算，不自动重放。接续沿用当前模型与权限，不复用历史审批。

## 规划、领取与轻量完成

主代理使用 `project_status`、`project_plan`、`project_adjust`、`project_claim`、`project_settle`、`project_revise`（以及按需使用的 `project_artifact`、`project_review_prepare`、`project_review`、`project_rework`、`project_refresh`、`project_worktree`、`project_validation`）；委派 worker 不注册这些项目管理工具。项目暂停/恢复/取消控制属于用户/CLI/桌面入口，不作为模型工具暴露。修改须携带当前项目/任务版本、尝试编号（`project_settle`/`project_artifact` 绑定领取回执中的 `attempt`）、来源和原因，版本或尝试冲突后重查，不盲目重试。

项目记录目标、非空验收标准和约束；任务记录目标、标准、依赖、父任务、优先级与下一步。依赖使用已存在任务 ID，依赖完成前不可领取；真正独立的并行任务无需虚构账本依赖。事务与唯一所有者约束保证同一任务只有一个有效领取。领取回执返回新任务版本及项目版本，后续修改使用回执中的版本。

领取记录所有者、会话、本轮 run 和权限快照，但不启动 worker，也不授予权限。`project_settle(outcome="done")` 直接完成任务并解锁依赖，不要求成果登记、Git 提交或独立审查；`awaiting_review` 是主流程显式选择的审查路径，`blocked` 记录阻塞。已完成仅表示账本结算，不代表独立验证。

主任务可自行执行，也可通过 `subagent_run` 传 `work_attempt_id` 与结构化 `task_card`（goal、inputs、scope、exclusions、outputs、criteria、verification、stop_conditions、handoff）。绑定必须符合当前会话/run、领取和文件范围。子任务成功仅交回结果，不能自动完成账本任务；失败与取消仍记录阻塞。主代理核查实际效果后显式完成、送审或继续处理。

## 可选成果与版本绑定审查

需要可追溯审查时使用 `project_artifact`、`project_review`、`project_rework`。成果是按工作区边界登记的有界文本证据及字节哈希，不是无限文件扫描，也不将助手声明变成事实。审查逐条对应验收标准，可接受、返工或阻塞。修改文件、范围与依赖会影响审查证据新鲜度；证据过期不暗中重开已完成任务。

`project_worktree` 把 Git 任务工作副本绑定到当前执行尝试，不扩大其他工作区准入。子任务使用 `research`（只读）或 `general`（可写 / 开启宿主执行时受控 `code_run`），最终集成验证与交付验收由主代理负责。历史内部策略仅用于读取旧记录。

`project_validation` 可登记同会话无歧义的内部或供应商调用 ID，并规范保存内部 ID。它只接受与当前干净集成版本相符的成功执行证据；同会话后续 run 可登记原领取证据，跨会话及越界工作区拒绝。验证回执证明执行成功及所观察版本匹配，不证明脚本确实测试了改动。该 Git 审查链是可选能力，不是所有任务完成的前置条件。

## 控制与恢复

范围/控制修订使旧领取失效并推进版本，历史变更快照与运行/调用/审批记录不被抹除。新任务和执行要求项目 active；暂停不隐式恢复，已取消项目为终态。重启只恢复账本与绑定，不自动续跑。

默认领取与每轮项目摘要读取账本，不扫描全部 Git 或文件证据。项目账本是上下文，不是普遍完成门禁；活动子任务和未决效果仍由执行层门禁管理。成果、报告与审查都不能授予权限，不能据此重放副作用。

## 历史子任务报告

`subagent_wait(wait=false)` 可发现当前父会话早期 run 的委派，并返回 `parent_run_id`；`subagent_wait(delegation_id=..., view="output"|"evidence")` 在重开数据库后仍可分页读取持久报告和输出。读取不恢复 worker、不重放调用、不证明报告结论，跨会话拒绝。发送、取消等控制仍须当前 run 所有权；发现历史不授予控制权。
