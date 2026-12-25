"""Exercise the ASGI send/receive order with a local upstream that can stall."""

import asyncio
import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from llm_gateway import ExecutionPolicy, Executor, StopReason, create_provider
from src.main import app


class ChatLifecycleTests(IsolatedAsyncioTestCase):
    async def run_chat(self, *, stream, upstream, sent, disconnect=None):
        provider = create_provider("openai", {"OPENAI_API_KEY": "fake"})
        events = provider.events("问题", executor=Executor(ExecutionPolicy(max_concurrency=1)))
        body = json.dumps({"message": "问题", "stream": stream}).encode()
        scope = {
            "type": "http", "method": "POST", "path": "/chat", "query_string": b"",
            "headers": [(b"content-type", b"application/json")], "asgi": {"spec_version": "2.4"},
        }

        async def receive():
            nonlocal body
            if body:
                request, body = body, b""
                return {"type": "http.request", "body": request}
            await (disconnect or asyncio.Event()).wait()
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)

        with patch("src.api.chat.chat_events", return_value=events), patch.object(
            httpx.AsyncHTTPTransport, "handle_async_request", side_effect=upstream,
        ):
            await asyncio.wait_for(app(scope, receive, send), timeout=2)
        return await events.result()

    async def test_disconnect_closes_upstream_before_or_after_first_delta(self):
        for stream, partial in ((True, False), (True, True), (False, True)):
            with self.subTest(stream=stream, partial=partial):
                sent = []
                disconnect = asyncio.Event()
                closed = asyncio.Event()

                async def upstream_data():
                    try:
                        if partial:
                            yield b'data: {"type":"response.output_text.delta","delta":"partial"}\n\n'
                        disconnect.set()
                        await asyncio.Event().wait()
                    finally:
                        closed.set()

                async def upstream(request):
                    return httpx.Response(200, content=upstream_data())

                result = await self.run_chat(stream=stream, upstream=upstream, sent=sent, disconnect=disconnect)
                self.assertTrue(closed.is_set())
                self.assertEqual(result.stop_reason, StopReason.ABORTED)
                self.assertEqual(result.attempts[0].error_code, "client_cancelled")
                self.assertEqual(result.text, "partial" if partial else "")
                if stream and partial:
                    self.assertEqual([m["type"] for m in sent], ["http.response.start", "http.response.body"])
                    self.assertIn(b"partial", sent[-1]["body"])
                else:
                    self.assertEqual(sent, [])

    async def test_no_http_commit_until_after_the_final_attempt(self):
        sent = []
        calls = []

        async def upstream(request):
            calls.append(request.url)
            self.assertFalse(sent)
            return httpx.Response(503, headers={"Retry-After": "0", "x-request-id": f"r{len(calls)}"})

        result = await self.run_chat(stream=True, upstream=upstream, sent=sent)
        self.assertEqual([a.upstream_request_id for a in result.attempts], ["r1", "r2", "r3", "r4"])
        self.assertEqual(sent[0]["status"], 503)
        self.assertEqual(json.loads(sent[1]["body"])["request_id"], result.request_id)
