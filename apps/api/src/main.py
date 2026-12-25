"""FastAPI application entry point."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError

from .api.chat import validation_error
from .api.router import api_router
from .core.config import APP_TITLE, WEB_DIST
from .playground import mount_playground


def create_app(*, web_dist: Path = WEB_DIST) -> FastAPI:
    app = FastAPI(title=APP_TITLE)
    app.add_exception_handler(RequestValidationError, validation_error)
    app.include_router(api_router)
    # The playground mounts at / and must come after all API routes.
    mount_playground(app, web_dist)
    return app


app = create_app()
