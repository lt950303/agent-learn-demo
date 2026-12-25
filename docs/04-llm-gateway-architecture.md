# LLM Gateway 架构设计

[错误处理场景](./05-llm-gateway-errors.md) · [功能截图](./06-llm-gateway-screenshots.md) · [完整设计方案与后续规划](./01-llm-gateway-design.md)

本文描述仓库当前实现。**网关负责一次模型调用。** 调用方给出服务商、模型和一条文本消息，网关选择上游协议、管理每次网络尝试，并交付统一的事件和最终结果。页面可以显示多轮问答，但每次只发送当前问题。

以 DeepSeek 为例，从 Flash 切到 Pro 时，网页只需换一个模型 ID。两个模型使用同一份服务地址和密钥，上游路径却从 `/chat/completions` 变成了 `/responses`。这处差异由网关内部处理，前端始终消费 `delta`、`done` 和 `error`。

## 1. 从调用方到上游

网关是一个可独立使用的 [Python 包](../packages/llm-gateway/pyproject.toml)。本项目把它装入 FastAPI 进程，Python 应用也可以直接导入 `llm_gateway`。图中箭头表示调用方向。

```mermaid
flowchart TD
    Web["Agent Lab · React"] -->|"POST /chat"| API["FastAPI · 请求与响应"]
    API --> Service["聊天服务 · 转换事件"]
    Service --> Provider
    Python["Python 调用方"] --> Provider
    subgraph Gateway["llm_gateway 进程内组件"]
        Provider["Provider · 选择模型"] --> Exec["Executor / EventStream"]
        Exec --> Policy["限流、超时与重试"]
        Exec -->|"model.api"| Adapter["Adapter · 协议转换"]
    end
    Adapter -->|"Chat Completions"| Flash["DeepSeek Flash"]
    Adapter -->|"Responses"| Pro["DeepSeek Pro"]
    Adapter -->|"Responses"| OpenAI["OpenAI 模型"]
```

| 层次 | 代码入口 | 职责 |
| --- | --- | --- |
| 浏览器 | [ModelPicker](../apps/web/src/ModelPicker.tsx)、[api.ts](../apps/web/src/api.ts)、[useChat](../apps/web/src/useChat.ts) | 加载目录，提交当前选择与消息，解析 SSE 或 JSON，记录每轮事件并支持停止 |
| HTTP 入口 | [请求模型](../apps/api/src/schemas/chat.py)、[聊天路由](../apps/api/src/api/chat.py)、[聊天服务](../apps/api/src/services/chat.py) | 校验输入，把网关事件转换为聊天事件，决定何时发送 HTTP 状态、如何交付结果以及如何响应断开连接 |
| 服务商与模型 | [providers.py](../packages/llm-gateway/src/providers.py)、[provider.py](../packages/llm-gateway/src/provider.py) | 根据服务端配置构建目录，校验默认模型和适配器映射，解析调用方指定的模型 |
| 执行控制 | [executor.py](../packages/llm-gateway/src/executor.py)、[limits.py](../packages/llm-gateway/src/limits.py)、[retry.py](../packages/llm-gateway/src/retry.py) | 为一次逻辑请求分配 ID，控制多次尝试，累计正文、耗时和用量，关闭上游连接 |
| 协议转换 | [adapters.py](../packages/llm-gateway/src/adapters.py)、[errors.py](../packages/llm-gateway/src/errors.py) | 组装厂商请求，解析上游 SSE，识别协议结束条件，将上游失败转成可展示的统一错误 |

另外两个读接口独立于聊天请求。[GET /api/providers](../apps/api/src/api/providers.py) 只返回厂商 ID、名称、默认模型和模型 ID 列表。[GET /api/health](../apps/api/src/api/health.py) 返回本地状态和默认模型。两者都只读本地配置，不验证上游连通性。

## 2. 为什么按模型选择协议

