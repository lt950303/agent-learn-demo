"""Retry eligibility depends on both the failure and the request's lifecycle."""

import random
from typing import Optional

from .errors import GatewayError


def retry_delay(
    error: GatewayError, *, attempt: int, max_retries: int, remaining: float, delivered: bool
) -> Optional[float]:
    if delivered or not error.transient or not error.safe_to_replay or attempt > max_retries:
        return None
    delay = error.retry_after
    if delay is None:
        delay = 0.5 * 2 ** (attempt - 1) * random.uniform(0.75, 1.0)
    # Never shorten a server's minimum wait to fit the deadline.
    return delay if 0 <= delay <= 60 and delay < remaining else None
