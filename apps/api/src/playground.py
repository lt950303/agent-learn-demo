"""Optional hosting for the React playground."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles


async def build_instructions() -> PlainTextResponse:
    return PlainTextResponse(
        "请用 npm --prefix apps/web run dev 启动前端，或执行 "
        "npm --prefix apps/web run build 后重启此服务。",
        status_code=503,
    )


def mount_playground(app: FastAPI, web_dist: Path) -> None:
    if (web_dist / "index.html").is_file():
        app.mount("/", StaticFiles(directory=web_dist, html=True), name="web")
    else:
        app.add_api_route("/", build_instructions, methods=["GET"], include_in_schema=False)
