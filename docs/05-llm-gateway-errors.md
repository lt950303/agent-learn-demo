# LLM Gateway 错误处理场景

[架构设计](./04-llm-gateway-architecture.md) · [功能截图](./06-llm-gateway-screenshots.md) · [限流日志示例](./images/llm-gateway/07-rate-limit.png) · [断流日志示例](./images/llm-gateway/08-interruption.png)

排查一次对话失败时，先在网页的「事件日志」里找到该轮的 `code` 和 `request_id`，再看有没有收到正文。**即使 `POST /chat` 返回 HTTP 200，流仍可能以 `error` 结束。** 排查限流时也要区分两侧的状态码。上游若用 429 报告额度耗尽，网关会返回 502 和 `upstream_quota_exhausted`。

## 1. 客户端会收到什么

| 失败时机 | `/chat` 的响应 | 客户端应如何处理 |
| --- | --- | --- |
| 请求字段或模型选择无效 | 两种模式都返回非 2xx JSON，包含 `code`、`detail`、`request_id` | 修正请求后再发送。此时尚未请求模型 |
| 默认流式模式，首个对外事件就是错误 | 等待允许的自动重试结束后返回非 2xx JSON，可能带 `retry_after` | 先检查 HTTP 状态。按 JSON 解析错误，避免把响应当成 SSE |
| 已经发送 SSE 正文片段 | HTTP 200 保持不变。最后一帧为 `type: "error"`，提示在 `text` 字段里，不再发送 `done` | 保留所有 `delta`，单独展示错误提示，标识回复不完整 |
| `stream: false`，已进入网关执行阶段 | 失败时返回非 2xx JSON，除错误信息外还带 `reply`、`events`、`stop_reason` | `reply` 可能为空或只包含部分正文。按 `events` 展示时不要再追加一次 `reply` |

以下示例使用本地测试客户端和模拟的 DeepSeek 上游，实际请求 ID 已替换为 `<id>`。接口在响应头 `X-Request-ID` 中返回相同的 ID。

### 场景 A · 上游要求等待 90 秒

上游返回 429 和 `Retry-After: 90`。等待时间超过网关单次退避上限，网关直接向流式客户端返回 HTTP 429、`Retry-After: 90` 和下面的 JSON。

```json
{
  "detail": "DeepSeek 请求过于频繁，请稍后重试。",
  "code": "upstream_rate_limited",
  "request_id": "<id>",
  "retry_after": 90.0
}
```

### 场景 B · 收到“第一步”后连接中断

Chat Completions 上游发送一段正文后直接关闭连接，缺失 `[DONE]`。流式客户端收到 HTTP 200 和两个 SSE 事件。

```text
data: {"type":"delta","text":"第一步"}

data: {"type":"error","text":"DeepSeek 连接中断，回复可能不完整。","stop_reason":"error","code":"stream_interrupted","request_id":"<id>"}

```

同样的上游行为在关闭「流式输出」时对应 HTTP 502。此时服务端已经读取了整个事件序列，能在发送响应前确定状态码。

```json
{
  "reply": "第一步",
  "events": [
    {"type": "delta", "text": "第一步"},
    {"type": "error", "text": "DeepSeek 连接中断，回复可能不完整。", "stop_reason": "error", "code": "stream_interrupted", "request_id": "<id>"}
  ],
  "stop_reason": "error",
  "request_id": "<id>",
  "code": "stream_interrupted",
  "detail": "DeepSeek 连接中断，回复可能不完整。"
}
```

响应格式由 [HTTP 路由](../apps/api/src/api/chat.py)和[聊天服务](../apps/api/src/services/chat.py)决定。前端的 [requestChat](../apps/web/src/api.ts) 把这两种中断都转换成 `delta → error`。如果浏览器与本地 API 之间断开，连结束事件也没有收到，[useChat](../apps/web/src/useChat.ts) 会提示“连接中断，请检查本地服务后重试。”，这时可能没有网关错误码。

## 2. 按错误码定位问题

以下表格的 **HTTP** 均指 `/chat` 仍能选择响应状态时返回给客户端的状态码。上游 HTTP 状态单列在触发条件中。SSE 一旦开始，后续失败按场景 B 处理。

### 本地校验、配置和限流

| 错误码 | HTTP | 触发条件与排查方法 |
| --- | --- | --- |
| `invalid_request` | 422 | 检查 `message` 去掉首尾空白后是否为 1～2000 个字符，以及是否传入未知字段、空的服务商或模型 ID |
| `unsupported_feature` | 422 | 请求带有 `tools`、`images` 或 `response_format`。当前接口只接收文本对话 |
| `provider_not_found` / `model_not_found` | 400 | 服务商未注册，或模型不属于所选服务商。重新读取 `GET /api/providers`，按目录中的组合发送 |
| `configuration_error` | 500 | 所选服务商的密钥缺失或格式无效，或基础地址不合法。检查服务端环境变量和 `apps/api/.env`，修改后重启。基础地址须有 HTTP(S) 协议和主机，不能带凭据、查询串或片段 |
| `model_rate_limited` | 429 | 同一执行器按服务商与模型组合限流，默认每分钟补充 120 个令牌，最多同时执行 8 次。令牌不足时返回建议等待时间。并发已满时立即拒绝，调用方可等已有请求结束后重试 |
| `internal_error` | 500 | 适配器执行期间出现未预期异常。用请求 ID 在服务端查找 `adapter_failure` 及异常类型 |

