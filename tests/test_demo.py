from pathlib import Path
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock

from agent_core import run_demo


class DemoTests(IsolatedAsyncioTestCase):
    async def test_read_example_then_explain(self):
        source = (Path(__file__).resolve().parents[1] / "hello.py").read_text(encoding="utf-8")
        read = Mock(return_value=source)
        events = [e async for e in run_demo("hello.py 做了什么？", read_example=read)]

        read.assert_called_once_with()
        self.assertEqual(events[:2], [("tool", "hello.py"), ("result", source)])
        answer = "".join(text for kind, text in events if kind == "delta")
        self.assertIn(".venv", answer)
        self.assertIn("Hello, Python!", answer)
        self.assertEqual(events[-1], ("done", ""))

    async def test_direct_replies(self):
        read = Mock()
        events = [e async for e in run_demo("请分两段回复已退款", read_example=read)]
        self.assertEqual(events, [("delta", "已"), ("delta", "退款"), ("done", "")])
        for prompt, expected in [("什么是 agent？", "智能体"), ("天气如何？", "离线演示")]:
            events = [e async for e in run_demo(prompt, read_example=read)]
            self.assertIn(expected, events[0][1])
            self.assertEqual(events[-1], ("done", ""))
        read.assert_not_called()

    async def test_repeated_tool_request_is_rejected(self):
        async def repeat(prompt, source):
            yield "tool", "hello.py"

        read = Mock(return_value="example")
        with self.assertRaises(ValueError):
            async for _ in run_demo("test", read_example=read, model=repeat):
                pass
        read.assert_called_once_with()