`create_provider(provider_id, env)` 先按厂商查工厂。工厂创建的 `Provider` 持有地址、密钥、默认模型、模型列表和适配器映射。`Provider.get_model()` 在该目录中查出 `Model`，执行器再用 `provider.adapters[model.api]` 找到对应实现。

| 服务商和内置模型 | `model.api` | 适配器与上游路径 | 正文来源 |
| --- | --- | --- | --- |
| DeepSeek · `deepseek-v4-flash` | `openai-completions` | `ChatCompletionsAdapter` → `/chat/completions` | `choices[0].delta.content` |
| DeepSeek · `deepseek-v4-pro` | `openai-responses` | `ResponsesAdapter` → `/responses` | `response.output_text.delta` 的 `delta` |
| OpenAI · `gpt-5.4`、`gpt-6.1-sol` | `openai-responses` | `ResponsesAdapter` → `/responses` | `response.output_text.delta` 的 `delta` |

DeepSeek Pro 与 OpenAI 复用 Responses 解析逻辑，各自使用所属厂商的地址和密钥。DeepSeek 工厂还会为两种适配器开启 `disable_thinking`，分别发送 `thinking.type=disabled` 或 `reasoning.effort=none`。

[应用配置](../apps/api/src/core/config.py)启动时读取 `apps/api/.env`，已有环境变量优先。变量和默认值见 [.env.example](../apps/api/.env.example)。`*_BASE_URL` 包含必要的版本路径，适配器追加协议路径。`*_API_KEY` 仅供服务端使用。`*_MODEL` 可指定默认模型，也可向该厂商目录追加一个自定义模型。自定义 DeepSeek 模型使用 Chat Completions，自定义 OpenAI 模型使用 Responses。

在仓库根目录执行以下命令即可离线核对内置路由。传入空配置可跳过本机的模型覆盖项，整个过程不发网络请求。

```sh
.venv/bin/python - <<'PY'
from llm_gateway import create_provider, provider_ids

for name in provider_ids():
    provider = create_provider(name, env={})
    for model in provider.models:
        adapter = provider.adapters[model.api]
        print(name, model.id, model.api, type(adapter).__name__)
PY
```

## 3. 一次流式请求的时序

下面以 `POST /chat` 选择 Flash 为例，展示一次正常结束的调用。请求中省略 `provider` 时使用 `deepseek`，省略 `model` 时使用该厂商的默认模型。`message` 去除首尾空白后必须有 1～2000 个字符。

```mermaid
sequenceDiagram
    participant Web as 浏览器
    participant API as FastAPI
    participant P as Provider
    participant S as EventStream
    participant A as Adapter
    participant U as 上游模型
    Web->>API: POST /chat，stream=true
    API->>P: events(message, model_id)
    P->>P: 查找模型
    P-->>API: 返回 EventStream
    API->>S: 等待首个对外事件
    S->>S: 校验配置，获取模型配额
    S->>A: 按 model.api 调用 stream
    A->>U: POST /chat/completions
    U-->>A: 首段正文
    A-->>S: AdapterEvent(text)
    S-->>API: delta
    API-->>Web: HTTP 200，首个 SSE 事件
    loop 后续正文
        U-->>A: 文本片段
        A-->>S: AdapterEvent(text)
        S-->>API: delta
        API-->>Web: SSE delta
    end
    U-->>A: finish_reason=stop 和 [DONE]
    A-->>S: stop_reason=stop
    S->>S: 关闭流，释放并发名额，缓存结果
    S-->>API: done
    API-->>Web: SSE done
```

这里有两个关键时点。

1. **创建流时先选模型。** 未注册的厂商或模型会同步抛出 `SelectionError`，HTTP 入口可以直接返回 400。创建流时已分配请求 ID 并开始计算总时限，直到第一次读取事件才校验密钥、申请配额和访问上游。
2. **读到首个对外事件才发送响应头。** 若首个事件是错误，API 返回非 2xx JSON。若已经发出正文，后续错误只能在 HTTP 200 的 SSE 中以 `error` 结束。详见[错误处理场景](./05-llm-gateway-errors.md)。

