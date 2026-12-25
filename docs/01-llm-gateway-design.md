# LLM Gateway 设计方案

[项目学习路线](./02-project-learning-roadmap.md) · [第一阶段功能范围与验收](./03-phase-1-llm-gateway-scope.md)

**设计目标**是让 Python Agent 用同一套消息和事件调用 OpenAI、DeepSeek。Agent 可以直接使用异步库，外部应用也能通过 OpenAI Responses 或 Anthropic Messages 协议访问同一个网关核心。

先看一个例子。客户端用 Messages 协议请求 `openai-main` 总结一张工单，要求流式返回。网关用服务端保存的 OpenAI 凭证访问 Responses 接口，把上游文本增量转换为统一事件，再向客户端发出 Messages 事件。**入口协议决定客户端看见什么，模型配置和所需能力决定上游怎么调用。**

## 1. 一次调用在哪里结束

Gateway 接收一份包含历史消息的请求，交付一条助手消息或明确的失败结果。一次逻辑调用可以有多次网络尝试。请求成功后，如果模型提出工具调用，Gateway 把工具名、参数、调用 ID 和结束原因交给 Agent，这次模型调用就结束了。

例如用户要求解释 `hello.py`，模型提出读取文件。此时网关已完成第一次调用。Agent 检查权限、执行读取并把结果追加到历史，再发起第二次调用。前一次读文件的结果属于第二次请求的输入。**重试由网关管理，下一轮由 Agent 管理。**

| 谁负责 | 输入 | 输出和责任 |
| --- | --- | --- |
| Python 调用方或 HTTP 入口 | 模型名、消息、选项 | 形成统一请求。HTTP 入口另负责网关鉴权、请求解析、SSE 和错误格式 |
| 请求执行器 | 统一请求与调用上下文 | 固定模板版本和路由，协调限流、超时、重试、校验、观测和资源回收 |
| Provider 与出站 Adapter | 已选路由和统一请求 | 取上游凭证、转换请求，把厂商响应翻译为统一事件 |
| EventStream 与结果聚合器 | 按顺序到达的事件 | 维护内容块和用量，交付逐步更新或最终结果 |
| Agent | 最终助手消息 | 决定何时执行工具、追加结果、请求下一轮或停止 |

