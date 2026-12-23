from typing import AsyncIterator

from agent_core import Event, run_demo
from agent_tools import read_example

from ..schemas.chat import ChatEvent, ChatResponse


async def _demo_events(prompt: str) -> AsyncIterator[Event]:
    try:
        async for event in run_demo(prompt, read_example=read_example):
            yield event
    except (OSError, ValueError):
        yield "error", "无法读取示例，请检查项目根目录的 hello.py。"


async def chat_events(prompt: str) -> AsyncIterator[ChatEvent]:
    async for kind, text in _demo_events(prompt):
        yield ChatEvent.model_validate({"type": kind, "text": text})


async def complete_chat(prompt: str) -> ChatResponse:
    events = [event async for event in chat_events(prompt)]
    reply = "".join(event.text for event in events if event.type == "delta")
    return ChatResponse(reply=reply, events=events)
