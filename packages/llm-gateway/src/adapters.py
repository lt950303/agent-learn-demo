"""Translate provider-specific SSE streams into gateway events."""

import json
from dataclasses import dataclass, field
from typing import AsyncIterator, Callable, Optional

import httpx

from .errors import GatewayError, http_error, upstream_error, upstream_request_id
from .provider import Model, Provider
from .types import AdapterEvent, StopReason


async def _sse_frames(response: httpx.Response) -> AsyncIterator[tuple[str, str]]:
    """Keep event names (some providers signal errors only there) and flush the last frame."""
    event = ""
    lines = []
    async for line in response.aiter_lines():
        if not line:
            if lines or event == "error":
                yield event, "\n".join(lines)
            lines.clear()
            event = ""
            continue
        key, _, value = line.partition(":")
        if key == "data":
            lines.append(value.removeprefix(" "))
        elif key == "event":
            event = value.removeprefix(" ")
    if lines or event == "error":
        yield event, "\n".join(lines)


def _object(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Expected a string")
    return value


def _payload(provider: Provider, name: str, data: str) -> dict:
    try:
        payload = _object(json.loads(data))
    except (ValueError, RecursionError):
        if name == "error":
            raise upstream_error(provider, {}) from None
        raise
    if name == "error" or payload.get("type") == "error" or payload.get("error") is not None:
        raise upstream_error(provider, payload)
    return payload


def _usage(payload: dict, counters: dict[str, int]) -> Optional[dict[str, int]]:
    # Chat uses a usage frame, Responses attaches counters to response, and
    # Messages splits cumulative counts between message_start and message_delta.
    source = payload.get("response", payload.get("message", payload))
    data = source.get("usage") if isinstance(source, dict) else None
    if not isinstance(data, dict):
        return None
    # Anthropic may repeat uncached input and omit cache reads/writes on an update.
    for key, count in (
        ("input", data.get("input_tokens", data.get("prompt_tokens"))),
        ("output", data.get("output_tokens", data.get("completion_tokens"))),
        ("read", data.get("cache_read_input_tokens")),
        ("write", data.get("cache_creation_input_tokens")),
    ):
        if type(count) is int and count >= 0:
            counters[key] = count
    usage = {}
    if "input" in counters:
        usage["input"] = counters["input"] + counters.get("read", 0) + counters.get("write", 0)
    if "output" in counters:
        usage["output"] = counters["output"]
    total = data.get("total_tokens")
    if type(total) is int and total >= 0:
        usage["total"] = total
    elif "input" in usage and "output" in usage:
        usage["total"] = usage["input"] + usage["output"]
    return usage or None


async def _stream(
    provider: Provider,
    path: str,
    body: dict,
    decode: Callable[[dict], Optional[AdapterEvent]],
    *,
    finish: Optional[Callable[[], AdapterEvent]] = None,
    headers: Optional[dict[str, str]] = None,
) -> AsyncIterator[AdapterEvent]:
    if headers is None:
        headers = {"Authorization": f"Bearer {provider.api_key}"}

    # The executor measures first output and idle time across frames, including heartbeats.
    timeout = httpx.Timeout(None, connect=10, write=60, pool=10)
    async with httpx.AsyncClient(timeout=timeout) as client:
        async with client.stream(
            "POST", f"{provider.base_url.rstrip('/')}/{path}", headers=headers, json=body
        ) as response:
            if not response.is_success:
                raise await http_error(provider, response)
            request_id = upstream_request_id(response.headers)
            if request_id:
                yield AdapterEvent(upstream_request_id=request_id)
            counters: dict[str, int] = {}
            async for name, data in _sse_frames(response):
                if name == "ping":
                    continue
                try:
                    if finish and name != "error" and data.strip() == "[DONE]":
                        event = finish()
                    else:
                        payload = _payload(provider, name, data)
                        # Preserve billed tokens even when decoding the terminal event fails.
                        usage = _usage(payload, counters)
                        if usage:
                            yield AdapterEvent(usage=usage)
                        event = decode(payload)
                except (ValueError, KeyError, TypeError, RecursionError) as exc:
                    raise GatewayError(
                        f"{provider.name} 返回的数据格式异常。", code="invalid_upstream_response"
                    ) from exc
                if event is not None:
                    yield event
                    if event.stop_reason is not None:
                        return

    raise GatewayError(
        f"{provider.name} 连接中断，回复可能不完整。",
        code="stream_interrupted", source="transport", transient=True,
    )


def _invalid_arguments() -> GatewayError:
    return GatewayError("模型返回的工具调用参数无效或不完整。", code="invalid_tool_arguments")


def _argument_text(value: object) -> str:
    if not isinstance(value, str):
        raise _invalid_arguments()
    return value


def _validate_arguments(arguments: object) -> None:
    # A tool signal must never make truncated or non-object arguments look executable.
    try:
        _object(json.loads(_argument_text(arguments)))
    except (ValueError, RecursionError) as exc:
        raise _invalid_arguments() from exc


@dataclass
class _ChatStream:
    provider: Provider
    reason: Optional[str] = None
    arguments: dict[int, str] = field(default_factory=dict)

    def decode(self, chunk: dict) -> Optional[AdapterEvent]:
        choices = chunk["choices"]
        if not isinstance(choices, list):
            raise ValueError("Expected a list of choices")
        if not choices:
            return None
        if self.reason is not None:
            raise ValueError("Unexpected choice after finish reason")
        choice = _object(choices[0])
        reason = choice.get("finish_reason")
        if reason is not None:
            if reason in ("content_filter", "model_context_window_exceeded"):
                raise upstream_error(self.provider, {"code": reason})
            if reason == "network_error":
                raise GatewayError("上游连接中断，回复可能不完整。", code="stream_interrupted", transient=True)
            if reason == "error":
                raise GatewayError("模型生成失败，请重试。", code="upstream_error", transient=True)
            if reason not in ("stop", "end", "length", "tool_calls", "function_call"):
                raise ValueError("Unknown finish reason")
            self.reason = reason

        delta = _object(choice.get("delta", {}) if reason else choice["delta"])
        text = delta.get("content")
        if text is None:
            text = delta.get("refusal")
        progress = bool(delta.get("reasoning_content") or delta.get("reasoning"))
        calls = delta.get("tool_calls") or []
        if delta.get("function_call") is not None:
            calls = [{"function": delta["function_call"]}]
        for call in calls:
            call = _object(call)
            index = call.get("index", 0)
            function = _object(call.get("function", {}))
            fragment = _argument_text(function.get("arguments", ""))
            self.arguments[index] = self.arguments.get(index, "") + fragment
            progress |= bool(call.get("id") or function.get("name") or fragment)
        return AdapterEvent(text="" if text is None else _text(text), progress=progress)

    def finish(self) -> AdapterEvent:
        # Some compatible endpoints send text followed directly by [DONE].
        if self.reason == "length":
            reason = StopReason.LENGTH
        elif self.reason in ("tool_calls", "function_call") or self.arguments:
            for arguments in self.arguments.values():
                _validate_arguments(arguments)
            reason = StopReason.TOOL_USE
        else:
            reason = StopReason.STOP
        return AdapterEvent(stop_reason=reason, raw_stop_reason=self.reason)


@dataclass(frozen=True)
class ChatCompletionsAdapter:
    disable_thinking: bool = False

    def stream(self, provider: Provider, model: Model, message: str) -> AsyncIterator[AdapterEvent]:
        body = {
            "model": model.id,
            "messages": [{"role": "user", "content": message}],
            "stream": True,
        }
        if self.disable_thinking:
            body["thinking"] = {"type": "disabled"}
        stream = _ChatStream(provider)
        return _stream(provider, "chat/completions", body, stream.decode, finish=stream.finish)


@dataclass
class _ResponsesStream:
    provider: Provider
    pending: set[int] = field(default_factory=set)
    has_tools: bool = False

    def decode(self, event: dict) -> Optional[AdapterEvent]:
        kind = _text(event["type"])
        if kind in ("response.output_text.delta", "response.refusal.delta"):
            return AdapterEvent(text=_text(event["delta"]))
        if kind in ("response.reasoning_text.delta", "response.reasoning_summary_text.delta"):
            return AdapterEvent(progress=bool(_text(event["delta"])))
        if kind == "response.function_call_arguments.delta":
            self.pending.add(event["output_index"])
            return AdapterEvent(progress=bool(_argument_text(event.get("delta"))))
        if kind in ("response.output_item.added", "response.output_item.done"):
            item = _object(event["item"])
            if item.get("type") == "function_call":
                self.has_tools = True
                if kind == "response.output_item.added":
                    self.pending.add(event["output_index"])
                else:
                    _validate_arguments(item.get("arguments"))
                    self.pending.discard(event["output_index"])
                return AdapterEvent(progress=True)
        if kind not in ("response.completed", "response.failed", "response.incomplete", "response.cancelled"):
            return None

        response = _object(event.get("response", {}))
        status = response.get("status", kind.removeprefix("response."))
        if response.get("error") is not None or status == "failed" or kind == "response.failed":
            raise upstream_error(self.provider, response)
        if kind == "response.cancelled" or status == "cancelled":
            raise GatewayError("上游取消了本次回复。", code="upstream_error")
        if status != kind.removeprefix("response."):
            raise ValueError("Inconsistent terminal event")

        raw_reason = status
        if status == "incomplete":
            detail = _object(response.get("incomplete_details") or {}).get("reason")
            if detail == "content_filter":
                raise upstream_error(self.provider, {"code": detail})
            if detail != "max_output_tokens":
                raise GatewayError("模型的回复未完成。", code="upstream_error")
            reason = StopReason.LENGTH
            raw_reason = "incomplete.max_output_tokens"
        else:
            if self.pending:
                raise _invalid_arguments()
            for item in response.get("output", []):
                if _object(item).get("type") == "function_call":
                    _validate_arguments(item.get("arguments"))
                    self.has_tools = True
            reason = StopReason.TOOL_USE if self.has_tools else StopReason.STOP
        return AdapterEvent(stop_reason=reason, raw_stop_reason=raw_reason)


@dataclass(frozen=True)
class ResponsesAdapter:
    disable_thinking: bool = False

    def stream(self, provider: Provider, model: Model, message: str) -> AsyncIterator[AdapterEvent]:
        body = {"model": model.id, "input": message, "stream": True, "store": False}
        if self.disable_thinking:
            body["reasoning"] = {"effort": "none"}
        return _stream(provider, "responses", body, _ResponsesStream(provider).decode)


@dataclass
class _MessagesStream:
    provider: Provider
    reason: Optional[str] = None
    has_text: bool = False
    arguments: dict[int, str] = field(default_factory=dict)

    def decode(self, event: dict) -> Optional[AdapterEvent]:
        kind = _text(event["type"])
        if kind == "content_block_start":
            block = _object(event["content_block"])
            if block.get("type") == "tool_use":
                if not isinstance(block.get("input", {}), dict):
                    raise _invalid_arguments()
                self.arguments[event["index"]] = ""
                return AdapterEvent(progress=True)
        if kind == "content_block_delta":
            delta = _object(event["delta"])
            if delta["type"] == "text_delta":
                text = _text(delta["text"])
                self.has_text |= bool(text)
                return AdapterEvent(text=text)
            if delta["type"] == "thinking_delta":
                return AdapterEvent(progress=bool(_text(delta["thinking"])))
            if delta["type"] == "input_json_delta":
                fragment = _argument_text(delta.get("partial_json"))
                if event.get("index") not in self.arguments:
                    raise _invalid_arguments()
                self.arguments[event["index"]] += fragment
                return AdapterEvent(progress=bool(fragment))
        if kind == "content_block_stop" and event.get("index") in self.arguments:
            _validate_arguments(self.arguments.pop(event["index"]) or "{}")
        if kind == "message_delta":
            reason = _object(event["delta"]).get("stop_reason")
            if reason == "refusal":
                raise GatewayError("模型拒绝了本次请求。", code="refusal")
            if reason == "schema_enforcement_failed":
                raise upstream_error(self.provider, {"code": reason})
            if reason in ("sensitive", "content_filter"):
                raise upstream_error(self.provider, {"code": "content_filter"})
            if reason is not None:
                if self.reason is not None:
                    raise ValueError("Duplicate stop reason")
                self.reason = _text(reason)
            return None
        if kind == "message_stop":
            if self.reason == "max_tokens":
                reason = StopReason.LENGTH
            elif self.arguments:
                raise _invalid_arguments()
            elif self.reason == "tool_use":
                reason = StopReason.TOOL_USE
            elif self.reason in ("end_turn", "stop_sequence", "pause_turn"):
                reason = StopReason.STOP
            elif self.reason is None and not self.has_text:
                raise GatewayError("模型没有返回正文。", code="empty_response")
            else:
                raise ValueError("Missing or invalid stop reason")
            return AdapterEvent(stop_reason=reason, raw_stop_reason=self.reason)
        return None


class AnthropicMessagesAdapter:
    def stream(self, provider: Provider, model: Model, message: str) -> AsyncIterator[AdapterEvent]:
        headers = {"x-api-key": provider.api_key, "anthropic-version": "2023-06-01"}
        body = {
            "model": model.id,
            "messages": [{"role": "user", "content": message}],
            "max_tokens": 4096,
            "stream": True,
        }
        return _stream(provider, "messages", body, _MessagesStream(provider).decode, headers=headers)
