"""Wire-independent events for a single model call."""

from dataclasses import dataclass
from enum import Enum
from typing import Literal, Optional

from .errors import GatewayError


class StopReason(str, Enum):
    STOP = "stop"
    LENGTH = "length"
    TOOL_USE = "toolUse"
    ERROR = "error"
    ABORTED = "aborted"


@dataclass(frozen=True)
class AdapterEvent:
    """Internal progress can reset timeouts without emitting visible text."""

    text: str = ""
    progress: bool = False
    stop_reason: Optional[StopReason] = None
    raw_stop_reason: Optional[str] = None
    usage: Optional[dict[str, int]] = None
    upstream_request_id: Optional[str] = None


@dataclass(frozen=True)
class GatewayEvent:
    type: Literal["delta", "done", "error"]
    text: str = ""
    stop_reason: Optional[StopReason] = None
    error: Optional[GatewayError] = None
    raw_stop_reason: Optional[str] = None


@dataclass(frozen=True)
class Attempt:
    number: int
    upstream_request_id: Optional[str]
    wait_ms: int
    duration_ms: int
    first_token_ms: Optional[int]
    usage: dict[str, int]
    error_code: Optional[str]


@dataclass(frozen=True)
class GatewayResult:
    request_id: str
    text: str
    stop_reason: StopReason
    raw_stop_reason: Optional[str]
    error: Optional[GatewayError]
    attempts: tuple[Attempt, ...]
    duration_ms: int
    first_token_ms: Optional[int]
    context_overflow: bool

    @property
    def usage(self) -> dict[str, int]:
        """Last attempt's known counters only. Missing keys are unreported."""
        return dict(self.attempts[-1].usage) if self.attempts else {}
