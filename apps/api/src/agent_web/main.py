"""Agent API with optional hosting for the built React playground."""

import asyncio
import json
from pathlib import Path
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from agent_core import run_demo
from agent_tools import read_example

WEB_DIST = Path(__file__).resolve().parents[3] / "web" / "dist"
app = FastAPI(title="Agent Lab")


class ChatRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    prompt: str = Field(min_length=1, max_length=2000)
    stream: bool = True


@app.get("/api/health")
async def health():
    return {"status": "ok", "model": "demo"}


async def events(prompt: str) -> AsyncIterator[dict[str, str]]:
    try:
        async for kind, text in run_demo(prompt, read_example=read_example):
            yield {"type": kind, "text": text}
    except (OSError, ValueError):
        yield {"type": "error", "text": "无法读取示例，请检查项目根目录的 hello.py。"}


async def stream_events(prompt: str) -> AsyncIterator[str]:
    async for event in events(prompt):
        # Slow the offline fixture down just enough to see each step.
        if event["type"] in ("result", "delta"):
            await asyncio.sleep(0.3)
        yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


@app.post("/api/chat")
async def chat(request: ChatRequest):
    if request.stream:
        return StreamingResponse(
            stream_events(request.prompt),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
    trace = [event async for event in events(request.prompt)]
    reply = "".join(event["text"] for event in trace if event["type"] == "delta")
    return {"reply": reply, "events": trace}


# Register API routes first so development also works without a frontend build.
if (WEB_DIST / "index.html").is_file():
    app.mount("/", StaticFiles(directory=WEB_DIST, html=True), name="web")
else:
    @app.get("/", include_in_schema=False)
    async def build_instructions():
        return PlainTextResponse(
            "请用 npm --prefix apps/web run dev 启动前端，或执行 "
            "npm --prefix apps/web run build 后重启此服务。",
            status_code=503,
        )
