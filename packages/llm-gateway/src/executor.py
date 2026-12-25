"""Own the attempts and lifetime of one logical model request."""

import asyncio
import logging
import ssl
from contextlib import asynccontextmanager
from time import monotonic
from typing import TYPE_CHECKING, AsyncGenerator, AsyncIterator, Callable, Optional, Union
from uuid import uuid4

import httpx

from .errors import GatewayError
from .limits import ExecutionPolicy, ModelLimits
from .retry import retry_delay
from .types import AdapterEvent, Attempt, GatewayEvent, GatewayResult, StopReason

if TYPE_CHECKING:
    from .provider import Model, Provider

logger = logging.getLogger(__name__)


def _elapsed(start: float) -> int:
    return round((monotonic() - start) * 1000)


def _validate(provider: "Provider", message: str) -> None:
    if not isinstance(message, str) or not message.strip():
        raise GatewayError("消息不能为空。", code="invalid_request", source="gateway")
    key = provider.api_key
    if not key or not key.isascii() or not key.isprintable() or key != key.strip():
        raise GatewayError(
            f"请配置 {provider.name} 的 {provider.api_key_name}。",
            code="configuration_error", source="gateway",
        )
    try:
        url = httpx.URL(provider.base_url)
        valid = url.scheme in ("http", "https") and url.host and not (url.userinfo or url.query or url.fragment)
    except (httpx.InvalidURL, ValueError):
        valid = False
    if not valid:
        raise GatewayError(
            f"请配置 {provider.name} 的 {provider.id.upper()}_BASE_URL。",
            code="configuration_error", source="gateway",
        )


def _timeout(code: str) -> GatewayError:
    message = {
        "deadline_exceeded": "模型请求超过总时限。",
        "first_output_timeout": "等待模型首次输出超时。",
        "idle_timeout": "模型输出停顿超时，回复可能不完整。",
        "connect_timeout": "连接模型服务超时。",
        "write_timeout": "发送模型请求超时。",
    }
    return GatewayError(
        message[code], code=code, source="transport",
        transient=code != "deadline_exceeded", safe_to_replay=code == "connect_timeout",
    )


def _transport_error(exc: Exception, started: bool) -> GatewayError:
    if isinstance(exc, (httpx.ConnectTimeout, httpx.PoolTimeout)):
        return _timeout("connect_timeout")
    if isinstance(exc, httpx.WriteTimeout):
        return _timeout("write_timeout")
    if isinstance(exc, httpx.TimeoutException):
        return _timeout("idle_timeout" if started else "first_output_timeout")
    if isinstance(exc, (httpx.InvalidURL, httpx.UnsupportedProtocol, httpx.LocalProtocolError, UnicodeError)):
        return GatewayError("模型服务配置异常。", code="configuration_error", source="gateway")
    if started or isinstance(exc, (httpx.ReadError, httpx.RemoteProtocolError)):
        return GatewayError("连接中断，回复可能不完整。", code="stream_interrupted",
                            source="transport", transient=True)
    # httpx wraps the original TLS failure in one or more transport exceptions.
    cause: Optional[BaseException] = exc
    for _ in range(6):
        if cause is None:
            break
        if isinstance(cause, ssl.SSLError):
            return GatewayError("模型服务的 TLS 连接失败，请检查证书和服务地址。",
                                code="connection_error", source="transport")
        cause = cause.__cause__ or cause.__context__
    can_retry = isinstance(exc, httpx.ConnectError)
    return GatewayError("无法连接模型服务，请检查网络或服务地址。", code="connection_error",
                        source="transport", transient=can_retry, safe_to_replay=can_retry)


class Executor:
    """Share one instance across provider factories so limits survive catalog rebuilds."""

    def __init__(self, policy: ExecutionPolicy = ExecutionPolicy()):
        self.policy = policy
        self.limits = ModelLimits(policy)

    def open(
        self, provider: "Provider", model: "Model", message: str, *,
        validate_output: Optional[Callable[[str], bool]] = None,
    ) -> "EventStream":
        return EventStream(self, provider, model, message, validate_output)


default_executor = Executor()


