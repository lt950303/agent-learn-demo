"""Compatibility entry point for callers of the original DeepSeek client."""

from typing import AsyncIterator

from .provider import GatewayError as DeepSeekError
from .providers import deepseek_provider

__all__ = ["DeepSeekError", "stream_deepseek"]


def stream_deepseek(
    message: str, *, api_key: str, base_url: str, model: str
) -> AsyncIterator[str]:
    provider = deepseek_provider(
        {
            "DEEPSEEK_API_KEY": api_key,
            "DEEPSEEK_BASE_URL": base_url,
            "DEEPSEEK_MODEL": model,
        }
    )
    return provider.stream(message)
