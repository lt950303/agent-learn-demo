"""One process-local bucket and concurrency counter per provider/model pair."""

import math
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from typing import Iterator

from .errors import GatewayError


@dataclass(frozen=True)
class ExecutionPolicy:
    max_retries: int = 3
    first_output_timeout: float = 60
    idle_timeout: float = 60
    total_timeout: float = 180
    requests_per_minute: int = 120
    max_concurrency: int = 8

    def __post_init__(self) -> None:
        if not isinstance(self.max_retries, int) or not 0 <= self.max_retries <= 3:
            raise ValueError("max_retries must be between 0 and 3")
        for value in (self.requests_per_minute, self.max_concurrency):
            if not isinstance(value, int) or value < 1:
                raise ValueError("Rate and concurrency limits must be positive integers")
        for value in (self.first_output_timeout, self.idle_timeout, self.total_timeout):
            if not math.isfinite(value) or value <= 0:
                raise ValueError("Timeouts must be finite and positive")


@dataclass
class _Bucket:
    tokens: float
    updated: float
    active: int = 0


class ModelLimits:
    def __init__(self, policy: ExecutionPolicy):
        self._policy = policy
        self._lock = Lock()
        self._buckets: dict[tuple[str, str], _Bucket] = {}

    @contextmanager
    def acquire(self, key: tuple[str, str], *, first: bool) -> Iterator[None]:
        # The same executor may serve different event loops. Never await under this lock.
        with self._lock:
            now = monotonic()
            capacity = self._policy.requests_per_minute
            bucket = self._buckets.setdefault(key, _Bucket(capacity, now))
            if bucket.active >= self._policy.max_concurrency:
                raise GatewayError(
                    "该模型的并发请求已达上限，请稍后重试。",
                    code="model_rate_limited", source="gateway", transient=True,
                )
            if first:
                bucket.tokens = min(capacity, bucket.tokens + (now - bucket.updated) * capacity / 60)
                bucket.updated = now
                if bucket.tokens < 1:
                    raise GatewayError(
                        "该模型请求过于频繁，请稍后重试。",
                        code="model_rate_limited", source="gateway", transient=True,
                        retry_after=(1 - bucket.tokens) * 60 / capacity,
                    )
                bucket.tokens -= 1
            bucket.active += 1
        try:
            yield
        finally:
            with self._lock:
                bucket.active -= 1
