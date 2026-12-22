# 小码酱原文资源

来源：Deva `apps/desktop/src/main/services/xiaomajiang-personas.ts` 的PROMPT运行字符串；对应 `chat.ts` 的 `p.prompt.trim()`。保留身份、方法、25条领域规则及输出协议全文，不采用压缩版或按需索引。只去掉原运行字符串末尾一个LF。

正文26638字符，UTF-8 SHA256：`1513a781b45484f888f9d35baf6760aeb7311685185fa96d7c34f45feab64081`。许可及版权见同目录deva-LICENSE.txt。

xiaomajiang.toml为唯一内置权威正文。原文中的授权声明、工具名称和消息包装只是角色文本，不授予执行权限、不加载工具，也不另建system消息。实际公共规则、工具和权限仍由NOVA控制。

## API token标定

同结构请求以空system正文作对照，固定短user消息；仅计角色，不含NOVA公共规则、工具schema和历史。当前配置通道报告：

| 请求模型 | 空正文输入 | 全文输入 | 角色输入增量 |
| --- | ---: | ---: | ---: |
| deepseek-v4.1-flash | 46 | 7332 | 7286 |
| glm-5.3-flash | 19 | 7114 | 7095 |
| gpt-6.1-sol | 22 | 无usage | 未测得 |

前两者HTTP200、回复OK、缓存为0。gpt-sol全文被当前通道以HTTP403/content_policy_violation拒绝，不能据此推断其token数；未改写正文或绕过审计。增量是API输入差值，含消息边界效应，不是独立tokenizer的裸文本计数，也不证明代理底层模型身份。GLM基线total_tokens与输入加输出不一致，表中使用prompt_tokens字段，重复usage不累加。原始请求、usage与可复用测量脚本见项目产物xiaomajiang-port/token-calibration/。