class _Attempt:
    """Track provider progress separately from the first visible token."""

    def __init__(self, policy: ExecutionPolicy, deadline: float):
        self.started = monotonic()
        self.deadline = deadline
        self.next_output = self.started + policy.first_output_timeout
        self.idle_timeout = policy.idle_timeout
        self.progress = False
        self.legacy = False
        self.first_token_ms: Optional[int] = None
        self.usage: dict[str, int] = {}
        self.upstream_id: Optional[str] = None

    async def read(self, stream: AsyncIterator[Union[str, AdapterEvent]]) -> AdapterEvent:
        until = min(self.deadline, self.next_output)
        code = "idle_timeout" if self.progress else "first_output_timeout"
        if until == self.deadline:
            code = "deadline_exceeded"
        remaining = until - monotonic()
        if remaining <= 0:
            raise _timeout(code)
        try:
            item = await asyncio.wait_for(stream.__anext__(), remaining)
        except asyncio.TimeoutError as exc:
            raise _timeout(code) from exc
        except StopAsyncIteration:
            # Only the original text adapter interface signalled success by exhaustion.
            if self.legacy:
                return AdapterEvent(stop_reason=StopReason.STOP)
            raise GatewayError("连接中断，回复可能不完整。", code="stream_interrupted") from None

        if isinstance(item, str):
            self.legacy = True
            item = AdapterEvent(text=item)
        if item.upstream_request_id:
            self.upstream_id = item.upstream_request_id
        if item.usage:
            self.usage.update(item.usage)
        if item.progress or item.text:
            self.progress = True
            self.next_output = monotonic() + self.idle_timeout
        if item.text and self.first_token_ms is None:
            self.first_token_ms = _elapsed(self.started)
        return item

    def record(self, number: int, wait_ms: int, error: Optional[GatewayError]) -> Attempt:
        if error:
            error.upstream_request_id = error.upstream_request_id or self.upstream_id
        return Attempt(
            number, error.upstream_request_id if error else self.upstream_id,
            wait_ms, _elapsed(self.started), self.first_token_ms, self.usage,
            error.code if error else None,
        )