## 4. 两种交付方式共用一条事件流

内置适配器始终请求上游流式输出。`/chat` 的 `stream` 开关决定 FastAPI 如何把同一次调用交给客户端。

| 消费方式 | 读取方式 | 调用方得到什么 |
| --- | --- | --- |
| HTTP，`stream=true`（默认） | 逐个发送 SSE 事件 | 按序拼接 `delta.text`，用 `done` 或 `error` 判断结束 |
| HTTP，`stream=false` | `complete_chat()` 收集事件，再读已缓存的结果 | 一份 JSON，包含 `reply`、`events`、`request_id` 和 `stop_reason`，失败时还可包含部分正文和错误信息 |
| Python，`Provider.events()` | 异步迭代，或直接 `await stream.result()` | 同一条流的事件和最终 `GatewayResult`，可检查每次尝试 |
| Python，`Provider.stream()` | 异步迭代字符串 | 仅正文。失败时抛出异常，截断或请求工具时抛出 `incomplete_response` |

[types.py](../packages/llm-gateway/src/types.py) 定义了三个不同层次的数据。

- **`AdapterEvent`** 由适配器产生。推理或工具参数的进展可以重置空闲计时，但不进入正文。上游请求 ID 和用量只用于记录。
- **`GatewayEvent`** 交给调用方。正文为 `delta`，结束为 `done` 或 `error`。`done` 可能携带 `length` 或 `toolUse`，分别表示截断和工具请求。正常的 `stop` 在聊天事件中省略。
- **`GatewayResult`** 汇总正文、结束原因、错误、总耗时、首段正文耗时和 `attempts`。每个 `Attempt` 记录一次上游尝试。`result.usage` 只取最后一次尝试已知的用量。

一个 `EventStream` 同时只允许一个读取者。`result()` 会消费剩余事件，读完后再次调用会复用结果。Python 调用方如果可能提前退出循环，应使用 `async with provider.events(...) as stream` 确保释放资源。

## 5. 执行策略和能力边界

| 机制 | 当前行为 | 设计考虑 |
| --- | --- | --- |
| 隔离 | 默认执行器在进程内共享，按 `(provider.id, model.id)` 维护令牌桶和并发计数。默认每分钟补充 120 个令牌，容量 120，并发上限 8 | 重建 Provider 不会重置限额。不同进程的计数彼此独立 |
| 超时 | 首次有效进展和后续空闲各 60 秒，总时限 180 秒 | 总时限覆盖所有尝试和退避。心跳无法无限延长等待时间 |
| 重试 | 默认最多重试 3 次，要求尚无生成进展、错误暂时且可安全重放、等待时间符合预算 | 避免重复交付或重复生成。退避前释放并发名额，重试时重新获取，不重复扣速率令牌 |
| 取消 | HTTP 入口并行监听浏览器断开。网关关闭上游流，缓存 `aborted` 结果，任务取消继续向调用方传播 | 首段到达前、退避中和非流式聚合期间也能响应断开 |

当前内置目录只有 DeepSeek 和 OpenAI。代码中另有 `AnthropicMessagesAdapter` 和[协议测试](../tests/test_anthropic_adapter.py)，尚未注册到网页目录。每个模型绑定一种协议，失败时不会自动切换厂商或协议。当前 `/chat` 只接收文本，不管理历史、不接收工具定义，也不执行模型提出的工具调用。

新增同协议模型时，在[服务商工厂](../packages/llm-gateway/src/providers.py)补充模型与协议映射，再用[目录与路由测试](../tests/test_provider_api.py)验证地址、密钥归属和请求体。新增协议时，还要实现 `Adapter.stream()`，并在[协议事件测试](../tests/test_adapter_events.py)覆盖正文、终止、异常和缺失结束标记。重试与资源释放分别由[执行器测试](../tests/test_executor.py)和[连接生命周期测试](../tests/test_chat_lifecycle.py)验证。
