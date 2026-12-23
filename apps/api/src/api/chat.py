from typing import AsyncIterator, Union

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from ..schemas.chat import ChatEvent, ChatRequest, ChatResponse
from ..services.chat import chat_events, complete_chat

router = APIRouter(tags=["chat"])


async def _sse_frames(events: AsyncIterator[ChatEvent]) -> AsyncIterator[str]:
    async for event in events:
        yield f"data: {event.model_dump_json()}\n\n"


@router.post(
    "/chat",
    response_model=ChatResponse,
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
)
async def chat(request: ChatRequest) -> Union[ChatResponse, StreamingResponse]:
    """Send one message to DeepSeek and stream text deltas by default."""
    events = chat_events(request.message)
    if not request.stream:
        return await complete_chat(events)
    return StreamingResponse(
        _sse_frames(events),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