源码对照见 [pi 的单次模型调用](/Users/leiting/code-repo/pi-main/packages/ai/src/models.ts#L967)、[Agent 如何消费模型事件](/Users/leiting/code-repo/pi-main/packages/agent/src/agent-loop.ts#L390) 和 [Agent 如何处理工具请求](/Users/leiting/code-repo/pi-main/packages/agent/src/agent-loop.ts#L250)。

## 2. 统一数据模型

### 2.1 Message 表示谁说了什么

一份请求包含有序的消息。一条消息有角色和有序的内容块。**角色描述消息来源，内容块类型描述这部分信息的含义。** HTTP 入口接受的纯字符串可以在进入核心时转成一个文本块，后续模块只处理一种表示。

| 消息角色 | 本项目保留的内容 | 需要维持的关系 |
| --- | --- | --- |
| 系统 | 指令文本 | 首版只保留一份开头的系统指令，防止模板和显式指令重复注入 |
| 用户 | 文本块 | 多轮消息保持原有顺序，由调用方带齐历史 |
| 助手 | 文本块、工具调用块 | 一条消息可以先解释意图，再请求一个或多个工具 |
| 工具结果 | 结果文本、工具名、调用 ID、错误标记 | 每条结果对应一次工具调用。同名工具靠 ID 区分 |

例如助手先说“我来读取文件”，再请求读取 `hello.py`。这是一条含两个块的助手消息。读到的文件内容属于下一条工具结果消息。只有工具声明时，模型知道可以做什么。收到工具结果后，模型才知道执行发生了什么。

pi 的 [内容块](/Users/leiting/code-repo/pi-main/packages/ai/src/types.ts#L455)、[消息联合类型](/Users/leiting/code-repo/pi-main/packages/ai/src/types.ts#L691) 和 [上下文归一化](/Users/leiting/code-repo/pi-main/packages/ai/src/utils/transcript.ts#L30) 是参考。Python 首版先支持文本和函数工具，预留独立的推理内容类型，避免推理片段混入正文。多模态和对话中途动态增删工具留到以后。

### 2.2 一份数据由谁持有

| 对象 | 保存什么 | 生命周期 |
| --- | --- | --- |
| ModelSpec | 真实模型 ID、服务商、可用协议、能力和上下文限制 | 启动时注册，只读共享 |
| LLMRequest | 公开模型名、消息历史、工具声明、输出上限、采样选项、输出约束、可选模板引用和变量 | 一次逻辑调用的输入 |
| CallContext | 请求 ID、调用方、入口协议、返回方式、截止时间、取消状态、选定路由、具体模板版本 | 一次逻辑调用，重试时保留 |
| Attempt | 尝试序号、上游请求 ID、计时、用量、故障原因 | 每次访问上游单独创建 |
| LLMEvent | 事件种类、内容块索引及对应增量或终态数据 | 一次有序更新 |
| LLMResponse | 最终助手消息、实际模型、结束原因、用量、请求 ID，失败时带统一错误 | 一次逻辑调用的最终结果 |

建议 Python 内部用只读数据类表达配置和事件，用带类型标签的联合类型区分不同消息和事件。协议字段的校验放在边界。每次尝试的可变状态只由自己的聚合器维护，禁止让并发请求共享正在生成的消息。

## 3. Provider、Model、Adapter 如何协作

### 当前实现 · 先选服务商，再选模型

调用方只需提供服务商 ID 和该服务商下的模型 ID 就能指定路由。以 `deepseek / deepseek-v4-flash` 为例，实际调用依次经过三步。

1. [create_provider](../packages/llm-gateway/src/providers.py) 查找并调用 `deepseek_provider` 工厂函数，组装地址、凭证、模型目录和可用的适配器。pi 也用 [deepseekProvider](/Users/leiting/code-repo/pi-main/packages/ai/src/providers/deepseek.ts#L6) 创建 Provider 对象。
2. [Provider.get_model](../packages/llm-gateway/src/provider.py) 只在当前服务商下找 `deepseek-v4-flash`。和 [pi 的 Model](/Users/leiting/code-repo/pi-main/packages/ai/src/types.ts#L879) 一样，模型描述包含协议标识。本例的 `model.api` 是 `openai-completions`。
3. `Provider.events` 创建事件流，[执行器](../packages/llm-gateway/src/executor.py)通过 `provider.adapters[model.api]` 选择 [ChatCompletionsAdapter](../packages/llm-gateway/src/adapters.py)，由它编码请求和解析回复。替换为 Responses 实现时，调用方仍按相同方式接收文本。

**策略模式体现在哪里？** `Model` 提供选择依据，执行行为由实现统一 `stream` 接口的对象提供。对 Provider 来说，这些对象是可替换的策略。对不同的厂商协议来说，它们承担适配器的职责。pi 的 [createProvider](/Users/leiting/code-repo/pi-main/packages/ai/src/models.ts#L1148) 既支持绑定单一实现，也支持[按 model.api 分发](/Users/leiting/code-repo/pi-main/packages/ai/src/models.ts#L1195)。Python 版统一走查表路径。

可从[离线测试](../tests/test_provider.py)验证两个边界。同一服务商的模型 A、B 可以分别命中两个适配器。不同服务商即使都注册了名为 `shared` 的模型，也只会在各自目录中查找。模型或服务商拼错时，网关在发送请求前返回错误。

### 当前实现 · 同一服务商的不同模型使用不同协议

在[离线示例](../README.md#同一服务商按模型切换协议)中，[deepseek_provider](../packages/llm-gateway/src/providers.py) 为两个模型提供相同的地址和凭证。[Flash](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/) 通过 Chat Completions 发送 `messages` 和 `thinking.type=disabled`，[V4 Pro](https://api-docs.deepseek.com/api/create-response/) 通过 Responses 发送 `input` 和 `reasoning.effort=none`。两个适配器都向上游请求流式文本，客户端选择一次性返回时，服务层聚合这条流。

### pi 如何接入聚合服务商

聚合服务商可以提供多家厂商的模型。pi 在[内置服务商列表](/Users/leiting/code-repo/pi-main/packages/ai/src/providers/all.ts#L135)中分别注册 OpenRouter 和 GitHub Copilot。选中 OpenRouter 时，pi 使用 OpenRouter 的凭证，在它的目录中查找完整模型 ID，例如 `openai/gpt-5.4`。前缀 `openai/` 是该 ID 的一部分，请求仍然发给 OpenRouter。

- [OpenRouter 的目录生成规则](/Users/leiting/code-repo/pi-main/packages/ai/catalog/sources/openrouter.ts#L73)将 `anthropic/` 或 `~anthropic/` 开头且不以 `:batch` 结尾的聊天模型分配给 Messages，其余走 Chat Completions。[OpenRouter Provider](/Users/leiting/code-repo/pi-main/packages/ai/src/providers/openrouter.ts#L32) 注册这两种聊天实现。
- [GitHub Copilot 的规则](/Users/leiting/code-repo/pi-main/packages/ai/catalog/providers/github-copilot.ts#L58)将匹配的 Claude 4、5 系列分配给 Messages，将 GPT 等模型分配给 Responses，其他聊天模型使用 Chat Completions。[GitHub Copilot Provider](/Users/leiting/code-repo/pi-main/packages/ai/src/providers/github-copilot.ts#L65) 注册三种聊天实现。

这两家服务商在生成目录时分别决定 `model.api`，运行时共用[按协议查表的逻辑](/Users/leiting/code-repo/pi-main/packages/ai/src/models.ts#L1195)。本项目当前只注册 DeepSeek 和 OpenAI。

### 后续设计 · 同一模型有多条候选协议

下表和后面的别名、按能力选择协议是后续目标。当前每个模型只绑定一个协议，HTTP 入口为 `/chat`。

| 概念 | 回答的问题 | Python 设计 |
| --- | --- | --- |
| ModelSpec | 具体能调用哪个模型、支持什么 | 按上游协议列出流式、工具、JSON 对象、JSON Schema 等能力，保留输入输出限制 |
| Provider | 去哪里调用、使用谁的凭证 | 管理可信服务地址、凭证解析、连接复用、可用协议与服务商差异 |
| 出站 Adapter | 这个协议如何发送请求和解释响应 | 用统一的异步接口约定请求转换、增量解析、结束原因、用量与异常映射。同一协议实现可供多家服务商使用 |
| Registry | 已经配置了哪些对象 | 管理模型别名、规范化模型、Provider 和适配器。启动时检查重名与失效引用 |
| Router | 本次选哪条路径 | 精确查找模型，排除能力不足的协议，按优先级选择，产出固定路由 |
| 入口 Adapter | 客户端如何表达请求和接收结果 | 将各自的 HTTP 请求转换为统一请求，把统一事件或结果编码回原协议 |

在 pi 中，[模型上的 api](/Users/leiting/code-repo/pi-main/packages/ai/src/types.ts#L879) 是协议标识。[createProvider](/Users/leiting/code-repo/pi-main/packages/ai/src/models.ts#L1148) 可以绑定单一实现，也能按标识查表分发。Python 版将同一公开模型的多条可选路由放入目录，增加能力筛选和面向客户端的入口转换。

### 示例路由表

下表是本项目的目标配置。`openai-main` 和 `ds-fast` 是示例别名。真实模型 ID 和各协议能力在接入时按账号可用情况配置并验证。

| 客户端入口 | 模型别名 | 普通文本的上游 | 客户端收到 |
| --- | --- | --- | --- |
| Responses | `openai-main` | OpenAI Responses | Responses |
| Messages | `openai-main` | OpenAI Responses | Messages |
| Responses | `ds-fast` | DeepSeek Responses | Responses |
| Messages | `ds-fast` | DeepSeek Messages | Messages |

1. 入口若使用公开别名，先将其展开为服务商 ID 和该服务商下的模型 ID。先选服务商，再在其目录中查找模型。未知别名返回 404。
2. 在该模型的候选协议中筛选能力。例如请求要求 JSON Schema，而目录中只有 Responses 路由通过了该能力的验证，即使入口是 Messages，也选择 Responses。
3. 多条合格路径优先匹配入口协议。进程内调用使用配置的默认优先级。所有路径都不合格时返回 400，指出不支持的字段，避免静默丢弃约束。
4. 本次请求固定模型、协议、模板版本和限流键。重试不会更换模型。客户端只提交网关凭证，出站鉴权只使用服务端配置。

**与本地 pi 的区别**　本地 [OpenAI Provider](/Users/leiting/code-repo/pi-main/packages/ai/src/providers/openai.ts#L9) 的对话接口采用 Responses，[DeepSeek Provider](/Users/leiting/code-repo/pi-main/packages/ai/src/providers/deepseek.ts#L6) 采用 Chat Completions。本项目计划给 DeepSeek 注册 Responses 和 Messages 两条路径。Anthropic Messages 在这里指协议，第一阶段的上游服务商只有 OpenAI 和 DeepSeek。

## 4. 统一事件流

### 4.1 从两种上游协议得到同一组事件

以助手回答“已退款”为例。上游分两次送来“已”和“退款”，直到最后才能确认整次响应是否完整。

| 统一事件 | 本次示例 | 聚合器的动作 |
| --- | --- | --- |
| `start` | 调用已开始 | 初始化本次响应。此时还没有正文 |
| `text_start` | 打开第 0 个内容块 | 创建空文本块 |
| `text_delta` | 先“已”，再“退款” | 按块索引分别追加两段增量，首次可见正文触发计时 |
| `text_end` | 第 0 块完整文本为“已退款” | 确认块内容，避免把整段文字重复追加 |
| `usage` | 收到输入输出计数 | 更新已经上报的字段。实际可能在开始、中途或结束时多次出现 |
| `done` | 已确认正常停止、达到长度上限或请求工具 | 缓存通过必要校验的结果。调用方仍需查看结束原因 |
| `error` | 另一种结局，如中途断流 | 保存错误、已知用量和部分内容，禁止继续发出成功终态 |

Responses 的 [文本增量](/Users/leiting/code-repo/pi-main/packages/ai/src/api/openai-responses-shared.ts#L750) 与 Messages 的 [文本增量](/Users/leiting/code-repo/pi-main/packages/ai/src/api/anthropic-messages.ts#L927) 都会变成 `text_delta`。pi 的 [事件定义](/Users/leiting/code-repo/pi-main/packages/ai/src/types.ts#L844) 携带共享的实时消息 `partial`。Python 版建议使用不可变增量，另加独立的 `usage` 事件，避免后续更新改变早先记录的事件。

### 4.2 EventStream 怎样同时支持两种消费方式

pi 的 [EventStream](/Users/leiting/code-repo/pi-main/packages/ai/src/utils/event-stream.ts#L26) 由生产者推送事件，内部维护队列、等待者和最终结果。[complete](/Users/leiting/code-repo/pi-main/packages/ai/src/models.ts#L988) 等待同一条流的结果。Python 版借鉴这个对外约定，内部采用异步迭代器按需拉取。

- **流式调用**由消费者逐个读取事件。每个事件先更新同一个结果聚合器和计时记录，再交给调用方。读到终态后，可直接取出缓存的结果。
- **非流式调用**由获取结果的操作主动把事件读到终态，只交付最终结果。若仅等待一个没有生产者驱动的结果，生成过程就不会开始。
- **单次消费**意味着每条流只允许一个读取者。日志、计时、聚合都挂在同一条处理路径上。读取中拒绝第二个独立消费者，结束后重复查看结果不会再次调用模型。

每次调用只交付一个终态。准备失败可以直接失败。文本块结束、网络连接关闭都不足以证明整条消息已完成。缺少协议终态时，按断流处理。参考 [Responses 的终态检查](/Users/leiting/code-repo/pi-main/packages/ai/src/api/openai-responses-shared.ts#L841) 和 [Messages 的终态检查](/Users/leiting/code-repo/pi-main/packages/ai/src/api/anthropic-messages.ts#L685)。

### 4.3 HTTP 入口怎样交付结果

上游统一按流式读取。客户端选择 `stream=false` 时，入口将最终消息一次性编码为 Responses 的 `output` 或 Messages 的 `content`。选择 `stream=true` 时，入口用 `text/event-stream` 交付 SSE，按协议的事件边界解析和编码，处理拆包、粘包和跨包的中文字符。响应 ID、内容块索引和事件次序在整次响应中保持一致。

| 时机 | Responses 客户端 | Messages 客户端 |
| --- | --- | --- |
| 开始 | `response.created`、`response.in_progress` | `message_start` |
| 文本块打开 | `response.output_item.added`、`response.content_part.added` | `content_block_start` |
| 新增文字 | `response.output_text.delta` | `content_block_delta` |
| 文本块关闭 | `response.output_text.done`、`response.content_part.done`、`response.output_item.done` | `content_block_stop` |
| 正常结束 | `response.completed` | 含结束原因的 `message_delta`，再发 `message_stop` |
| 达到输出上限 | `response.incomplete` | 用 `max_tokens` 标明截断，再结束消息 |

这是单文本块的示例。按下游写入速度拉取上游事件，限制缓冲区和累计正文大小。消费者主动停止或客户端断开时，关闭上游响应流，取消等待并释放并发名额。

## 5. 工具调用与结构化输出

两者都会遇到分段到达的 JSON，但用途不同。工具参数描述模型希望执行的动作，结构化正文是交给业务方的结果。分别收集、分别校验，禁止把参数拼进正文。

### 5.1 工具调用如何往返

1. 调用方提交工具名称、描述和参数约束。出站适配器转换成上游的工具声明。
2. 模型可能在同一条助手消息里提出多个调用。为每个调用维护独立的块索引、调用 ID、名称和参数缓冲区。用 `toolcall_start`、`toolcall_delta`、`toolcall_end` 表达过程。
3. 到块结束才解析完整参数。解析失败要保留明确的参数错误，不能用空参数冒充合法调用。未完成的参数、断流或被截断的消息均不可交给执行端运行。
4. 消息完整且含可用工具调用时，结束原因记为 `toolUse`。Agent 再检查工具是否存在、参数是否满足约束、调用是否获准。工具执行结果通过原调用 ID 回填下一次请求。

在 Responses 中，工具结果关联函数调用的 `call_id`，要与输出条目自身的 ID 区分。Messages 把工具结果放在用户侧的 `tool_result` 块里，关联 `tool_use_id`。这两种表示在核心中都对应同一种工具结果消息。参见 [Responses 工具结果转换](/Users/leiting/code-repo/pi-main/packages/ai/src/api/openai-responses-shared.ts#L453) 和 [Messages 工具结果转换](/Users/leiting/code-repo/pi-main/packages/ai/src/api/anthropic-messages.ts#L1538)。

### 5.2 怎样保证 JSON 结果可靠

两个 HTTP 入口共用网关扩展字段 `response_format`。也可使用 Responses 的 `text.format` 或 Messages 的 `output_config.format` 表达支持的原生约束。同一请求同时给出原生约束和扩展字段时返回 400。核心只保留一个有效的输出约束。

| 约束 | 交付成功的条件 | 工单分类示例 |
| --- | --- | --- |
| `json_object` | 完整正文严格解析为单个 JSON 对象 | 结果必须是对象，带解释文字或 Markdown 围栏都会失败 |
| `json_schema` | 完整正文通过声明的 JSON Schema | “类别”必填且只能是“退款”“物流”“其他”之一 |

请求前检查 Schema 有效性和模型能力。若同时声明工具和结构化输出，先确认选定路由能同时表达两项要求。遇到 `toolUse` 结束原因，只检查工具调用是否完整、参数能否解析。该轮可没有正文，也可有一句说明。待 Agent 带回工具结果并再次请求最终回答时，继续传入输出约束。

在交付最终回答前，只校验可见正文。拒答、截断、空白、非法 JSON 和字段不匹配都不能标记为结构化成功，分别保留原因。

流式输出的片段可能暂时无法解析。**只有收到通过校验的成功终态，拼接的正文才能作为业务结果使用。** 校验失败时终止为错误。需要在交付任何内容前保证合法的调用方使用非流式模式。

## 6. 提示词如何存储、发布与回滚

参考 pi 的 [模板加载及单次替换](/Users/leiting/code-repo/pi-main/packages/coding-agent/src/core/prompt-templates.ts#L92)。模板持久化、命名变量和版本管理由本项目扩展。

| 对象 | 内容 | 规则 |
| --- | --- | --- |
| 模板版本 | 模板名、版本号、系统指令、变量定义、创建时间 | 已发布版本只读，修改产生新版本 |
| 发布别名 | 模板名、别名、目标版本 | 发布或回滚时原子切换，只指向同一模板的已发布版本 |
| 调用记录 | 原始引用、解析出的版本号 | 可追踪一次调用实际使用的模板 |

调用方使用 `prompt_ref` 和 `variables`。引用 `ticket-summary@7` 表示固定版本，引用 `ticket-summary@prod` 表示在本次请求开始时解析发布别名。例如将“语言”填成“中文”，得到“用中文概括这张工单”。模板只生成系统指令，工单原文放在用户消息。首版模板与显式系统指令互斥。

只替换已声明的变量一次。缺失、多余或类型错误都在调用前拒绝。若首次尝试收到 503，等待重试期间 `prod` 已由第 7 版指向第 8 版，本次仍使用已渲染的第 7 版。下一次请求才会使用第 8 版。

## 7. 用量与延迟如何统计

每次逻辑请求生成一个请求 ID，关联零到四条上游尝试记录。请求记录包含模型别名、实际路由、模板版本、交付方式、终态、错误码、总耗时和尝试次数。尝试记录包含上游请求 ID、序号、等待时间、执行时间和已知用量。默认不存密钥、提示词、变量值和模型正文。

### Token 分类

| 统计项 | 合并规则 |
| --- | --- |
| 普通输入、缓存读取、缓存写入 | 三项互斥。上游输入总数已包含缓存时，先扣除其中的缓存项 |
| 总输出、推理明细 | 推理 Token 是总输出的子集，只做分类展示 |
| 总 Token | 普通输入、缓存读取、缓存写入和总输出合计 |
| 完整度 | 区分完整、部分上报、未知。缺失字段保留已有值，未知值不得当成零 |

例如输入总数 1,000，缓存读取 600，缓存写入 0，输出 200，其中推理 80。普通输入是 400，总量是 **1,200**。同一次尝试中累计输出依次上报 20、50、80，最终记 80。重试之间独立计量，对客户端报告最终结果的用量，内部按尝试汇总已知消耗，避免再叠加请求汇总值。

参见 [pi 的 Usage](/Users/leiting/code-repo/pi-main/packages/ai/src/types.ts#L485)、[Responses 缓存扣除](/Users/leiting/code-repo/pi-main/packages/ai/src/api/openai-responses-shared.ts#L675) 和 [Messages 累计用量更新](/Users/leiting/code-repo/pi-main/packages/ai/src/api/anthropic-messages.ts#L1005)。

### 首 Token 延迟与总延迟

pi 的 [first_chunk](/Users/leiting/code-repo/pi-main/packages/ai/src/telemetry.ts#L157) 关注首个统一事件。[取得响应时的 start](/Users/leiting/code-repo/pi-main/packages/ai/src/api/openai-responses.ts#L226) 可能早于正文。本项目用单调时钟，以**第一段非空可见正文到达网关**近似首 Token。响应头、心跳、角色、推理和工具参数均不触发该指标。只有工具调用且没有正文时，首 Token 延迟留空。

| 指标 | 计时区间 | 示例 |
| --- | --- | --- |
| 单次尝试首 Token 延迟 | 本次上游尝试开始到收到首段正文 | 第 100 毫秒开始尝试，第 520 毫秒收到正文，耗时 420 毫秒 |
| 请求首 Token 延迟 | 网关收到请求到收到首段正文，含准备与重试 | 520 毫秒 |
| 流式首段发出延迟 | 网关收到请求到向客户端发出首段正文 | 525 毫秒，非流式留空 |
| 总延迟 | 网关收到请求到交付结束、失败或取消 | 1,900 毫秒 |

## 8. 统一错误、重试与按模型限流

### 当前文本接口的实现

[错误分类](../packages/llm-gateway/src/errors.py)结合厂商错误码、错误类型、HTTP 状态和少量特征短语。上游原文仅用于分类，对外返回预设安全文案。每个 HTTP 错误最多收集 8 KiB 供解析。公开文案之外，Python 调用方还能读取 `source`、`upstream_status`、`upstream_code`、`transient`、`safe_to_replay` 和 `retry_after` 等信息。

| 场景 | 当前行为 |
| --- | --- |
| 上游 429 | 识别 `insufficient_quota` 等额度错误，停止重试。临时限流按剩余时间和重试次数处理 |
| 连接失败和过载 | 建连超时、可恢复的连接故障、临时 429、503、529 可重试。TLS 证书失败、写入或读取超时、普通 500、流内错误和已开始生成的请求不自动重放 |
| 协议结束 | Chat Completions 要求 `[DONE]`，兼容只发正文和 `[DONE]` 的服务。Responses 检查终态和嵌套状态。Messages 检查 `stop_reason` 和 `message_stop` |
| 输出上限 | `length`、`incomplete.max_output_tokens`、`max_tokens` 统一映射到 `length`。截断保留正文，上层可决定是否续写 |
| 拒答或过滤 | Responses 的拒答增量作为文本交付。Messages 的 `refusal` 和显式内容过滤分别标记为 `refusal` 和 `content_filtered` |
| 上下文 | 显式超窗为 `context_overflow`，请求体过大为 `request_too_large`。手工配置 `Model.context_window` 且有用量时，结果还会提示输入超窗或窗口几乎占满且零输出的截断。内置模型未预填窗口大小 |
| 工具和输出校验 | 适配器检查工具参数是否完整、能否解析为 JSON 对象。Python 可传 `validate_output` 同步函数检查正常结束的完整文本，返回假值或抛出 `ValueError` 时得到 `invalid_output`。工具声明、执行和自动续写仍由后续阶段处理 |

[默认策略](../packages/llm-gateway/src/limits.py)对每个服务商与模型组合设置容量 120、每分钟补充 120 次的令牌桶和 8 个并发名额。建连时限 10 秒，首段有效输出和连续空闲时限各 60 秒，总时限 180 秒。[重试](../packages/llm-gateway/src/retry.py)最多 3 次，优先使用 `retry-after-ms` 或 `Retry-After`，单次等待超过 60 秒或达到剩余预算时直接结束。默认退避基数为 0.5 秒，每次翻倍并乘以 0.75 到 1 之间的随机系数。上游 `x-should-retry: false` 禁止重放。

Python 需要自定义策略时，可在应用启动时创建 `Executor(ExecutionPolicy(max_retries=1, max_concurrency=4))`，在多次 `provider.events(..., executor=executor)` 调用之间复用。每个执行器独立计数。请求结果与各次尝试记录保存在 `stream.result()` 的返回值中，[执行器](../packages/llm-gateway/src/executor.py)同时通过 INFO 日志输出耗时、用量和错误码等诊断信息。

### 规划中的多协议 HTTP 入口

下表适用于后续的 Responses 和 Messages 入口。现有 [`/chat`](../README.md#聊天接口) 对本地服务商或模型选错保留 HTTP 400，参数校验失败保留 422。上游配置缺失对应 500，临时限流对应 429，超时对应 504。

统一错误保存错误码、来源、可公开说明、请求 ID 和是否属于临时故障。Python 调用方读取同一套错误信息，HTTP 入口转换为各自协议要求的错误体。下表的 HTTP 状态适用于响应尚未提交时。

| 故障 | HTTP 与内部错误码 | 处理 |
| --- | --- | --- |
| 请求或模板变量无效、模型能力不足 | 400 · `invalid_request`、`unsupported_feature` | 调用前拒绝，说明相关字段 |
| 网关身份或权限错误 | 401 / 403 · `authentication_failed`、`permission_denied` | 直接拒绝 |
| 模型或模板版本不存在 | 404 · `model_not_found`、`prompt_not_found` | 直接拒绝 |
| 本地模型超限 | 429 · `model_rate_limited` | 返回可用的等待提示，不发上游请求 |
| 上游临时限流 | 429 · `upstream_rate_limited` | 有剩余时间且允许重放时退避 |
| 上游凭证失效或额度耗尽 | 502 · `upstream_auth_failed`、`upstream_quota_exhausted` | 停止并记录内部原因 |
| 建连失败、临时 408 或 5xx | 502 / 503 · `upstream_unavailable` | 仅对可安全重放的临时故障重试 |
| 超过总截止时间 | 504 · `deadline_exceeded` | 取消本次调用 |
| 协议异常、断流或无效输出 | 502 · `invalid_upstream_response`、`stream_interrupted`、`invalid_output` | 记录失败，默认不重放 |
| 客户端断开 | 内部记录 `client_cancelled` | 停止上游和退避，释放资源 |

**重试由请求执行器统一管理。** 首次尝试之外最多重试 3 次，合计最多 4 次。关闭底层 SDK 的隐式重试。优先遵守上游的 `Retry-After`，否则使用带随机抖动的指数退避。预算不足、已取消或无法判断上游是否已执行时停止重放。参考 [pi 的可取消重试](/Users/leiting/code-repo/pi-main/packages/ai/src/utils/provider-retry.ts#L61)。

**超时与首 Token 统计分开。** 分别限制建连、等待首段有效输出、连续空闲和请求总时长。收到正文、有效推理增量、工具调用信息或参数片段都说明生成已开始，可以解除首段输出等待。仅收到响应头或心跳时继续等待。只有可见正文触发第 7 节的首 Token 指标。

**交付之后不能从头再发。** HTTP 请求尽量先完成校验、限流和上游建连再提交响应。一旦已提交 HTTP 状态，或已向进程内调用方交付事件，就禁止自动重放。已开始的 SSE 若遇故障，只能在连接仍可写时发送协议错误事件并结束。日志按实际终态记录失败。

**配额按服务商和真实模型 ID 隔离。** 同一模型的多个别名、入口和出站协议共享额度。首版使用进程内令牌桶限制请求频率，另设并发上限。一次逻辑请求扣一次频率额度，每次网络尝试单独占用并发名额。退避前先释放，重试重新申请。成功、失败、取消和提前停止消费都执行资源清理。

## 9. Python 首版落地选择

建议先用异步迭代器、只读数据类和模拟 Provider 验证核心。真实上游接入时复用异步 HTTP 连接池，HTTP 入口再考虑 FastAPI 与 Pydantic。用 SQLite 保存模板版本和请求记录，在单进程中验证限流。以上是实现建议，学习顺序和完成条件见[第一阶段功能范围](./03-phase-1-llm-gateway-scope.md)。
