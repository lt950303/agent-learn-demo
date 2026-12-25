"""Map gateway events once for both SSE and aggregated JSON clients."""

from llm_gateway import EventStream, GatewayEvent, StopReason

from ..core.config import get_provider
from ..schemas.chat import ChatEvent, ChatRequest, ChatResponse


def chat_events(request: ChatRequest) -> EventStream:
    provider = get_provider(request.provider)
    return provider.events(request.message, model_id=request.model)


def chat_event(event: GatewayEvent) -> ChatEvent:
    if event.error:
        error = event.error
        return ChatEvent(
            type="error", text=str(error), code=error.code, request_id=error.request_id,
            retry_after=error.retry_after, stop_reason=event.stop_reason,
        )
    # Keep the original delta and normal done frames compact.
    reason = None if event.stop_reason == StopReason.STOP else event.stop_reason
    return ChatEvent(type=event.type, text=event.text, stop_reason=reason)


async def complete_chat(stream: EventStream) -> ChatResponse:
    events = [chat_event(event) async for event in stream]
    result = await stream.result()
    return ChatResponse(
        reply=result.text, events=events, request_id=result.request_id, stop_reason=result.stop_reason,
        code=result.error.code if result.error else None,
        detail=str(result.error) if result.error else None,
        retry_after=result.error.retry_after if result.error else None,
    )
