# 模型、渠道与角色配置

> 展示用标识 `a_nthropic` 含干扰符；复制为实际配置键或值时去掉首字母后的下划线。链接中的 `%61` 是字母 `a` 的 URL 编码。

本文维护模型能力、协议、思考参数、备用链与角色绑定。日常操作见 [运行手册](USAGE.md)，凭证管理见 [凭证工具箱](credentials.md)。

## 角色与主模型绑定

角色库位于 `<config-dir>/personas/`，一个角色一个 TOML，仅显式导入，不扫描工作区。内置 `general` 为默认全能助手；另内置可选角色 `xiaomajiang`（完整工作协议，不自动压缩，长度需按实际窗口评估）。

```toml
id = "reviewer"
name = "审查者"
description = "示例角色"
prompt = "这里填写角色身份与工作偏好。"
# model = "review-profile" # 可选，引用当前配置目录中的模型 profile
```

```powershell
python -m nova personas import .\reviewer.toml [--replace]
python -m nova personas list | show <id> | default <id>
```

- **模型解析优先级**：显式 `--main-model` > 角色偏好 `model` > 全局 `[selection].main`。解析结果随会话持久化，修改配置不使已有会话漂移；恢复时传入不同角色或主模型会报错。
- 角色正文不授予工具权限，也不要写入密钥；正文修改于下一 run 生效，`/context` 可查看实际绑定与哈希。

## 渠道、模型能力与运行预算

`models.toml` 声明模型包络（`context_window` 为输入+输出上限，`max_tokens` 为单次输出上限），未写字段继承 `[defaults]`，`parameters` 按键合并：

```toml
# models.toml
[defaults]
context_window = 256000
max_tokens = 32768
timeout = 5
read_timeout = 600

[models.main_model]
channel = "gateway"
model_id = "your-model-id"
protocol = "oai_responses"
reasoning = { options = ["medium", "high", "max"], default = "high", values = { max = "xhigh" } }
```

- **发现与校验**：模型发现不自动跟随 HTTP 重定向；配置校验无网络、无凭证读取；`readiness` 仅表示结构完整，不代表上游连通。
- **预算分层**：主对话默认继承 `models.toml` 的 `max_tokens`（仅未声明时回退 4096），可由 `--max-tokens` 临时覆盖；`[compaction].max_tokens` / `output_reserve` 独立控制整理请求。主对话的 `context_trigger`（默认 80,000，可在模型卡片或角色中指定）上限为 `int((context_window - max_tokens - context_safety) * 0.85)`。这里扣除的是主对话的有效输出预留，不是 `[compaction]` 的 `output_reserve`。
- **配置边界**：`settings.toml` 顶层只放运行默认值（如 `run_timeout`、`max_steps`、`context_trigger`、`tool_batch_chars`、`tool_result_view`、`context_plugins`；仍兼容旧版 `context_profile` 与 `context_offset`），拒绝 `max_tokens`、`reasoning_effort`、`timeout`、`read_timeout`、`context_safety`、`no_usage`；密钥仅存 `channels.toml` 或凭证保险库。

## 传输协议与兼容选项

支持三种协议：`oai_chat`、`oai_responses`、`a_nthropic_messages`（原生协议需 `pip install -e ".[oai,native]"`）。三协议 HTTP 客户端均禁用重定向并限制连接池。

- **OAI Responses 会话缓存**：主会话自动携带由会话 ID 哈希派生的 `prompt_cache_key`（仍使用 `store=false` 客户端重发历史），提升上游缓存亲和性。
- **OAI Chat 思考回放**：流式与非流式响应中的 `reasoning_content` 随助手消息持久化，仅同协议/端点/模型来源回放；可选 `parameters.reasoning_placeholder` 为兼容端点补齐缺失推理字段，`reasoning_replay = false` 同时关闭回放与占位。
- **Messages 原生协议**：
  - 默认 SSE 收集（`parameters.stream = false` 走非流式）；同源 `thinking`/`signature`/`redacted` 块原样回放（`reasoning_replay = false` 可关闭）。
  - 兼容中转选项：`parameters.api_key_header` 支持 `x-api-key`（默认）/ `bearer` / `auto`；`base_url` 末尾带 `$` 按原样直连不拼 `/messages`；一次性辅助用途（`compaction`/`independent`）默认 `prompt_cache = false` 避免白付写缓存溢价；单轮遇上游 400 拒收 `effort` 或高 `max_tokens`（>8192）时在内存中自动降级自愈一次；跨协议切换自动消毒 `tool_call_id` 并清洗孤立代理对。
  - 配额耗尽（402 或余额不足型 429）归类为 `quota` 并立即切换备用链。

## 思考参数自动适配与方言覆盖

