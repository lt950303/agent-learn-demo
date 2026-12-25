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
        ):
            with self.subTest(failure=failure):
                data = chunk(content="开始") + f"data: {failure}\n\ndata: [DONE]\n\n"
                self.send.return_value = httpx.Response(200, headers=SSE_HEADERS, text=data)
                events = self.stream()
                self.assertEqual([e["type"] for e in events], ["delta", "error"])
                self.assertNotIn("test-secret", events[-1]["text"])
                self.assertEqual(events[-1]["stop_reason"], "error")
                self.assertIn(events[-1]["code"], ("invalid_upstream_response", "upstream_error"))

    def test_length_preserves_text_and_has_its_own_terminal_reason(self):
        data = chunk(content="开始") + 'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\ndata: [DONE]\n\n'
        self.send.return_value = httpx.Response(200, headers=SSE_HEADERS, text=data)
        self.assertEqual(self.stream(), [
            {"type": "delta", "text": "开始"},
            {"type": "done", "text": "", "stop_reason": "length"},
        ])

    def assert_preflight_error(self, status, code):
        response = self.client.post("/chat", json={"message": "你好"})
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.headers["content-type"], "application/json")
        self.assertEqual(response.json()["code"], code)
        self.assertEqual(response.json()["request_id"], response.headers["x-request-id"])
        self.assertNotIn("test-secret", response.text)

    def test_timeout_is_an_error(self):
        self.send.side_effect = httpx.ReadTimeout("test-secret")
        self.assert_preflight_error(504, "first_output_timeout")
        self.send.assert_awaited_once()

    def test_upstream_error_is_sanitized(self):
        self.send.return_value = httpx.Response(401, json={"error": {"message": "test-secret"}})
        self.assert_preflight_error(502, "upstream_auth_failed")

    def test_missing_key_skips_upstream(self):
        os.environ["DEEPSEEK_API_KEY"] = ""
        self.assert_preflight_error(500, "configuration_error")
        self.send.assert_not_awaited()

    def test_preflight_can_retry_but_never_replays_visible_text(self):
        self.send.side_effect = [
            httpx.Response(503, headers={"Retry-After": "0"}),
            httpx.Response(200, headers=SSE_HEADERS, text=chunk(content="部分回复")),
        ]
        events = self.stream()
        self.assertEqual(self.send.await_count, 2)
        self.assertEqual([event["type"] for event in events], ["delta", "error"])
        self.assertEqual(events[-1]["code"], "stream_interrupted")

    def test_limit_and_billing_have_different_statuses(self):
        self.send.return_value = httpx.Response(429, json={"error": {"code": "insufficient_quota"}})
        self.assert_preflight_error(502, "upstream_quota_exhausted")
        self.send.return_value = httpx.Response(429, headers={"Retry-After": "90"})
        response = self.client.post("/chat", json={"message": "你好"})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["code"], "upstream_rate_limited")
        self.assertEqual(response.headers["retry-after"], "90")
        self.assertEqual(self.send.await_count, 2)

    def test_invalid_request_skips_upstream(self):
        for payload in (
            {"message": "  \n"},
            {"message": "问" * 2001},
            {"message": "你好", "unknown": True},
        ):
            response = self.client.post("/chat", json=payload)
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["code"], "invalid_request")
        for field, expected in (("tools", "unsupported_feature"), ("api_key", "invalid_request")):
            response = self.client.post("/chat", json={"message": "问好", field: "test-secret"})
            self.assertEqual(response.status_code, 422)
            self.assertEqual(response.json()["code"], expected)
            self.assertNotIn("test-secret", response.text)
        self.send.assert_not_awaited()
