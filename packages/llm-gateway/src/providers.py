"""Built-in provider factories. Only server configuration can extend a catalog."""

from typing import Mapping

from .adapters import ChatCompletionsAdapter, ResponsesAdapter
from .provider import Model, Provider, SelectionError


def deepseek_provider(env: Mapping[str, str]) -> Provider:
    default = env.get("DEEPSEEK_MODEL", "").strip() or "deepseek-v4-flash"
    models = (
        Model("deepseek-v4-flash", "openai-completions"),
        Model("deepseek-v4-pro", "openai-responses"),
    )
    if not any(model.id == default for model in models):
        models += (Model(default, "openai-completions"),)
    return Provider(
        id="deepseek",
        name="DeepSeek",
        base_url=env.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip(),
        api_key_name="DEEPSEEK_API_KEY",
        api_key=env.get("DEEPSEEK_API_KEY", "").strip(),
        default_model=default,
        models=models,
        adapters={
            "openai-completions": ChatCompletionsAdapter(disable_thinking=True),
            "openai-responses": ResponsesAdapter(disable_thinking=True),
        },
    )


def openai_provider(env: Mapping[str, str]) -> Provider:
    default = env.get("OPENAI_MODEL", "").strip() or "gpt-5.4"
    ids = dict.fromkeys(("gpt-5.4", "gpt-6.1-sol", default))
    return Provider(
        id="openai",
        name="OpenAI",
        base_url=env.get("OPENAI_BASE_URL", "https://api.openai.com/v1").strip(),
        api_key_name="OPENAI_API_KEY",
        api_key=env.get("OPENAI_API_KEY", "").strip(),
        default_model=default,
        models=tuple(Model(model_id, "openai-responses") for model_id in ids),
        adapters={"openai-responses": ResponsesAdapter()},
    )


_FACTORIES = {
    "deepseek": deepseek_provider,
    "openai": openai_provider,
}


def provider_ids() -> tuple[str, ...]:
    return tuple(_FACTORIES)


def create_provider(provider_id: str, env: Mapping[str, str]) -> Provider:
    factory = _FACTORIES.get(provider_id)
    if factory is None:
        raise SelectionError("未注册该模型服务商。", code="provider_not_found")
    return factory(env)
