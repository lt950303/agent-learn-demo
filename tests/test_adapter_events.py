import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from llm_gateway import Model, Provider, StopReason, create_provider
from llm_gateway.adapters import AnthropicMessagesAdapter


def frame(**fields):
    return f"data: {json.dumps(fields)}\n\n"


def choice(reason=None, **delta):
    return frame(choices=[{"delta": delta, "finish_reason": reason}])


DONE = "data: [DONE]\n\n"


class AdapterEventTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.chat = create_provider("deepseek", {"DEEPSEEK_API_KEY": "test-secret"})
        self.responses = create_provider("openai", {"OPENAI_API_KEY": "test-secret"})
        self.messages = Provider(
            id="anthropic", name="Anthropic", base_url="https://model.test", api_key="test-secret",
            default_model="test", models=(Model("test", "anthropic-messages"),),
            adapters={"anthropic-messages": AnthropicMessagesAdapter()},
        )
        transport = patch.object(httpx.AsyncHTTPTransport, "handle_async_request")
        self.send = transport.start()
        self.addCleanup(transport.stop)

    async def events(self, provider, data):
        self.send.return_value = httpx.Response(200, text=data)
        return [event async for event in provider.events("hello")]

    async def test_chat_usage_and_request_id_without_visible_progress(self):
        data = ": keepalive\n\n" + choice(reasoning_content="hidden") + choice("stop", content="好")
        data += frame(choices=[], usage={"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8})
        self.send.return_value = httpx.Response(200, headers={"x-request-id": "req-1"}, text=data + DONE)
        stream = self.chat.adapters["openai-completions"].stream(self.chat, self.chat.get_model(), "hello")
        events = [event async for event in stream]
        self.assertEqual(events[0].upstream_request_id, "req-1")
        self.assertFalse(events[0].progress)
        self.assertTrue(events[1].progress)
        self.assertEqual("".join(event.text for event in events), "好")
        self.assertEqual(events[-2].usage, {"input": 5, "output": 3, "total": 8})
        self.assertFalse(events[-2].progress)
        self.assertEqual(events[-1].raw_stop_reason, "stop")

    async def test_chat_accepts_multiline_sse_and_last_frame_without_blank_line(self):
        data = 'data: {"choices":\r\ndata: [{"delta":{"content":"ok"}}]}\r\n\r\ndata: [DONE]'
        events = await self.events(self.chat, data)
        self.assertEqual([event.type for event in events], ["delta", "done"])
        self.assertEqual(events[0].text, "ok")
        self.assertEqual(events[-1].stop_reason, StopReason.STOP)

    async def test_distinguishes_interruption_malformed_frames_and_empty_output(self):
        for data, code in (
            (choice("stop", content="a"), "stream_interrupted"),
            ("data: [invalid]\n\n" + DONE, "invalid_upstream_response"),
            (choice(content=42) + DONE, "invalid_upstream_response"),
            (choice("test-secret") + DONE, "invalid_upstream_response"),
            (choice("stop", reasoning_content="hidden") + DONE, "empty_response"),
        ):
            with self.subTest(code=code):
                events = await self.events(self.chat, data)
                self.assertEqual(events[-1].type, "error")
                self.assertEqual(events[-1].error.code, code)
                self.assertNotIn("test-secret", str(events[-1].error))

    async def test_stream_errors_never_emit_done_or_retry(self):
        for provider, data, code in (
            (self.chat, choice("content_filter"), "content_filtered"),
            (self.chat, choice("model_context_window_exceeded"), "context_overflow"),
            (self.chat, frame(error={"code": "insufficient_quota"}), "upstream_quota_exhausted"),
            (self.responses, frame(type="response.failed", response={
                "error": {"code": "rate_limit_exceeded", "message": "test-secret"},
            }), "upstream_rate_limited"),
            (self.messages, 'event: error\ndata: {"error":{"type":"overloaded_error"}}\n\n',
             "upstream_unavailable"),
            (self.messages, frame(type="message_delta", delta={"stop_reason": "refusal"}), "refusal"),
        ):
            with self.subTest(code=code):
                self.send.reset_mock()
                events = await self.events(provider, data + DONE)
                self.assertEqual([event.type for event in events], ["error"])
                self.assertEqual(events[0].error.code, code)
                self.assertNotIn("test-secret", str(events[0].error))
                self.send.assert_awaited_once()

    async def test_token_limits_preserve_final_text_and_specific_stop_reason(self):
        for provider, data, raw in (
            (self.chat, choice("length", content="部分") + DONE, "length"),
            (self.responses, frame(type="response.output_text.delta", delta="部分")
             + frame(type="response.incomplete", response={
                 "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
             }), "incomplete.max_output_tokens"),
            (self.messages, frame(type="content_block_delta", delta={"type": "text_delta", "text": "部分"})
             + frame(type="message_delta", delta={"stop_reason": "max_tokens"})
             + frame(type="message_stop"), "max_tokens"),
        ):
            with self.subTest(raw=raw):
                events = await self.events(provider, data)
                self.assertEqual([event.type for event in events], ["delta", "done"])
                self.assertEqual(events[0].text, "部分")
                self.assertEqual(events[-1].stop_reason, StopReason.LENGTH)
                self.assertEqual(events[-1].raw_stop_reason, raw)

    async def test_responses_refusal_is_text_and_content_filter_is_a_failure(self):
        data = frame(type="response.refusal.delta", delta="拒绝")
        result = await self.events(self.responses, data + frame(type="response.completed", response={
            "status": "completed",
        }))
        self.assertEqual(result[0].text, "拒绝")
        self.assertEqual(result[-1].stop_reason, StopReason.STOP)
        result = await self.events(self.responses, data + frame(type="response.incomplete", response={
            "status": "incomplete", "incomplete_details": {"reason": "content_filter"},
        }))
        self.assertEqual([event.type for event in result], ["delta", "error"])
        self.assertEqual(result[-1].error.code, "content_filtered")

    async def test_responses_verifies_nested_status_even_on_completed_event(self):
        data = frame(type="response.output_text.delta", delta="ok")
        data += frame(type="response.completed", response={"status": "failed", "error": {
            "code": "context_length_exceeded", "message": "test-secret",
        }})
        result = await self.events(self.responses, data)
        self.assertEqual([event.type for event in result], ["delta", "error"])
        self.assertEqual(result[-1].error.code, "context_overflow")

    async def test_failed_response_preserves_usage_and_partial_text(self):
        data = frame(type="response.output_text.delta", delta="部分")
        data += frame(type="response.failed", response={
            "status": "failed", "error": {"code": "server_error"},
            "usage": {"input_tokens": 5, "output_tokens": 3, "total_tokens": 8},
        })
        self.send.return_value = httpx.Response(200, text=data)
        result = await self.responses.events("hello").result()
        self.assertEqual(result.error.code, "upstream_unavailable")
        self.assertEqual(result.text, "部分")
        self.assertEqual(result.usage, {"input": 5, "output": 3, "total": 8})
        self.send.assert_awaited_once()

    async def test_tool_signal_requires_valid_arguments_and_complete_items(self):
        first = choice(tool_calls=[{"index": 0, "function": {"name": "read", "arguments": '{"n":'}}])
        last = choice("tool_calls", tool_calls=[{"index": 0, "function": {"arguments": "1}"}}])
        result = await self.events(self.chat, first + last + DONE)
        self.assertEqual(result[-1].stop_reason, StopReason.TOOL_USE)
        result = await self.events(self.chat, first + choice("tool_calls") + DONE)
        self.assertEqual(result[-1].error.code, "invalid_tool_arguments")

        added = frame(type="response.output_item.added", output_index=0, item={"type": "function_call"})
        done = frame(type="response.output_item.done", output_index=0, item={
            "type": "function_call", "arguments": "{}",
        })
        completed = frame(type="response.completed", response={"status": "completed"})
        result = await self.events(self.responses, added + done + completed)
        self.assertEqual(result[-1].stop_reason, StopReason.TOOL_USE)
        result = await self.events(self.responses, added + completed)
        self.assertEqual(result[-1].error.code, "invalid_tool_arguments")

        block = frame(type="content_block_start", index=0, content_block={"type": "tool_use"})
        block += frame(type="content_block_delta", index=0, delta={"type": "input_json_delta", "partial_json": "[]"})
        result = await self.events(self.messages, block + frame(type="content_block_stop", index=0))
        self.assertEqual(result[-1].error.code, "invalid_tool_arguments")

    async def test_messages_require_stop_reason_and_include_cache_usage(self):
        data = frame(type="message_start", message={"usage": {
            "input_tokens": 2, "cache_read_input_tokens": 7, "cache_creation_input_tokens": 3,
        }})
        data += frame(type="content_block_delta", delta={"type": "text_delta", "text": "ok"})
        result = await self.events(self.messages, data + frame(type="message_stop"))
        self.assertEqual(result[-1].error.code, "invalid_upstream_response")
        data += frame(type="message_delta", delta={"stop_reason": "end_turn"},
                      usage={"input_tokens": 2, "output_tokens": 4})
        self.send.return_value = httpx.Response(200, text=data + frame(type="message_stop"))
        result = await self.messages.events("hello").result()
        self.assertEqual(result.usage, {"input": 12, "output": 4, "total": 16})
