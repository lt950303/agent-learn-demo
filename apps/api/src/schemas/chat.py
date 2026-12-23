from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ChatRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    prompt: str = Field(min_length=1, max_length=2000)
    stream: bool = True


class ChatEvent(BaseModel):
    type: Literal["tool", "result", "delta", "done", "error"]
    text: str


class ChatResponse(BaseModel):
    reply: str
    events: list[ChatEvent]
