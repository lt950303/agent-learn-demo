"""演示直接回复，以及读取一次示例文件后再回复。"""

from typing import AsyncIterator, Callable, Optional

from llm_gateway import demo_model

Event = tuple[str, str]
Model = Callable[[str, Optional[str]], AsyncIterator[Event]]


async def run_demo(
    prompt: str, *, read_example: Callable[[], str], model: Model = demo_model
) -> AsyncIterator[Event]:
    source = None
    while True:
        async for event in model(prompt, source):
            if event[0] == "delta":
                yield event
                continue
            if event != ("tool", "hello.py") or source is not None:
                raise ValueError("演示仅支持读取一次 hello.py")
            yield event
            source = read_example()
            yield "result", source
            break  # 将工具结果交给下一次模型调用。
        else:
            yield "done", ""
            return
