"""FastAPI application entry point."""

from pathlib import Path

from fastapi import FastAPI

from .api.router import api_router
from .core.config import API_PREFIX, APP_TITLE, WEB_DIST
from .playground import mount_playground


def create_app(*, web_dist: Path = WEB_DIST) -> FastAPI:
    app = FastAPI(title=APP_TITLE)
    app.include_router(api_router, prefix=API_PREFIX)
    # The playground mounts at / and must come after all API routes.
    mount_playground(app, web_dist)
    return app


app = create_app()
