import asyncio
import ssl
from dataclasses import replace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from llm_gateway import AdapterEvent, ExecutionPolicy, Executor, GatewayError, Model, Provider, StopReason


def rejected(delay=0, *, safe=True):
    return GatewayError(
        "临时故障", code="upstream_unavailable", transient=True,
        safe_to_replay=safe, retry_after=delay,
    )


SUCCESS = [AdapterEvent(text="完成"), AdapterEvent(stop_reason=StopReason.STOP)]


class ScriptedAdapter:
    def __init__(self, *attempts):
        self.attempts = iter(attempts)
        self.calls = self.closed = 0

    async def stream(self, provider, model, message):
        self.calls += 1
        try:
            for item in next(self.attempts):
                if isinstance(item, Exception):
                    raise item
                if isinstance(item, asyncio.Event):
                    item.set()
                    await asyncio.Event().wait()
                else:
                    yield item
        finally:
            self.closed += 1


def provider(adapter):
    return Provider(
        id="one", name="One", base_url="https://one.test", api_key="secret",
        default_model="a", models=(Model("a", "test"), Model("b", "test")),
        adapters={"test": adapter},
    )


class ExecutorTests(IsolatedAsyncioTestCase):
    async def test_connect_failures_back_off_but_ambiguous_transport_failures_stop(self):
        adapter = ScriptedAdapter([httpx.ConnectTimeout("secret")], [httpx.ConnectError("secret")], SUCCESS)
        with patch("llm_gateway.retry.random.uniform", return_value=0.8), \
                patch("llm_gateway.executor.asyncio.sleep") as sleep:
            result = await provider(adapter).events("问题").result()
        self.assertEqual([a.error_code for a in result.attempts], ["connect_timeout", "connection_error", None])
        self.assertEqual([call.args[0] for call in sleep.await_args_list], [0.4, 0.8])
        tls = httpx.ConnectError("secret")
        tls.__cause__ = OSError()
        tls.__cause__.__cause__ = ssl.SSLCertVerificationError()
        for error, code in (
            (tls, "connection_error"), (httpx.WriteTimeout("secret"), "write_timeout"),
            (httpx.ReadTimeout("secret"), "first_output_timeout"),
            (httpx.RemoteProtocolError("secret"), "stream_interrupted"),
        ):
            adapter = ScriptedAdapter([error], SUCCESS)
            result = await provider(adapter).events("问题").result()
            self.assertEqual(result.error.code, code)
            self.assertNotIn("secret", str(result.error))
            self.assertEqual(adapter.calls, 1)

    async def test_four_attempts_one_terminal_error(self):
        adapter = ScriptedAdapter(*([rejected()] for _ in range(4)), SUCCESS)
        stream = provider(adapter).events("问题", executor=Executor())
        self.assertEqual([event.type async for event in stream], ["error"])
        result = await stream.result()
        self.assertEqual(result.stop_reason, StopReason.ERROR)
        self.assertEqual(result.error.request_id, stream.request_id)
        self.assertEqual([a.number for a in result.attempts], [1, 2, 3, 4])
        self.assertEqual((adapter.calls, adapter.closed), (4, 4))
        with self.assertRaises(ValueError):
            ExecutionPolicy(max_retries=4)

    async def test_unsafe_or_too_late_to_retry(self):
        for failure, budget in ((rejected(safe=False), 30), (rejected(31), 30), (rejected(61), 90)):
            with self.subTest(delay=failure.retry_after), patch("llm_gateway.executor.asyncio.sleep") as sleep:
                executor = Executor(ExecutionPolicy(total_timeout=budget))
                adapter = ScriptedAdapter([failure], SUCCESS)
                result = await provider(adapter).events("问题", executor=executor).result()
                self.assertIs(result.error, failure)
                self.assertEqual(adapter.calls, 1)
                sleep.assert_not_awaited()

    async def test_partial_reply_preserves_known_usage_and_never_replays(self):
        adapter = ScriptedAdapter([
            AdapterEvent(upstream_request_id="req-1", usage={"input": 4}),
            AdapterEvent(text="部分", usage={"output": 1}),
            rejected(),
        ], SUCCESS)
        stream = provider(adapter).events("问题", executor=Executor())
        self.assertEqual([event.type async for event in stream], ["delta", "error"])
        result = await stream.result()
        self.assertEqual(result.text, "部分")
        self.assertEqual(result.usage, {"input": 4, "output": 1})
        self.assertEqual(result.error.upstream_request_id, "req-1")
        self.assertIsNotNone(result.first_token_ms)
        self.assertEqual(adapter.calls, 1)

    async def test_rate_limit_per_provider_and_model_charges_once_for_retries(self):
        executor = Executor(ExecutionPolicy(requests_per_minute=1, max_concurrency=1))
        adapter = ScriptedAdapter([AdapterEvent(usage={"input": 4}), rejected()], SUCCESS, SUCCESS, SUCCESS)
        one = provider(adapter)
        result = await one.events("首次", executor=executor).result()
        self.assertEqual(result.stop_reason, StopReason.STOP)
        self.assertEqual([a.usage for a in result.attempts], [{"input": 4}, {}])
        self.assertEqual(result.usage, {})
        blocked = await provider(adapter).events("同一模型", model_id="a", executor=executor).result()
        self.assertEqual(blocked.error.code, "model_rate_limited")
        self.assertGreater(blocked.error.retry_after, 0)
        self.assertEqual(blocked.attempts, ())
        other = replace(one, id="two")
        self.assertIsNone((await one.events("其他模型", model_id="b", executor=executor).result()).error)
        self.assertIsNone((await other.events("其他服务商", executor=executor).result()).error)
        self.assertEqual(adapter.calls, 4)

    async def test_early_close_releases_concurrency(self):
        executor = Executor(ExecutionPolicy(max_concurrency=1))
        adapter = ScriptedAdapter(SUCCESS, SUCCESS)
        one = provider(adapter)
        async with one.events("首次", executor=executor) as stream:
            self.assertEqual((await stream.__anext__()).type, "delta")
            blocked = await one.events("并发请求", executor=executor).result()
            self.assertEqual(blocked.error.code, "model_rate_limited")
        self.assertEqual((await stream.result()).stop_reason, StopReason.ABORTED)
        self.assertEqual(adapter.closed, 1)
        self.assertIsNone((await one.events("再次", executor=executor).result()).error)

    async def test_cancel_waiting_for_output_or_backoff(self):
        executor = Executor(ExecutionPolicy(max_concurrency=1))
        for backoff in (False, True):
            waiting = asyncio.Event()

            async def wait_for_cancel(delay):
                waiting.set()
                await asyncio.Event().wait()

            adapter = ScriptedAdapter([rejected(10) if backoff else waiting], SUCCESS)
            one = provider(adapter)
            stream = one.events("首次", executor=executor)
            with self.subTest(backoff=backoff), patch("llm_gateway.executor.asyncio.sleep", wait_for_cancel):
                task = asyncio.create_task(stream.result())
                await asyncio.wait_for(waiting.wait(), 1)
                if backoff:
                    self.assertIsNone((await one.events("退避中", executor=executor).result()).error)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                result = await stream.result()
                self.assertEqual(result.error.code, "client_cancelled")
                self.assertEqual(len(result.attempts), 1)
                if not backoff:
                    self.assertIsNone((await one.events("取消后", executor=executor).result()).error)
                self.assertEqual((adapter.calls, adapter.closed), (2, 2))

    async def test_heartbeats_do_not_count_as_output_and_progress_is_not_text(self):
        for first, setting, code in (
            (AdapterEvent(), "first_output_timeout", "first_output_timeout"),
            (AdapterEvent(progress=True), "idle_timeout", "idle_timeout"),
            (AdapterEvent(progress=True), "total_timeout", "deadline_exceeded"),
        ):
            with self.subTest(setting=setting):
                executor = Executor(ExecutionPolicy(**{setting: 0.01}))
                adapter = ScriptedAdapter([first, AdapterEvent(), asyncio.Event()])
                stream = provider(adapter).events("问题", executor=executor)
                result = await asyncio.wait_for(stream.result(), 1)
                self.assertEqual(result.error.code, code)
                self.assertIsNone(result.first_token_ms)
                self.assertEqual((adapter.calls, adapter.closed), (1, 1))

    async def test_output_validator_preserves_text_and_a_single_failure(self):
        adapter = ScriptedAdapter(SUCCESS)
        stream = provider(adapter).events("问题", validate_output=lambda text: text.startswith("{"))
        self.assertEqual([e.type async for e in stream], ["delta", "error"])
        result = await stream.result()
        self.assertIs(result, await stream.result())
        self.assertEqual(result.text, "完成")
        self.assertEqual(result.error.code, "invalid_output")
        self.assertEqual(result.attempts[0].error_code, "invalid_output")
        self.assertEqual(adapter.calls, 1)

    async def test_optional_context_window_signals_do_not_change_stop_reason(self):
        for reason, usage, expected in (
            (StopReason.STOP, {"input": 101}, True),
            (StopReason.LENGTH, {"input": 99, "output": 0}, True),
            (StopReason.LENGTH, {"input": 99}, False),
            (StopReason.LENGTH, {"input": 99, "output": 1}, False),
        ):
            with self.subTest(usage=usage):
                adapter = ScriptedAdapter([
                    AdapterEvent(text="ok" if reason == StopReason.STOP else "", usage=usage),
                    AdapterEvent(stop_reason=reason),
                ])
                model = Model("a", "test", context_window=100)
                configured = replace(provider(adapter), models=(model,))
                result = await configured.events("问题").result()
                self.assertEqual(result.context_overflow, expected)
                self.assertEqual(result.stop_reason, reason)

    async def test_preflight_and_unknown_adapter_errors_do_not_leak_details(self):
        adapter = ScriptedAdapter([RuntimeError("secret")])
        for message, url, code in (
            ("   ", "https://example.test", "invalid_request"),
            ("问题", "file:///secret", "configuration_error"),
            ("问题", "https://secret@example.test", "configuration_error"),
            ("问题", "https://example.test", "internal_error"),
        ):
            with self.subTest(code=code), self.assertLogs("llm_gateway.executor", level="INFO") as logs:
                one = replace(provider(adapter), base_url=url)
                result = await one.events(message).result()
                self.assertEqual(result.error.code, code)
                self.assertNotIn("secret", str(result.error))
                self.assertNotIn("secret", str(logs.output))
                self.assertNotIn("问题", str(logs.output))
        self.assertEqual(adapter.calls, 1)
        self.assertEqual(result.attempts[0].error_code, "internal_error")
