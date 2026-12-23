from typing import AsyncIterator

from llm_gateway.deepseek import DeepSeekError, stream_deepseek

from ..core.config import DeepSeekSettings
from ..schemas.chat import ChatEvent, ChatResponse


async def chat_events(message: str) -> AsyncIterator[ChatEvent]:
    settings = DeepSeekSettings()
    if not settings.api_key:
        yield ChatEvent(type="error", text="请在 apps/api/.env 中配置 DEEPSEEK_API_KEY 并重启服务。")
        return

    try:
        async for text in stream_deepseek(
            message, api_key=settings.api_key, base_url=settings.base_url, model=settings.model
        ):
            yield ChatEvent(type="delta", text=text)
    except DeepSeekError as exc:
        yield ChatEvent(type="error", text=str(exc))
        return
    yield ChatEvent(type="done", text="")


async def complete_chat(stream: AsyncIterator[ChatEvent]) -> ChatResponse:
    events = [event async for event in stream]
    reply = "".join(event.text for event in events if event.type == "delta")
    return ChatResponse(reply=reply, events=events)
