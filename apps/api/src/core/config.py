from pathlib import Path

APP_TITLE = "Agent Lab"
API_PREFIX = "/api"

API_DIR = Path(__file__).resolve().parents[2]
WEB_DIST = API_DIR.parent / "web" / "dist"
