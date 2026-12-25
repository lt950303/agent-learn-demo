"""A provider owns its model catalog and the implementations of its APIs."""

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import AsyncIterator, Callable, Mapping, Optional, Protocol, Union

from .errors import GatewayError, SelectionError
from .executor import EventStream, Executor, default_executor
from .types import AdapterEvent, StopReason


@dataclass(frozen=True)
class Model:
    id: str
    api: str
    context_window: Optional[int] = None


class Adapter(Protocol):
    def stream(self, provider: "Provider", model: Model, message: str) -> AsyncIterator[Union[AdapterEvent, str]]:
        """Report protocol progress and a terminal reason. Legacy adapters yield text only."""
        ...


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    base_url: str
    api_key: str = field(repr=False)
    default_model: str
    models: tuple[Model, ...]
    adapters: Mapping[str, Adapter] = field(repr=False)
    api_key_name: str = "API 密钥"

    def __post_init__(self) -> None:
        object.__setattr__(self, "models", tuple(self.models))
        object.__setattr__(self, "adapters", MappingProxyType(dict(self.adapters)))
        ids = set()
        for model in self.models:
            if not model.id or model.id in ids:
                raise ValueError(f"{self.id} 模型 ID 为空或重复：{model.id!r}")
            if not model.api or model.api not in self.adapters:
                raise ValueError(f"{self.id}/{model.id} 缺少 {model.api} 适配器")
            if model.context_window is not None and model.context_window <= 0:
                raise ValueError("上下文窗口必须为正数")
            ids.add(model.id)
        if self.default_model not in ids:
            raise ValueError(f"{self.id} 的默认模型未注册：{self.default_model}")

    def get_model(self, model_id: Optional[str] = None) -> Model:
        selected = self.default_model if model_id is None else model_id
        for model in self.models:
            if model.id == selected:
                return model
        raise SelectionError(f"{self.name} 未注册该模型。")

    def events(
        self, message: str, *, model_id: Optional[str] = None, executor: Executor = default_executor,
        validate_output: Optional[Callable[[str], bool]] = None,
    ) -> EventStream:
        # Resolve before returning an iterator so HTTP can reject invalid selections before SSE.
        model = self.get_model(model_id)
        return executor.open(self, model, message, validate_output=validate_output)

    def stream(self, message: str, *, model_id: Optional[str] = None) -> AsyncIterator[str]:
        """Compatibility API: never silently present a truncated reply as complete."""
        return _text(self.events(message, model_id=model_id))


async def _text(events: EventStream) -> AsyncIterator[str]:
    async with events:
        async for event in events:
            if event.error:
                raise event.error
            if event.type == "delta":
                yield event.text
            elif event.stop_reason != StopReason.STOP:
                raise GatewayError(
                    "模型的回复未完成，请通过 events() 查看结束原因。",
                    code="incomplete_response", source="gateway", request_id=events.request_id,
                )