校验入口见 [ChatRequest](../apps/api/src/schemas/chat.py)、[服务商工厂](../packages/llm-gateway/src/providers.py)、[Provider.get_model](../packages/llm-gateway/src/provider.py)、[执行器](../packages/llm-gateway/src/executor.py)和[限流策略](../packages/llm-gateway/src/limits.py)。模型目录与健康检查都不会验证上游密钥或权限，所以“本地服务在线”仍可能伴随配置或认证错误。

### 上游拒绝请求

[错误分类器](../packages/llm-gateway/src/errors.py)依次查找已知的 `code`、`type`，必要时结合特定提示语和 HTTP 状态分类。**相同的上游状态可能对应不同的处理方式。** 例如，403 带 `insufficient_balance` 表示余额不足，普通 403 则提示检查访问权限。

| 错误码 | HTTP | 典型触发条件与处理 |
| --- | --- | --- |
| `upstream_auth_failed` | 502 | 上游 401 或 `invalid_api_key`。检查所选服务商的密钥是否有效 |
| `upstream_permission_denied` | 502 | 普通 403。检查基础地址、模型访问权限和账户授权 |
| `upstream_quota_exhausted` | 502 | 上游 402、明确的余额不足，或 429 带 `insufficient_quota`。检查余额和用量上限，网关不会自动重试 |
| `upstream_rate_limited` | 429 | 普通 429 或 `rate_limit_error`。降低并发和请求频率，按建议时间等待 |
| `upstream_unavailable` | 503 | 上游 408、409、一般的 5xx 或 `overloaded_error`。检查上游可用性和尝试记录 |
| `model_not_found` | 404 | 本地目录允许该模型，但上游返回 404 或明确报告找不到模型。检查模型 ID 和上游接口路径 |
| `invalid_request` / `unsupported_feature` | 400 | 上游拒绝请求参数或不支持某个功能。检查模型使用的协议及适配器发出的字段 |
| `context_overflow` | 400 | 上游报告上下文超限。缩短输入，或选择上下文窗口更大的模型 |
| `request_too_large` | 413 | 上游拒绝过大的请求体。减小请求体积 |
| `content_filtered` / `refusal` | 400 | 明确的内容过滤，或 Messages 协议的 `refusal` 结束原因。向用户展示提示，避免自动重发相同内容 |
| `upstream_error` | 502 | 无法细分的上游错误、Responses 上游取消等。对照上游请求 ID 和服务端记录定位 |

### 网络和超时

| 错误码 | HTTP | 默认阈值或触发条件 | 自动重试资格 |
| --- | --- | --- | --- |
| `connect_timeout` | 504 | 建连或等待连接池超时，各 10 秒 | 有 |
| `connection_error` | 502 | 连接失败。检查网络、地址和证书 | 仅普通 `httpx.ConnectError`，TLS 失败除外 |
| `write_timeout` | 504 | 发送请求超时，60 秒 | 无，无法确认上游是否已接收 |
| `first_output_timeout` | 504 | 本次尝试 60 秒内没有收到有效进展 | 无 |
| `idle_timeout` | 504 | 已有进展，之后连续 60 秒没有新进展 | 无 |
| `deadline_exceeded` | 504 | 整次请求达到 180 秒总时限，包含所有尝试和退避等待 | 无 |
| `stream_interrupted` | 502 | 连接中断、远端协议错误，或流在必要的结束标记之前关闭 | 无，保留已有正文 |

[适配器](../packages/llm-gateway/src/adapters.py)设置连接、连接池和写入超时。[执行器](../packages/llm-gateway/src/executor.py)按有效进展计时。正文、非空推理片段和工具调用进展都能重置空闲计时，单独的心跳、请求 ID 和用量统计不能。因此页面尚未显示正文时也可能出现 `idle_timeout`。

### 协议和输出检查

| 错误码 | HTTP | 如何区分 |
| --- | --- | --- |
| `invalid_upstream_response` | 502 | 普通 SSE 数据无法解析、字段类型不符，或结束状态不合法。核对模型和协议是否匹配 |
| `empty_response` | 502 | 收到正常停止信号却没有正文，例如上游只输出了推理内容 |
| `invalid_tool_arguments` | 502 | 工具参数片段未闭合，或拼接后无法解析为 JSON 对象。不得执行该工具 |
| `invalid_output` | 502 | 上游报告格式约束失败，或 Python 调用方提供的 `validate_output` 返回假值或抛出 `ValueError`。当前 `/chat` 未传入自定义校验器 |

Chat Completions 以 `[DONE]` 收尾，只有 `finish_reason` 仍可能断流。Responses 检查终止事件及其内部状态，`response.failed` 中的错误仍按上游错误分类。Chat Completions 和 Responses 的拒绝文本可以作为正文展示。Messages 适配器单独处理 `refusal`，目前只在适配器测试中使用，内置服务商目录未启用它。

