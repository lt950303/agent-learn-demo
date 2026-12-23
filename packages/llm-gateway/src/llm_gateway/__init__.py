"""用固定回复演示一次异步模型调用，无需密钥或网络。"""

from typing import AsyncIterator, Optional


async def demo_model(prompt: str, source: Optional[str]) -> AsyncIterator[tuple[str, str]]:
    question = prompt.casefold()
    if source is not None:
        markers = ("sys.prefix", ".venv", 'print("Hello, Python!")')
        if not all(part in source for part in markers):
            yield "delta", "已读取 hello.py。它和预设示例不同，请查看工具返回的源码。"
            return
        yield "delta", "直接运行 hello.py 时，脚本先检查 Python 是否来自项目的 .venv 虚拟环境。"
        yield "delta", "如果环境不对，它会提示用 .venv/bin/python hello.py 运行并退出。"
        yield "delta", "如果环境正确，它会输出「Hello, Python!」。"
    elif "hello.py" in question:
        yield "tool", "hello.py"
    elif "已退款" in question or ("流式" in question and "退款" in question):
        yield "delta", "已"
        yield "delta", "退款"
    elif "agent" in question or "智能体" in question:
        yield "delta", "Agent（智能体）能围绕一个目标，决定下一步要做什么。"
        yield "delta", "例如，你问一个脚本做了什么，Agent 可以先请求读取文件，"
        yield "delta", "再根据工具返回的源码解释脚本的行为。"
    else:
        yield "delta", "当前是离线演示。可以问我「hello.py 做了什么？」或「什么是 Agent？」，"
        yield "delta", "也可以让我分两段回复「已退款」。"
