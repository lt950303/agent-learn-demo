import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from llm_gateway import GatewayError, Model, Provider
from llm_gateway.adapters import AnthropicMessagesAdapter


def event(kind, **fields):
    data = json.dumps({"type": kind, **fields})
    return f"event: {kind}\ndata: {data}\n\n"


def text_delta(text):
    return event("content_block_delta", delta={"type": "text_delta", "text": text})


class AnthropicMessagesTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.provider = Provider(
            id="anthropic",
            name="Anthropic",
            base_url="https://anthropic.test/v1/",
            api_key="test-secret",
            default_model="claude-test",
            models=(Model("claude-test", "anthropic-messages"),),
            adapters={"anthropic-messages": AnthropicMessagesAdapter()},
        )
        transport = patch.object(httpx.AsyncHTTPTransport, "handle_async_request")
        self.send = transport.start()
        self.addCleanup(transport.stop)

    def stream(self, data):
        self.send.return_value = httpx.Response(200, text=data)
        return self.provider.stream("问好")

    async def test_messages_request_and_visible_text(self):
        data = event("message_start") + event("ping")
        data += event("content_block_delta", delta={"type": "thinking_delta", "thinking": "hidden"})
        data += text_delta("你") + text_delta("好") + event("content_block_stop")
        data += event("message_delta", delta={"stop_reason": "end_turn"}) + event("message_stop")
        self.assertEqual([chunk async for chunk in self.stream(data)], ["你", "好"])

        self.send.assert_awaited_once()
        request = self.send.call_args.args[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url), "https://anthropic.test/v1/messages")
        self.assertEqual(request.headers["x-api-key"], "test-secret")
        self.assertEqual(request.headers["anthropic-version"], "2023-06-01")
        self.assertNotIn("authorization", request.headers)
        body = json.loads(request.content)
        self.assertEqual(body["model"], "claude-test")
        self.assertEqual(body["messages"], [{"role": "user", "content": "问好"}])
        self.assertGreater(body["max_tokens"], 0)
        self.assertIs(body["stream"], True)

    async def test_incomplete_or_invalid_stream_never_reports_success(self):
        for tail, error in (
            (event("content_block_stop"), "连接中断"),
            (event("message_delta", delta={"stop_reason": "max_tokens"}) + event("message_stop"), "未完成"),
            (event("error", error={"message": "test-secret"}), "生成失败"),
            (text_delta(None), "格式异常"),
        ):
            with self.subTest(tail=tail):
                stream = self.stream(text_delta("部分") + tail)
                self.assertEqual(await stream.__anext__(), "部分")
                with self.assertRaisesRegex(GatewayError, error) as failure:
                    await stream.__anext__()
                self.assertNotIn("test-secret", str(failure.exception))

    async def test_message_stop_without_visible_text_is_an_error(self):
        data = event("content_block_delta", delta={"type": "thinking_delta", "thinking": "hidden"})
        with self.assertRaisesRegex(GatewayError, "没有返回正文"):
            await self.stream(data + event("message_stop")).__anext__()