## 3. 网关何时自动重试

一次请求可以有多次上游尝试，客户端只会看到最后一次尝试的对外事件。[retry_delay](../packages/llm-gateway/src/retry.py) 要求以下条件同时成立。

1. **没有有效进展。** 一旦收到正文、推理或工具进展，停止自动重发，避免重复输出或再次计费。
2. **故障是暂时的，且允许重放。** `transient` 与 `safe_to_replay` 均为真。除了符合条件的连接故障，上游 HTTP 错误还须被分类为限流或服务暂不可用，且原始状态为 429、503 或 529。`x-should-retry: false` 会禁止重试。流内错误即使发生在第一段正文前也不重试。
3. **次数与时间足够。** 默认最多重试 3 次，含首次共 4 次。优先读 `retry-after-ms`，再读 `Retry-After`（秒或 HTTP 日期）。没有有效建议时，三次分别等待 0.375～0.5、0.75～1、1.5～2 秒。等待时间必须在 0～60 秒内，且严格小于剩余总时限。

退避前关闭上游流并释放并发名额，再次尝试时重新获取名额。每次逻辑请求只扣一次本地速率令牌。本地限流不会触发自动重试。对外的 `retry_after` 单位为秒，可以是小数。JSON 错误响应中的 `Retry-After` 头会向上取整。

例如，上游持续返回 503 和 `Retry-After: 0` 时，默认执行器会尝试 4 次，最终只返回一次 503。如果第二次尝试已经生成正文后才断流，网关会保留这段正文并结束请求，不会发起第三次尝试。

## 4. 截断、工具请求和取消

这些状态需要单独处理。只检查是否产生了正文，会把不完整的回答误判为成功。

| 情形 | 网关结果 | 网页表现 |
| --- | --- | --- |
| 正常回答 | `done`，结果为 `stop`，普通 SSE 结束帧省略 `stop_reason` | 正常展示正文 |
| 达到输出长度上限 | `done`，`stop_reason=length` | 保留已生成正文，提示回复已截断 |
| 模型请求调用工具 | `done`，`stop_reason=toolUse` | 提示当前对话未执行工具 |
| 用户停止、客户端断开或提前关闭流 | 结果缓存为 `aborted`，错误码为 `client_cancelled`。任务取消继续向 Python 调用方抛出 `CancelledError` | 点击停止会在本地生成 `cancel` 事件。连接已断开时不能依赖服务端补发结束帧 |

直接使用 Python 时，[Provider.events()](../packages/llm-gateway/src/provider.py) 在选错模型时同步抛出 `SelectionError`。进入执行阶段后，通过 `await stream.result()` 检查 `error`、`stop_reason` 和部分正文 `text`。旧接口 `Provider.stream()` 只输出文本，失败时抛出 `GatewayError`，遇到 `length` 或 `toolUse` 会抛出 `incomplete_response`。

## 5. 关联日志并离线复现

1. 在[事件日志](../apps/web/src/Conversation.tsx)或响应头中复制请求 ID。浏览器日志包含用户提问和正文，分享时只摘取排查所需的错误码、请求 ID 和时间。
2. 在启用了 INFO 日志的 `llm_gateway.executor` 中查找 `model_request`，查看服务商、模型、协议、结束原因、尝试次数与耗时。请求校验或模型选择失败发生在创建流之前，没有对应的执行器记录。
3. 用相同 ID 查找 `model_attempt`，逐次对照上游请求 ID、等待时间、首段正文耗时、用量和错误码。[GatewayResult.usage](../packages/llm-gateway/src/types.py) 只表示最后一次尝试已知的用量，缺失字段不能按零计算。

网关只解析不超过 8192 字节的上游 HTTP 错误体。超大、损坏或无法读取的错误体按 HTTP 状态分类。分类时只检查消息前 1024 个字符和已知错误标签，对外使用本地生成的提示，不回传上游错误原文。遇到归类不明确的失败，优先通过请求 ID 排查。

在仓库根目录执行以下命令。测试使用模拟上游，无需真实密钥。

```sh
.venv/bin/python -m unittest discover -s tests -v
npm --prefix apps/web test
```

| 想复现的场景 | 对应测试 |
| --- | --- |
| 403 余额不足、429 限流与计费、错误信息脱敏 | [错误分类](../tests/test_gateway_errors.py)、[服务商接口](../tests/test_provider_api.py) |
| 超时、重试次数、限流、退避期间取消 | [执行器](../tests/test_executor.py) |
| 畸形 SSE、缺少结束帧、拒绝文本与工具参数 | [协议事件](../tests/test_adapter_events.py)、[Messages](../tests/test_anthropic_adapter.py) |
| 首段前失败、部分回复、客户端断开、浏览器提示 | [聊天接口](../tests/test_chat.py)、[连接生命周期](../tests/test_chat_lifecycle.py)、[前端请求解析](../apps/web/tests/api.test.mjs) |
