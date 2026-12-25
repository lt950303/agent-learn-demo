import json
import os
from unittest import TestCase
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from src.main import app


def response_event(kind, **fields):
    payload = json.dumps({"type": kind, **fields})
    return f"event: {kind}\ndata: {payload}\n\n"


class ProviderApiTests(TestCase):
    def setUp(self):
        env = patch.dict(
            os.environ,
            clear=True,
            OPENAI_API_KEY="openai-secret",
            OPENAI_BASE_URL="https://openai.test/v1/",
            OPENAI_MODEL="custom-openai",
            DEEPSEEK_API_KEY="deepseek-secret",
            DEEPSEEK_BASE_URL="https://deepseek.test/",
            DEEPSEEK_MODEL="deepseek-v4-flash",
        )
        env.start()
        self.addCleanup(env.stop)
        transport = patch.object(httpx.AsyncHTTPTransport, "handle_async_request")
        self.send = transport.start()
        self.addCleanup(transport.stop)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def chat(self, upstream, expected_status=200, **options):
        self.send.return_value = httpx.Response(
            200, headers={"Content-Type": "text/event-stream"}, text=upstream
        )
        response = self.client.post("/chat", json={"message": "你好", "stream": False, **options})
        self.assertEqual(response.status_code, expected_status)
        self.assertNotIn("openai-secret", response.text)
        self.assertNotIn("deepseek-secret", response.text)
        return response.json()

    def test_public_catalog_lists_only_provider_and_model_metadata(self):
        result = self.client.get("/api/providers")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(
            result.json(),
            [
                {"id": "deepseek", "name": "DeepSeek", "default_model": "deepseek-v4-flash",
                 "models": ["deepseek-v4-flash", "deepseek-v4-pro"]},
                {"id": "openai", "name": "OpenAI", "default_model": "custom-openai",
                 "models": ["gpt-5.4", "gpt-6.1-sol", "custom-openai"]},
            ],
        )
        self.send.assert_not_awaited()

    def test_openai_builtin_default_is_not_duplicated(self):
        os.environ["OPENAI_MODEL"] = "gpt-6.1-sol"
        catalog = self.client.get("/api/providers").json()
        openai = next(provider for provider in catalog if provider["id"] == "openai")
        self.assertEqual(openai["default_model"], "gpt-6.1-sol")
        self.assertEqual(openai["models"], ["gpt-5.4", "gpt-6.1-sol"])
        self.send.assert_not_awaited()

    def test_switch_openai_models_keeps_responses_and_streams_text(self):
        for model in ("gpt-5.4", "gpt-6.1-sol"):
            with self.subTest(model=model):
                data = response_event("response.output_text.delta", delta="你好")
                data += response_event("response.completed", response={"status": "completed"})
                self.send.return_value = httpx.Response(
                    200, headers={"Content-Type": "text/event-stream"}, text=data
                )
                response = self.client.post(
                    "/chat", json={"provider": "openai", "model": model, "message": "问好"}
                )
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
                events = [
                    json.loads(line.removeprefix("data: ")) for line in response.iter_lines() if line
                ]
                self.assertEqual(
                    events, [{"type": "delta", "text": "你好"}, {"type": "done", "text": ""}]
                )
                request = self.send.call_args.args[0]
                self.assertEqual(str(request.url), "https://openai.test/v1/responses")
                self.assertEqual(json.loads(request.content)["model"], model)
        self.assertEqual(self.send.await_count, 2)

    def test_openai_uses_its_default_model_and_responses(self):
        data = response_event("response.output_text.delta", delta="你")
        data += response_event("response.output_text.delta", delta="好")
        data += response_event("response.completed", response={"status": "completed"})
        result = self.chat(data, provider="openai")
        self.assertEqual(result["reply"], "你好")
        self.assertEqual([e["type"] for e in result["events"]], ["delta", "delta", "done"])
        self.send.assert_awaited_once()
        request = self.send.call_args.args[0]
        self.assertEqual(str(request.url), "https://openai.test/v1/responses")
        self.assertEqual(request.headers["authorization"], "Bearer openai-secret")
        body = json.loads(request.content)
        self.assertEqual(body["model"], "custom-openai")
        self.assertEqual(body["input"], "你好")
        self.assertIs(body["stream"], True)
        self.assertIs(body["store"], False)
        self.assertNotIn("thinking", body)
        self.assertNotIn("messages", body)

    def test_openai_requires_a_successful_terminal_event(self):
        for status in (None, "failed", "incomplete"):
            with self.subTest(status=status):
                data = response_event("response.output_text.delta", delta="部分")
                if status:
                    detail = {"status": status, "error": {"message": "openai-secret"}}
                    data += response_event(f"response.{status}", response=detail)
                result = self.chat(data, expected_status=502, provider="openai")
                self.assertEqual(result["reply"], "部分")
                self.assertEqual(result["stop_reason"], "error")
                events = result["events"]
                self.assertEqual(result["code"], events[-1]["code"])
                self.assertEqual([e["type"] for e in events], ["delta", "error"])

    def test_streaming_403_reports_balance_without_exposing_upstream_details(self):
        error = {"code": "INSUFFICIENT_BALANCE", "message": "Insufficient account balance: openai-secret"}
        for body in (error, {"error": error}):
            with self.subTest(nested="error" in body):
                async def upstream():
                    payload = json.dumps(body).encode()
                    yield payload[:18]
                    yield payload[18:]

                self.send.return_value = httpx.Response(
                    403, headers={"Content-Type": "application/json"}, content=upstream()
                )
                response = self.client.post("/chat", json={
                    "message": "介绍下你自己", "stream": True, "provider": "openai", "model": "gpt-5.4"
                })
                self.assertEqual(response.status_code, 502)
                self.assertEqual(response.json()["code"], "upstream_quota_exhausted")
                self.assertIn("余额不足", response.json()["detail"])
                self.assertIn("HTTP 403", response.json()["detail"])
                self.assertNotIn("openai-secret", response.text)
        self.assertEqual(self.send.await_count, 2)

    def test_unrecognized_403_is_not_reported_as_an_empty_balance(self):
        for body in ('{"error":{"code":"openai-secret"}}', '<html>openai-secret</html>', 'null'):
            with self.subTest(body=body):
                self.send.return_value = httpx.Response(403, text=body)
                response = self.client.post("/chat", json={
                    "provider": "openai", "model": "gpt-5.4", "message": "你好", "stream": False
                })
                events = response.json()["events"]
                self.assertEqual([event["type"] for event in events], ["error"])
                self.assertIn("HTTP 403", events[0]["text"])
                self.assertNotIn("余额不足", response.text)
                self.assertNotIn("openai-secret", response.text)

    def test_deepseek_pro_uses_responses_when_selected_or_default(self):
        data = response_event("response.output_text.delta", delta="好")
        data += response_event("response.completed", response={"status": "completed"})
        for default, options in (
            ("deepseek-v4-flash", {"model": "deepseek-v4-pro"}),
            ("deepseek-v4-pro", {}),
        ):
            with self.subTest(default=default):
                os.environ["DEEPSEEK_MODEL"] = default
                result = self.chat(data, provider="deepseek", **options)
                self.assertEqual(result["reply"], "好")
                self.assertEqual([event["type"] for event in result["events"]], ["delta", "done"])
                request = self.send.call_args.args[0]
                self.assertEqual(str(request.url), "https://deepseek.test/responses")
                self.assertEqual(request.headers["authorization"], "Bearer deepseek-secret")
                self.assertEqual(json.loads(request.content), {
                    "model": "deepseek-v4-pro", "input": "你好", "stream": True,
                    "store": False, "reasoning": {"effort": "none"},
                })
        self.assertEqual(self.send.await_count, 2)

    def test_deepseek_flash_uses_chat_completions_even_when_pro_is_default(self):
        os.environ["DEEPSEEK_MODEL"] = "deepseek-v4-pro"
        data = 'data: {"choices":[{"delta":{"content":"好"}}]}\n\ndata: [DONE]\n\n'
        result = self.chat(data, provider="deepseek", model="deepseek-v4-flash")
        self.assertEqual(result["reply"], "好")
        self.send.assert_awaited_once()
        request = self.send.call_args.args[0]
        self.assertEqual(str(request.url), "https://deepseek.test/chat/completions")
        self.assertEqual(request.headers["authorization"], "Bearer deepseek-secret")
        body = json.loads(request.content)
        self.assertEqual(body["model"], "deepseek-v4-flash")
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertNotIn("reasoning", body)

    def test_invalid_selection_never_calls_upstream(self):
        for options, status in (
            ({"provider": "unknown"}, 400),
            ({"model": "unknown"}, 400),
            ({"provider": "openai", "model": "deepseek-v4-pro"}, 400),
            ({"provider": "deepseek", "model": "gpt-6.1-sol"}, 400),
            ({"provider": "deepseek", "model": "custom-openai"}, 400),
            ({"provider": "deepseek", "api": "openai-responses"}, 422),
            ({"adapter": "openai-responses"}, 422),
            ({"api_key": "user-secret"}, 422),
            ({"base_url": "https://other.test"}, 422),
        ):
            with self.subTest(options=options):
                response = self.client.post("/chat", json={"message": "你好", **options})
                self.assertEqual(response.status_code, status)
                self.send.assert_not_awaited()

    def test_missing_openai_key_never_uses_deepseek_credentials(self):
        del os.environ["OPENAI_API_KEY"]
        events = self.chat("", expected_status=500, provider="openai")["events"]
        self.assertEqual([e["type"] for e in events], ["error"])
        self.send.assert_not_awaited()
