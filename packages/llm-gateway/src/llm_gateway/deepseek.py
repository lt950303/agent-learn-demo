"""Stream the assistant's visible text from DeepSeek Chat Completions."""

import json
from typing import AsyncIterator

import httpx


class DeepSeekError(Exception):
    """A failure with a message safe to show to the caller."""


async def _read_text(response: httpx.Response) -> AsyncIterator[str]:
    received_text = False
    async for line in response.aiter_lines():
        # DeepSeek sends one JSON object per data line, with occasional keep-alives.
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            if not received_text:
                raise DeepSeekError("DeepSeek 没有返回正文，请重试。")
            return

        try:
            chunk = json.loads(data)
            if "error" in chunk:
                raise DeepSeekError("DeepSeek 生成失败，请重试。")
            choices = chunk["choices"]
            if choices == []:
                continue
            choice = choices[0]
            text = choice["delta"].get("content")
            finish = choice.get("finish_reason")
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            raise DeepSeekError("DeepSeek 返回的数据格式异常。") from exc

        if text is not None and not isinstance(text, str):
            raise DeepSeekError("DeepSeek 返回的正文格式异常。")
        if text:
            received_text = True
            yield text
        if finish not in (None, "stop"):
            raise DeepSeekError("DeepSeek 的回复未完成，请调整问题后重试。")

    raise DeepSeekError("DeepSeek 连接中断，回复可能不完整。")


async def stream_deepseek(
    message: str, *, api_key: str, base_url: str, model: str
) -> AsyncIterator[str]:
    body = {
        "model": model,
        "messages": [{"role": "user", "content": message}],
        "thinking": {"type": "disabled"},
        "stream": True,
    }
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=10)) as client:
            async with client.stream(
                "POST",
                f"{base_url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json=body,
            ) as response:
                response.raise_for_status()
                async for text in _read_text(response):
                    yield text
    except httpx.HTTPStatusError as exc:
        errors = {
            401: "DeepSeek 认证失败，请检查 DEEPSEEK_API_KEY。",
            402: "DeepSeek 账户余额不足。",
            429: "DeepSeek 请求过于频繁，请稍后重试。",
        }
        status = exc.response.status_code
        raise DeepSeekError(errors.get(status, f"DeepSeek 请求失败（HTTP {status}）。")) from exc
    except httpx.TimeoutException as exc:
        raise DeepSeekError("DeepSeek 响应超时，请重试。") from exc
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as exc:
        raise DeepSeekError("无法连接 DeepSeek，请检查网络或服务地址。") from exc
