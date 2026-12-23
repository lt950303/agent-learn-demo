import os
from pathlib import Path

from dotenv import load_dotenv

APP_TITLE = "Agent Lab"
API_PREFIX = "/api"

API_DIR = Path(__file__).resolve().parents[2]
WEB_DIST = API_DIR.parent / "web" / "dist"

load_dotenv(API_DIR / ".env")


class DeepSeekSettings:
    def __init__(self) -> None:
        self.api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        self.base_url = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip()
        self.model = os.getenv("DEEPSEEK_MODEL", "deepseek-flash").strip()