class EventStream:
    """Pull events once, or drain the same iterator with result(). Close early via async with."""

    def __init__(
        self, executor: Executor, provider: "Provider", model: "Model", message: str,
        validate_output: Optional[Callable[[str], bool]],
    ):
        self._validate_output = validate_output
        self.request_id = uuid4().hex
        self._executor = executor
        self._provider = provider
        self._model = model
        self._started = monotonic()
        self._deadline = self._started + executor.policy.total_timeout
        self._attempts: list[Attempt] = []
        self._text: list[str] = []
        self._first_token_ms: Optional[int] = None
        self._result: Optional[GatewayResult] = None
        self._reading = False
        self._terminal = AdapterEvent()
        self._iterator = self._execute(message)

    async def __aenter__(self) -> "EventStream":
        return self

    async def __aexit__(self, *args) -> None:
        await self.aclose()

    def __aiter__(self) -> "EventStream":
        return self

    async def __anext__(self) -> GatewayEvent:
        if self._result is not None:
            raise StopAsyncIteration
        if self._reading:
            raise RuntimeError("A model stream supports one reader at a time")
        self._reading = True
        try:
            return await self._iterator.__anext__()
        except StopAsyncIteration:
            assert self._terminal.stop_reason is not None
            return self._finish(self._terminal.stop_reason)
        except GatewayError as error:
            return self._finish(StopReason.ERROR, error)
        except asyncio.CancelledError:
            self._abort()
            raise
        finally:
            self._reading = False

    async def result(self) -> GatewayResult:
        async for _ in self:
            pass
        assert self._result is not None
        return self._result

    async def aclose(self) -> None:
        if self._result is None:
            await self._iterator.aclose()
            self._abort()

    def _abort(self) -> None:
        self._finish(StopReason.ABORTED, GatewayError(
            "已停止生成。", code="client_cancelled", source="client",
        ))

    def _finish(self, reason: StopReason, error: Optional[GatewayError] = None) -> GatewayEvent:
        if error is not None:
            error.provider = self._provider.id
            error.model = self._model.id
            error.request_id = self.request_id
        self._result = GatewayResult(
            self.request_id, "".join(self._text), reason, self._terminal.raw_stop_reason,
            error, tuple(self._attempts), _elapsed(self._started), self._first_token_ms,
            self._overflow(reason, error),
        )
        logger.info(
            "model_request id=%s provider=%s model=%s api=%s reason=%s code=%s attempts=%d duration_ms=%d first_token_ms=%s",
            self.request_id, self._provider.id, self._model.id, self._model.api, reason.value,
            error.code if error else None, len(self._attempts), self._result.duration_ms, self._first_token_ms,
        )
        return GatewayEvent("error" if error else "done", stop_reason=reason, error=error,
                            raw_stop_reason=self._terminal.raw_stop_reason)

    def _overflow(self, reason: StopReason, error: Optional[GatewayError]) -> bool:
        if error:
            return error.code == "context_overflow"
        window = self._model.context_window
        if not window or not self._attempts:
            return False
        usage = self._attempts[-1].usage
        inputs = usage.get("input", 0)
        # Some providers silently fill the window. Keep the actual stop reason intact.
        if reason == StopReason.STOP:
            return inputs > window
        return reason == StopReason.LENGTH and usage.get("output") == 0 and inputs >= window * 0.99

    def _check_terminal(self, item: AdapterEvent) -> None:
        self._terminal = item
        if item.stop_reason in (StopReason.LENGTH, StopReason.TOOL_USE):
            return
        if item.stop_reason != StopReason.STOP:
            raise GatewayError("模型返回了异常结束状态。", code="invalid_upstream_response")
        if not self._text:
            raise GatewayError("模型没有返回正文，请重试。", code="empty_response")
        if self._validate_output is not None:
            try:
                valid = self._validate_output("".join(self._text))
            except ValueError:
                valid = False
            if not valid:
                raise GatewayError("模型输出未通过校验。", code="invalid_output", source="gateway")

    @asynccontextmanager
    async def _attempt(
        self, message: str, state: _Attempt, wait_ms: int,
    ) -> AsyncIterator[AsyncIterator[Union[AdapterEvent, str]]]:
        failure = None
        try:
            adapter = self._provider.adapters[self._model.api]
            stream = adapter.stream(self._provider, self._model, message)
            try:
                yield stream
            finally:
                close = getattr(stream, "aclose", None)
                if close is not None:
                    await close()
        except GatewayError as exc:
            failure = exc
            raise
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as exc:
            failure = _transport_error(exc, state.progress)
            raise failure from exc
        except (asyncio.CancelledError, GeneratorExit):
            failure = GatewayError("已停止生成。", code="client_cancelled", source="client")
            raise
        except Exception as exc:
            logger.error("adapter_failure request_id=%s exception=%s", self.request_id, type(exc).__name__)
            failure = GatewayError("模型调用发生内部错误。", code="internal_error", source="gateway")
            raise failure from exc
        finally:
            record = state.record(len(self._attempts) + 1, wait_ms, failure)
            self._attempts.append(record)
            logger.info("model_attempt request_id=%s attempt=%s", self.request_id, record)

    async def _execute(self, message: str) -> AsyncGenerator[GatewayEvent, None]:
        _validate(self._provider, message)
        key = (self._provider.id, self._model.id)
        policy = self._executor.policy
        wait_ms = 0
        while True:
            if monotonic() >= self._deadline:
                raise _timeout("deadline_exceeded")
            number = len(self._attempts) + 1
            state = _Attempt(policy, self._deadline)
            try:
                with self._executor.limits.acquire(key, first=number == 1):
                    async with self._attempt(message, state, wait_ms) as stream:
                        while True:
                            item = await state.read(stream)
                            if item.text:
                                if self._first_token_ms is None:
                                    self._first_token_ms = _elapsed(self._started)
                                self._text.append(item.text)
                                yield GatewayEvent("delta", text=item.text)
                            if item.stop_reason is not None:
                                self._check_terminal(item)
                                return
            except GatewayError as error:
                delay = retry_delay(
                    error, attempt=number, max_retries=policy.max_retries,
                    remaining=self._deadline - monotonic(), delivered=state.progress,
                )
                if delay is None:
                    raise
            # The network stream and concurrency slot are released before sleeping.
            waiting = monotonic()
            await asyncio.sleep(delay)
            wait_ms = _elapsed(waiting)