主调度器、会话恢复与独立请求器（`nova.model.independent`）共用 `model/thinking*.py` 编译器。公开 `model_id` 按厂家命名自动匹配协议方言，无需逐模型配置；显式 `parameters.thinking_format` 为高级覆盖。统一逻辑档位为 `none / minimal / low / medium / high / xhigh / max`（`none` 表示关闭意图）：

| `thinking_format` | 传输协议 | 编译字段与映射要点 |
|---|---|---|
| `openai` | Chat / Responses | `reasoning_effort` / `reasoning.effort`；`max → xhigh`，关闭为 `none` |
| `deepseek` | Chat / Responses / Messages | Chat `thinking.type` + 可选 `reasoning_effort`；Responses `reasoning.effort`（关 `none`）；Messages `thinking.type` + `output_config.effort`（不支持预算）。有效强度 `low/high/max`（`minimal→low`，`medium/xhigh→high`，`ultra→max`）；Chat 开启思考且带 tools 时须回放历史 `reasoning_content` |
| `qwen` / `qwen_omni` | Chat | 常规用 `enable_thinking` + 可选 `thinking_budget`；Qwen3.8 Omni Flash 用 `reasoning_effort`（`minimal/low→low`，`medium→medium`，`high/xhigh/max→xhigh`，关 `none`）；已核实 thinking-only 型号拒绝关闭 |
| `glm` | Chat | 5.2 用 `thinking.type` + `reasoning_effort`（`none/minimal` 关闭，`low..high→high`，`xhigh/max→max`）；5.3 支持 `low/high/max` 且不支持关闭（拒绝 `none`/off）；旧版仅开关 |
| `kimi` / `kimi_effort` | Chat | K2.5/K2.6 用 `thinking.type`（可选 `keep`）；K2 Thinking / K2.7 Code 不可关闭；K3 仅用 `reasoning_effort=low/high/max` 且不可关闭 |
| `gemini` | Chat 兼容 | `reasoning_effort` 或互斥 `extra_body.google.thinking_config`（`xhigh/max→high`；仅 2.5 Flash 支持预算 0 关闭）；不含 Gemini 原生协议 |
| `a_nthropic_budget` / `a_nthropic_adaptive` | Messages | 4.6+ Opus/Sonnet 用 `adaptive` + `output_config.effort`；旧型号按档位折算手动 `budget_tokens`（≥1024 且 `< max_tokens`）；关闭为 `disabled` |
| `none` | 三种协议 | 不发思考字段，拒绝显式开关/强度/预算 |

- 可选约束字段：`thinking_supports_off = false`、`thinking_budget_min` / `thinking_budget_max`。不支持的关闭、预算或字段混用在请求前报错，不静默伪造成功。
- 内部单次独立请求器 `nova.model.independent.IndependentRequester` 接收 `Thinking('off'|'on'|'effort'|'budget')`、独立 `timeout`/`deadline`/`first_timeout`/`stall_timeout`，不写主任务历史或自动重试。

## 模型备用链与运行默认配置

```toml
# settings.toml（顶层运行默认值须放在表之前）
run_timeout = 0
max_steps = 180
context_trigger = 80000

[selection]
main = "main_model"
compaction = "fast_compaction"

[fallback]
main = ["backup_model"]
compaction = ["backup_model"]
cooldown = 300

[compaction]
max_tokens = 4096
output_reserve = 4096
```

- **切换策略**：遇到连接、超时、服务端（含 520–524/529）、不完整流或 `Retry-After <= 10s` 的瞬态故障时，首选先执行 1 次快速原地重试以保护热 KV 缓存与签名思考链；鉴权（401/403）、配额（`quota`）、能力不匹配（`capability`）、超窗或长等待限流（`Retry-After > 10s`）直接切备用。可用性故障进入冷却（默认 300s）；仅当轮请求局部不匹配（如附图或临时超窗）只在本轮借道，不锁首选。
- **DSML 格式泄漏保护**：Chat/Responses 在无原生工具调用但正文疑似泄漏 DSML 标签时拒收并最多纠错 2 次（不占工具步数），第 3 次仍异常则以 `model_error:dsml_retry_exhausted` 失败并暂停队列。

## 桌面模型设置

左侧「模型」页按 **渠道 → 模型** 分层管理，支持搜索、编辑、删除与通道凭证一键迁入保险库；「用途与会话常用池」可绑定默认会话模型、上下文整理模型及文本/图像用途，调整上下文偏移与备用链。所有保存均经后端校验并原子替换对应 TOML 文件（并发版本不符时提示重载）；被引用的渠道或模型不可直接删除。

> 协议映射、思考方言与备用链逻辑均以离线测试/fixture 为基础验证，不替代特定第三方网关的实测兼容性。
