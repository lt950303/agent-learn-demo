from typing import Literal, Optional

from llm_gateway import StopReason
from pydantic import BaseModel, ConfigDict, Field

from ..core.config import DEFAULT_PROVIDER


class ChatRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    message: str = Field(min_length=1, max_length=2000)
    stream: bool = True
    provider: str = Field(default=DEFAULT_PROVIDER, min_length=1)
    model: Optional[str] = Field(default=None, min_length=1)


class ChatEvent(BaseModel):
    type: Literal["delta", "done", "error"]
    text: str
    stop_reason: Optional[StopReason] = None
    code: Optional[str] = None
    request_id: Optional[str] = None
    retry_after: Optional[float] = None


class ChatResponse(BaseModel):
    reply: str
    events: list[ChatEvent]
    stop_reason: StopReason
    request_id: str
    code: Optional[str] = None
    detail: Optional[str] = None
    retry_after: Optional[float] = None


class ChatFailure(BaseModel):
    """A failed non-streaming call can also carry partial output."""

    code: str
    detail: str
    request_id: str
    retry_after: Optional[float] = None
    reply: Optional[str] = None
    events: Optional[list[ChatEvent]] = None
    stop_reason: Optional[StopReason] = None
