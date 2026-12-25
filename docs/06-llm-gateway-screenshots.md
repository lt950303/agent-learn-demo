# LLM Gateway 功能截图

[架构设计](./04-llm-gateway-architecture.md) · [错误处理场景](./05-llm-gateway-errors.md) · [本地启动步骤](../README.md#本地开发)

这 8 张截图来自本地运行的 Agent Lab。浏览器使用项目的 React 页面，请求经过 FastAPI 和 LLM Gateway。**模型服务由本地程序模拟**，以便稳定展示分段输出、截断、限流和断流。图中的文字是演示数据，不能据此判断真实厂商的可用性或回答质量。

## 1. 选择厂商和模型

打开页面，先看输入框下方的厂商、模型和「流式输出」开关。截图使用默认配置，选中 DeepSeek 的 `deepseek-v4-flash`。点击「流式回复」示例即可直接发送问题。

![Agent Lab 首页，输入框下方显示 DeepSeek、deepseek-v4-flash 和已开启的流式输出开关](./images/llm-gateway/01-home.png)

右上角「本地服务在线」来自 `GET /api/health`，只说明本地健康检查通过。模型目录由 `GET /api/providers` 单独加载。两个接口都不会向厂商发起推理请求。

## 2. 观察流式回复

下图截取了前两个片段到达的时刻。回答仍在生成，右下角的发送箭头变成停止方块，厂商、模型和流式开关暂时锁定。

![生成中的 DeepSeek 回复已经显示两段文字，右下角为停止按钮](./images/llm-gateway/02-stream.png)

回复结束后打开「事件日志」。同一条回答由三次 `delta` 拼接而成，最后的 `done` 表示本次生成已结束。对比上图，第三段文字是在截图之后才收到的。

![事件日志按先后顺序显示用户提问、三个 delta 和一个 done](./images/llm-gateway/03-events.png)

## 3. 切换厂商并关闭流式输出

保留上一条记录，切换到 OpenAI，关闭「流式输出」，再问一次相同的问题。每条回复上方都保留了当时选中的厂商和模型。页面显示两轮对话，每次请求只携带当前问题。

![同一问题分别由 DeepSeek Flash 和 OpenAI gpt-5.4 回答，输入框下方的流式开关已关闭](./images/llm-gateway/04-models.png)

在浏览器的「网络」面板查看 `POST /chat`，第一轮响应为 `text/event-stream`，第二轮为 `application/json`。第二轮由后端读完整条上游流后一次返回 `reply` 和 `events`，所以关闭开关后仍能查看片段日志。

## 4. 主动停止生成

点击「新对话」，切换到 DeepSeek 的 `deepseek-v4-pro`，打开流式输出。收到部分正文后点击停止方块，页面保留已显示的文字，并在下方显示「已停止生成。」。此时可以再次选择模型。

![DeepSeek Pro 的部分回答下方出现已停止生成提示，发送按钮恢复为箭头](./images/llm-gateway/05-stop.png)

前端通过 `AbortController` 取消请求，在本地记录 `cancel`。若直接点击「新对话」，页面会同时清空对话和事件日志，并保留当前模型选择。

## 5. 区分回复截断和工具请求

这两轮都收到了 `done`。第一轮的 `stop_reason` 是 `length`，第三步只写了一半。第二轮是 `toolUse`，模型提出了天气查询请求，当前页面没有执行工具，也没有获得天气结果。

![第一条回答提示达到输出长度上限，第二条回答提示当前对话未执行工具](./images/llm-gateway/06-reasons.png)

## 6. 排查限流和中途断流

**还没有正文时遇到限流。** 模拟上游返回 HTTP 429，并要求等待 90 秒。等待时间超过网关自动重试的单次上限（60 秒），所以 `/chat` 直接返回 HTTP 429 JSON。页面把它显示为一条 `error`，日志中可查到错误码、请求 ID 和建议等待时间。

![限流失败日志显示 upstream_rate_limited、请求 ID 和建议等待 90 秒](./images/llm-gateway/07-rate-limit.png)

**已经显示正文后断流。** 模拟上游发出两段文字后断开，未给出结束标记。此时 `/chat` 已经发送 HTTP 200，网关保留正文，最后发送 `stream_interrupted` 错误，不再补发 `done` 或重放请求。

![两条 delta 后出现 stream_interrupted 和请求 ID，日志没有 done](./images/llm-gateway/08-interruption.png)

排查时先看最后一条事件，再用请求 ID 对照后端日志。页面的「事件日志」只展示客户端收到或产生的事件。自动重试次数和每次上游调用的耗时要查网关的 `model_attempt` 和 `model_request` 日志（需要启用 INFO 级别）。

相关实现见 [模型选择](../apps/web/src/ModelPicker.tsx)、[请求与事件解析](../apps/web/src/api.ts)、[对话与日志展示](../apps/web/src/Conversation.tsx) 和 [HTTP 响应处理](../apps/api/src/api/chat.py)。可用 [聊天接口测试](../tests/test_chat.py) 和 [断开连接测试](../tests/test_chat_lifecycle.py) 离线核对异常路径。
