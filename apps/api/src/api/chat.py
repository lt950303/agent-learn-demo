import asyncio
import math
from typing import Optional
from uuid import uuid4

from fastapi import APIRouter, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from llm_gateway import EventStream, GatewayError, GatewayEvent, SelectionError
from starlette.types import Receive, Scope, Send

from ..schemas.chat import ChatFailure, ChatRequest, ChatResponse
from ..services.chat import chat_event, chat_events, complete_chat

router = APIRouter(tags=["chat"])

_STATUS = {
    "invalid_request": 400, "unsupported_feature": 400, "context_overflow": 400,
    "request_too_large": 413, "model_not_found": 404,
    "content_filtered": 400, "refusal": 400,
    "model_rate_limited": 429, "upstream_rate_limited": 429,
    "configuration_error": 500, "internal_error": 500, "upstream_unavailable": 503,
    "deadline_exceeded": 504, "connect_timeout": 504, "first_output_timeout": 504,
    "idle_timeout": 504, "write_timeout": 504,
}


async def validation_error(request: Request, exc: RequestValidationError) -> Response:
    if request.url.path != "/chat":
        return await request_validation_exception_handler(request, exc)
    # The default validation body includes rejected input, potentially even API keys.
    request_id = uuid4().hex
    unsupported = any(
        error["type"] == "extra_forbidden" and error["loc"][-1] in ("tools", "response_format", "images")
        for error in exc.errors()
    )
    return JSONResponse(
        {
            "code": "unsupported_feature" if unsupported else "invalid_request",
            "detail": "当前对话仅支持文本输入。" if unsupported else "请检查对话参数，消息须为 1 到 2000 个字符。",
            "request_id": request_id,
        },
        status_code=422, headers={"Cache-Control": "no-store", "X-Request-ID": request_id},
    )


def _json(
    headers: dict[str, str], error: Optional[GatewayError] = None, response: Optional[ChatResponse] = None,
) -> JSONResponse:
    status = 200
    if error:
        # /chat has historically treated an unknown local selection as a bad request.
        status = 400 if isinstance(error, SelectionError) else _STATUS.get(error.code, 502)
        if error.retry_after is not None:
            headers["Retry-After"] = str(math.ceil(error.retry_after))
    if response is not None:
        body = response.model_dump(mode="json", exclude_none=True)
    else:
        assert error is not None
        body = {"detail": str(error), "code": error.code, "request_id": headers["X-Request-ID"]}
        if error.retry_after is not None:
            body["retry_after"] = error.retry_after
    return JSONResponse(body, status_code=status, headers=headers)


def _frame(event: GatewayEvent) -> bytes:
    return f"data: {chat_event(event).model_dump_json(exclude_none=True)}\n\n".encode()


async def _disconnect(receive: Receive) -> None:
    while (await receive())["type"] != "http.disconnect":
        pass


class ChatHTTPResponse(Response):
    """Listen for disconnects even during initial connection, retry waits and JSON generation."""

    def __init__(self, events: EventStream, stream: bool):
        super().__init__()
        self.events = events
        self.stream = stream

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        delivery = asyncio.create_task(self._deliver(scope, receive, send))
        disconnected = asyncio.create_task(_disconnect(receive))
        try:
            done, _ = await asyncio.wait((delivery, disconnected), return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except OSError:
            # ASGI servers may signal disconnect on send before receive gets it.
            return
        finally:
            delivery.cancel()
            disconnected.cancel()
            await asyncio.gather(delivery, disconnected, return_exceptions=True)

    async def _deliver(self, scope: Scope, receive: Receive, send: Send) -> None:
        async with self.events as events:
            headers = {"Cache-Control": "no-store", "X-Request-ID": events.request_id}
            if not self.stream:
                response = await complete_chat(events)
                result = await events.result()
                await _json(headers, result.error, response)(scope, receive, send)
                return

            # Do not commit HTTP 200 before preflight and all eligible retries finish.
            first = await events.__anext__()
            if first.error:
                await _json(headers, first.error)(scope, receive, send)
                return
            headers.update({"Content-Type": "text/event-stream; charset=utf-8", "X-Accel-Buffering": "no"})
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]})
            await send({"type": "http.response.body", "body": _frame(first), "more_body": True})
            async for event in events:
                await send({"type": "http.response.body", "body": _frame(event), "more_body": True})
            await send({"type": "http.response.body", "body": b""})


@router.post(
    "/chat",
    response_model=ChatResponse,
    responses={
        200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}},
        **{status: {"model": ChatFailure} for status in (400, 404, 413, 422, 429, 500, 502, 503, 504)},
    },
)
async def chat(request: ChatRequest) -> Response:
    """Select a provider and one of its models, then stream text by default."""
    try:
        events = chat_events(request)
    except SelectionError as exc:
        return _json({"Cache-Control": "no-store", "X-Request-ID": uuid4().hex}, exc)
    return ChatHTTPResponse(events, request.stream)
