import json
import os
from unittest import TestCase
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from src.main import app

SSE_HEADERS = {"Content-Type": "text/event-stream"}


def chunk(**delta):
    payload = {"choices": [{"delta": delta}]}
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


class ChatTests(TestCase):
    def setUp(self):
        env = patch.dict(
            os.environ,
            DEEPSEEK_API_KEY="test-secret",
            DEEPSEEK_BASE_URL="https://model.test/v1/",
            DEEPSEEK_MODEL="test-model",
        )
        env.start()
        self.addCleanup(env.stop)
        transport = patch.object(httpx.AsyncHTTPTransport, "handle_async_request")
        self.send = transport.start()
        self.addCleanup(transport.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def stream(self):
        response = self.client.post("/chat", json={"message": "  你好  "})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-accel-buffering"], "no")
        events = []
        lines = response.iter_lines()
        for line in lines:
            self.assertTrue(line.startswith("data: "))
            events.append(json.loads(line.removeprefix("data: ")))
            self.assertEqual(next(lines, None), "")
        return events

    def test_streams_only_answer_text(self):
        async def upstream():
            yield b": keep-alive\r\n\r\n"
            yield chunk(reasoning_content="hidden").encode()
            data = (chunk(content="你") + chunk(content="好")).encode()
            split = data.index("你".encode()) + 1
            yield data[:split]
            yield data[split:]
            yield b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'

        self.send.return_value = httpx.Response(200, headers=SSE_HEADERS, content=upstream())
        self.assertEqual(
            self.stream(),
            [
                {"type": "delta", "text": "你"},
                {"type": "delta", "text": "好"},
                {"type": "done", "text": ""},
            ],
        )

        self.send.assert_awaited_once()
        request = self.send.call_args.args[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(str(request.url), "https://model.test/v1/chat/completions")
        self.assertTrue(request.headers["authorization"] == "Bearer test-secret")
        body = json.loads(request.content)
        self.assertEqual(body["model"], "test-model")
        self.assertEqual(body["messages"], [{"role": "user", "content": "你好"}])
        self.assertIs(body["stream"], True)

    def test_non_streaming_aggregates_one_call(self):
        data = chunk(content="你") + chunk(content="好") + "data: [DONE]\n\n"
        self.send.return_value = httpx.Response(200, headers=SSE_HEADERS, text=data)
        response = self.client.post("/chat", json={"message": "测试", "stream": False})
        self.assertEqual(response.status_code, 200)
        self.send.assert_awaited_once()
        self.assertEqual(response.json()["reply"], "你好")
        types = [e["type"] for e in response.json()["events"]]
        self.assertEqual(types, ["delta", "delta", "done"])

    def test_missing_done_is_an_error(self):
        self.send.return_value = httpx.Response(200, headers=SSE_HEADERS, text=chunk(content="部分回复"))
        self.assertEqual([e["type"] for e in self.stream()], ["delta", "error"])

    def test_failed_stream_never_reports_done(self):
        for failure in (
            "invalid JSON",
            '{"error":{"message":"test-secret"}}',
            '{"choices":[{"delta":{},"finish_reason":"length"}]}',
        ):
            with self.subTest(failure=failure):
                data = chunk(content="开始") + f"data: {failure}\n\ndata: [DONE]\n\n"
                self.send.return_value = httpx.Response(200, headers=SSE_HEADERS, text=data)
                events = self.stream()
                self.assertEqual([e["type"] for e in events], ["delta", "error"])
                self.assertNotIn("test-secret", events[-1]["text"])

    def test_timeout_is_an_error(self):
        self.send.side_effect = httpx.ReadTimeout("test-secret")
        events = self.stream()
        self.assertEqual([e["type"] for e in events], ["error"])
        self.assertNotIn("test-secret", events[0]["text"])

    def test_upstream_error_is_sanitized(self):
        self.send.return_value = httpx.Response(401, json={"error": {"message": "test-secret"}})
        events = self.stream()
        self.assertEqual([e["type"] for e in events], ["error"])
        self.assertNotIn("test-secret", events[0]["text"])

    def test_missing_key_skips_upstream(self):
        os.environ["DEEPSEEK_API_KEY"] = ""
        self.assertEqual([e["type"] for e in self.stream()], ["error"])
        self.send.assert_not_awaited()

    def test_invalid_request_skips_upstream(self):
        for payload in (
            {"message": "  \n"},
            {"message": "问" * 2001},
            {"message": "你好", "unknown": True},
        ):
            response = self.client.post("/chat", json=payload)
            self.assertEqual(response.status_code, 422)
        self.send.assert_not_awaited()
