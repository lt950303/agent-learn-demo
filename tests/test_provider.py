from dataclasses import replace
from unittest import IsolatedAsyncioTestCase

from llm_gateway import Model, Provider, SelectionError, create_provider
from llm_gateway.deepseek import DeepSeekError, stream_deepseek


class RecordingAdapter:
    def __init__(self):
        self.calls = []

    async def stream(self, provider, model, message):
        self.calls.append((provider.id, model.id, message))
        yield model.api


class ProviderTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.first = RecordingAdapter()
        self.second = RecordingAdapter()
        self.provider = Provider(
            id="mixed",
            name="Mixed",
            base_url="https://mixed.test",
            api_key="test-secret",
            default_model="a",
            models=(Model("a", "api-a"), Model("b", "api-b")),
            adapters={"api-a": self.first, "api-b": self.second},
        )

    async def test_model_selects_adapter_within_one_provider(self):
        stream = self.provider.stream("hello", model_id="b")
        self.assertEqual([text async for text in stream], ["api-b"])
        self.assertEqual(self.second.calls, [("mixed", "b", "hello")])
        self.assertEqual(self.first.calls, [])

        default = self.provider.stream("again")
        self.assertEqual([text async for text in default], ["api-a"])
        self.assertEqual(self.first.calls, [("mixed", "a", "again")])
        self.assertEqual(len(self.second.calls), 1)

    def test_same_model_id_can_resolve_differently_across_providers(self):
        env = {"DEEPSEEK_MODEL": "shared", "OPENAI_MODEL": "shared"}
        one = create_provider("deepseek", env)
        two = create_provider("openai", env)
        self.assertEqual(one.get_model("shared").api, "openai-completions")
        self.assertEqual(two.get_model("shared").api, "openai-responses")
        with self.assertRaises(SelectionError):
            two.get_model("deepseek-v4-flash")

    def test_openai_builtin_models_share_an_adapter_and_keep_the_configured_default(self):
        for default in ("gpt-5.4", "gpt-6.1-sol"):
            with self.subTest(default=default):
                provider = create_provider("openai", {"OPENAI_MODEL": default})
                self.assertEqual(provider.get_model().id, default)
                self.assertEqual(
                    provider.models,
                    (Model("gpt-5.4", "openai-responses"), Model("gpt-6.1-sol", "openai-responses")),
                )

    def test_rejects_inconsistent_catalogs_at_construction(self):
        for changes in (
            {"models": (Model("a", "api-a"), Model("a", "api-b"))},
            {"default_model": "unregistered"},
            {"adapters": {"api-a": self.first}},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(self.provider, **changes)

    def test_unknown_model_does_not_fall_back_to_default(self):
        with self.assertRaises(SelectionError):
            self.provider.stream("hello", model_id="missing")
        self.assertNotIn("test-secret", repr(self.provider))

    async def test_original_deepseek_client_keeps_its_error_contract(self):
        stream = stream_deepseek("hello", api_key="", base_url="https://test.invalid", model="chat")
        with self.assertRaisesRegex(DeepSeekError, "DEEPSEEK_API_KEY"):
            await stream.__anext__()
