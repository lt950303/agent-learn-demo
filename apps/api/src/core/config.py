import os
from pathlib import Path

from dotenv import load_dotenv
from llm_gateway import Provider, create_provider

APP_TITLE = "Agent Lab"
API_PREFIX = "/api"
DEFAULT_PROVIDER = "deepseek"

API_DIR = Path(__file__).resolve().parents[2]
WEB_DIST = API_DIR.parent / "web" / "dist"

load_dotenv(API_DIR / ".env")


def get_provider(provider_id: str = DEFAULT_PROVIDER) -> Provider:
    return create_provider(provider_id, os.environ)
