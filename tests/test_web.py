import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.main import app, create_app


class WebTests(TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_health(self):
        with patch.dict(os.environ, DEEPSEEK_MODEL="test-model"):
            response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok", "model": "test-model"})

    def test_chat_response_formats_in_openapi(self):
        paths = self.client.get("/openapi.json").json()["paths"]
        self.assertNotIn("/api/chat", paths)
        content = paths["/chat"]["post"]["responses"]["200"]["content"]
        self.assertIn("text/event-stream", content)
        self.assertEqual(
            content["application/json"]["schema"]["$ref"], "#/components/schemas/ChatResponse"
        )
        for status in ("422", "429", "502", "504"):
            error = paths["/chat"]["post"]["responses"][status]["content"]["application/json"]
            self.assertEqual(error["schema"]["$ref"], "#/components/schemas/ChatFailure")

    def test_playground_assets(self):
        page = self.client.get("/")
        if not (Path(__file__).resolve().parents[1] / "apps/web/dist/index.html").is_file():
            self.assertEqual(page.status_code, 503)
            self.assertIn("npm --prefix apps/web run build", page.text)
            return

        self.assertEqual(page.status_code, 200)
        self.assertIn('<div id="root"></div>', page.text)
        assets = re.findall(r'(?:href|src)="(/assets/[^"]+)"', page.text)
        self.assertTrue(any(url.endswith(".js") for url in assets))
        self.assertTrue(any(url.endswith(".css") for url in assets))
        for url in assets:
            self.assertEqual(self.client.get(url).status_code, 200)

    def test_api_routes_with_and_without_frontend_build(self):
        with TemporaryDirectory() as directory:
            dist = Path(directory) / "dist"
            with TestClient(create_app(web_dist=dist)) as client:
                self.assertEqual(client.get("/").status_code, 503)
                self.assertEqual(client.get("/api/health").status_code, 200)

            dist.mkdir()
            (dist / "index.html").write_text("Agent Lab", encoding="utf-8")
            with TestClient(create_app(web_dist=dist)) as client:
                self.assertEqual(client.get("/").text, "Agent Lab")
                self.assertEqual(client.get("/api/health").status_code, 200)
