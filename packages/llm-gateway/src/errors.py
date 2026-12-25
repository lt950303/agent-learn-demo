"""Public gateway failures and normalization of upstream HTTP and stream errors."""

import json
import math
import re
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Optional

import httpx

if TYPE_CHECKING:
    from .provider import Provider


class GatewayError(Exception):
    """Only the message is intended for display. The executor fills in call metadata."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "upstream_error",
        source: str = "upstream",
        transient: bool = False,
        safe_to_replay: bool = False,
        upstream_status: Optional[int] = None,
        upstream_code: Optional[str] = None,
        retry_after: Optional[float] = None,
        upstream_request_id: Optional[str] = None,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        request_id: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.source = source
        self.transient = transient
        self.safe_to_replay = safe_to_replay
        self.upstream_status = upstream_status
        self.upstream_code = upstream_code
        self.retry_after = retry_after
        self.upstream_request_id = upstream_request_id
        self.provider = provider
        self.model = model
        self.request_id = request_id


class SelectionError(GatewayError):
    def __init__(self, message: str, code: str = "model_not_found") -> None:
        super().__init__(message, code=code, source="gateway")


# Only keep recognized provider codes. Some compatible servers put arbitrary
# text (including credentials or prompt fragments) in the code or type field.
_PROVIDER_CODES = {
    "invalid_api_key": "upstream_auth_failed",
    "authentication_error": "upstream_auth_failed",
    "permission_error": "upstream_permission_denied",
    "permission_denied": "upstream_permission_denied",
    "insufficient_balance": "upstream_quota_exhausted",
    "insufficient_quota": "upstream_quota_exhausted",
    "billing_hard_limit_reached": "upstream_quota_exhausted",
    "rate_limit_error": "upstream_rate_limited",
    "rate_limit_exceeded": "upstream_rate_limited",
    "overloaded_error": "upstream_unavailable",
    "server_error": "upstream_unavailable",
    "model_not_found": "model_not_found",
    "invalid_request_error": "invalid_request",
    "invalid_parameter_error": "invalid_request",
    "unsupported_parameter": "unsupported_feature",
    "unsupported_feature": "unsupported_feature",
    "schema_enforcement_failed": "invalid_output",
    "context_length_exceeded": "context_overflow",
    "model_context_window_exceeded": "context_overflow",
    "prompt_too_long": "context_overflow",
    "request_too_large": "request_too_large",
    "content_filter": "content_filtered",
    "content_policy_violation": "content_filtered",
    "content_filter_error": "content_filtered",
}
_HTTP_CODES = {
    400: "invalid_request",
    401: "upstream_auth_failed",
    402: "upstream_quota_exhausted",
    403: "upstream_permission_denied",
    404: "model_not_found",
    408: "upstream_unavailable",
    409: "upstream_unavailable",
    413: "request_too_large",
    422: "invalid_request",
    429: "upstream_rate_limited",
}


def _classify(status: Optional[int], tag: Optional[str], message: str) -> str:
    code = _PROVIDER_CODES.get(tag) if tag else None
    if code and code not in ("invalid_request", "upstream_rate_limited"):
        return code
    # Some APIs report only a generic error type. Inspect short, specific
    # phrases locally, without retaining any part of the message.
    if status in (None, 400, 403, 429) and any(phrase in message for phrase in (
        "insufficient balance", "insufficient account balance", "exceeded your current quota",
        "credit balance is too low", "quota exceeded", "billing hard limit", "余额不足",
    )):
        return "upstream_quota_exhausted"
    if code == "upstream_rate_limited":
        return code
    if status in (None, 400, 422) and any(phrase in message for phrase in (
        "maximum context length", "exceeds the context window", "context length exceeded",
        "context window exceeded", "prompt is too long", "prompt too long",
    )):
        return "context_overflow"
    if status is not None:
        if 500 <= status < 600:
            return "upstream_unavailable"
        return _HTTP_CODES.get(status, code or "upstream_error")
    return code or "upstream_error"


def _public_message(provider: "Provider", code: str, status: Optional[int]) -> str:
    name = provider.name
    if code == "upstream_quota_exhausted" and status == 403:
        return f"{name} 上游账户余额不足（HTTP 403）。请检查 {provider.api_key_name} 对应的账户。"
    http = f"（HTTP {status}）" if status is not None else ""
    messages = {
        "upstream_auth_failed": f"{name} 认证失败，请检查 {provider.api_key_name}。",
        "upstream_permission_denied": f"{name} 上游拒绝访问{http}。请检查服务地址、密钥和模型权限。",
        "upstream_quota_exhausted": f"{name} 账户余额不足或额度已用尽，请检查账户。",
        "upstream_rate_limited": f"{name} 请求过于频繁，请稍后重试。",
        "upstream_unavailable": f"{name} 服务暂时不可用{http}，请稍后重试。",
        "model_not_found": f"{name} 找不到指定的模型，请检查模型和服务地址。",
        "invalid_request": f"{name} 请求参数无效，请检查输入。",
        "unsupported_feature": f"{name} 不支持请求中的功能或参数。",
        "invalid_output": f"{name} 的输出未通过格式校验。",
        "context_overflow": f"输入超出 {name} 的上下文长度限制，请缩短输入。",
        "request_too_large": f"请求超过 {name} 的大小限制，请缩小请求。",
        "content_filtered": f"{name} 的内容安全策略阻止了本次生成。",
    }
    default = f"{name} 请求失败{http}。" if http else f"{name} 模型生成失败，请重试。"
    return messages.get(code, default)


def upstream_error(
    provider: "Provider",
    payload: object,
    *,
    status: Optional[int] = None,
    retry_after: Optional[float] = None,
) -> GatewayError:
    """Classify one upstream failure. With no HTTP status this is a stream error."""
    error = payload if isinstance(payload, dict) else {}
    if isinstance(error.get("error"), dict):
        error = error["error"]
    tag = None
    for field in ("code", "type"):
        value = error.get(field)
        if isinstance(value, str) and len(value) <= 64 and value.lower() in _PROVIDER_CODES:
            tag = value.lower()
            break
    message = error.get("message")
    code = _classify(status, tag, message[:1024].lower() if isinstance(message, str) else "")
    transient = code in ("upstream_rate_limited", "upstream_unavailable")
    # A transient failure can still mean the server already ran the request.
    return GatewayError(
        _public_message(provider, code, status),
        code=code,
        provider=provider.id,
        transient=transient,
        safe_to_replay=transient and status in (429, 503, 529),
        upstream_status=status,
        upstream_code=tag,
        retry_after=retry_after if transient else None,
    )


def _retry_after(headers: httpx.Headers) -> Optional[float]:
    for header, scale in (("retry-after-ms", 1000), ("retry-after", 1)):
        value = headers.get(header, "").strip()
        if not value:
            continue
        try:
            delay = float(value) / scale
        except ValueError:
            if header == "retry-after-ms":
                continue
            try:
                when = parsedate_to_datetime(value)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                delay = max(0.0, when.timestamp() - time.time())
            except (TypeError, ValueError, OverflowError, OSError):
                continue
        if math.isfinite(delay) and delay >= 0:
            return delay
    return None


async def _error_payload(response: httpx.Response) -> object:
    data = bytearray()
    try:
        async for chunk in response.aiter_bytes():
            if len(data) + len(chunk) > 8192:
                return None
            data.extend(chunk)
        return json.loads(data)
    except (ValueError, RecursionError, httpx.HTTPError):
        return None


def upstream_request_id(headers: httpx.Headers) -> Optional[str]:
    request_id = headers.get("x-request-id") or headers.get("request-id")
    if request_id and re.fullmatch(r"[a-zA-Z0-9._:-]{1,128}", request_id):
        return request_id
    return None


async def http_error(provider: "Provider", response: httpx.Response) -> GatewayError:
    """Read only a bounded error body while the response stream is open."""
    headers = response.headers
    error = upstream_error(
        provider,
        await _error_payload(response),
        status=response.status_code,
        retry_after=_retry_after(headers),
    )
    if headers.get("x-should-retry", "").strip().lower() == "false":
        error.safe_to_replay = False
    error.upstream_request_id = upstream_request_id(headers)
    return error
