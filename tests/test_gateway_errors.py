from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from llm_gateway.errors import GatewayError, SelectionError, http_error, upstream_error
from llm_gateway.providers import deepseek_provider


class GatewayErrorTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.provider = deepseek_provider({"DEEPSEEK_API_KEY": "secret-key"})

    def test_selection_error_keeps_a_public_message_and_call_metadata(self):
        error = SelectionError("未注册该模型。")
        self.assertIsInstance(error, GatewayError)
        self.assertEqual(str(error), "未注册该模型。")
        self.assertEqual((error.source, error.code), ("gateway", "model_not_found"))
        self.assertFalse(error.transient)
        self.assertFalse(error.safe_to_replay)
        self.assertEqual(SelectionError("未知服务商", code="provider_not_found").code, "provider_not_found")
        error.request_id = "local-id"
        self.assertEqual(error.request_id, "local-id")

    async def test_http_status_and_specific_error_codes(self):
        for status, payload, expected in (
            (400, {}, "invalid_request"),
            (401, {}, "upstream_auth_failed"),
            (402, {}, "upstream_quota_exhausted"),
            (403, {}, "upstream_permission_denied"),
            (403, {"code": "INSUFFICIENT_BALANCE"}, "upstream_quota_exhausted"),
            (404, {"code": "model_not_found"}, "model_not_found"),
            (413, {}, "request_too_large"),
            (422, {}, "invalid_request"),
            (429, {"type": "insufficient_quota"}, "upstream_quota_exhausted"),
            (429, {"message": "You exceeded your current quota"}, "upstream_quota_exhausted"),
            (429, {"type": "rate_limit_error", "message": "Insufficient balance"}, "upstream_quota_exhausted"),
            (400, {"code": "unsupported_parameter"}, "unsupported_feature"),
            (400, {"code": "context_length_exceeded"}, "context_overflow"),
            (400, {"type": "invalid_request_error", "message": "prompt is too long"}, "context_overflow"),
            (400, {"code": "content_policy_violation"}, "content_filtered"),
        ):
            with self.subTest(status=status, payload=payload):
                response = httpx.Response(status, json={"error": payload})
                error = await http_error(self.provider, response)
                self.assertEqual(error.code, expected)
                self.assertEqual(error.source, "upstream")
                self.assertEqual(error.provider, "deepseek")
                self.assertEqual(error.upstream_status, status)
                self.assertFalse(error.transient)
                self.assertFalse(error.safe_to_replay)

    async def test_only_clear_temporary_rejections_allow_replay(self):
        for status in (408, 409, 429, 500, 502, 503, 504, 529):
            with self.subTest(status=status):
                response = httpx.Response(status, headers={"x-should-retry": "true"})
                error = await http_error(self.provider, response)
                self.assertTrue(error.transient)
                self.assertEqual(error.safe_to_replay, status in (429, 503, 529))
        response = httpx.Response(503, headers={"x-should-retry": "false"})
        error = await http_error(self.provider, response)
        self.assertTrue(error.transient)
        self.assertFalse(error.safe_to_replay)

    def test_stream_errors_never_allow_replay_even_before_text(self):
        for tag, expected in (
            ("rate_limit_error", "upstream_rate_limited"),
            ("overloaded_error", "upstream_unavailable"),
            ("authentication_error", "upstream_auth_failed"),
            ("permission_error", "upstream_permission_denied"),
            ("content_filter", "content_filtered"),
            ("schema_enforcement_failed", "invalid_output"),
        ):
            with self.subTest(tag=tag):
                error = upstream_error(self.provider, {"type": tag, "message": "secret-key"})
                self.assertEqual(error.code, expected)
                self.assertEqual(error.upstream_code, tag)
                self.assertFalse(error.safe_to_replay)
                self.assertNotIn("secret-key", str(error))
        for payload in (None, [], "secret-key", {"error": {"code": "secret-key", "type": []}}):
            error = upstream_error(self.provider, payload)
            self.assertEqual(error.code, "upstream_error")
            self.assertIn("生成失败", str(error))
            self.assertIsNone(error.upstream_code)
            self.assertNotIn("secret-key", repr(vars(error)))

    @patch("llm_gateway.errors.time.time", return_value=0)
    async def test_retry_delay_is_in_seconds(self, _clock):
        for headers, seconds in (
            ({"retry-after-ms": "250", "Retry-After": "15"}, 0.25),
            ({"retry-after-ms": "invalid", "Retry-After": "1.5"}, 1.5),
            ({"Retry-After": "Thu, 01 Jan 1970 00:00:10 GMT"}, 10.0),
            ({"Retry-After": "0"}, 0.0),
            ({"Retry-After": "-1"}, None),
            ({"Retry-After": "NaN"}, None),
            ({"Retry-After": "inf"}, None),
            ({"Retry-After": "invalid"}, None),
        ):
            with self.subTest(headers=headers):
                response = httpx.Response(429, headers={"x-request-id": "req_123", **headers})
                error = await http_error(self.provider, response)
                self.assertEqual(error.retry_after, seconds)
                self.assertEqual(error.upstream_request_id, "req_123")

    async def test_large_or_broken_body_falls_back_to_http_status(self):
        async def oversized():
            yield b'{"code":"INSUFFICIENT_BALANCE","message":"'
            yield b"x" * 8192
            self.fail("Should stop reading once the limit is exceeded")

        async def broken():
            yield b'{"code":'
            raise httpx.ReadError("secret-key")

        for body in (oversized(), broken(), b"<html>secret-key</html>"):
            response = httpx.Response(403, content=body)
            error = await http_error(self.provider, response)
            self.assertEqual(error.code, "upstream_permission_denied")
            self.assertNotIn("secret-key", str(error))
