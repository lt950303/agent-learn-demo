import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from agent_tools import read_example
from src.main import app, create_app


class WebTests(TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def stream_chat(self, prompt):
        with self.client.stream("POST", "/api/chat", json={"prompt": prompt}) as response:
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(response.headers["x-accel-buffering"], "no")
            events = []
            lines = response.iter_lines()
            for line in lines:
                self.assertTrue(line.startswith("data: "))
                events.append(json.loads(line.removeprefix("data: ")))
                self.assertEqual(next(lines, None), "")
            return events

    def test_health(self):
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok", "model": "demo"})

    def test_chat_response_formats_in_openapi(self):
        paths = self.client.get("/openapi.json").json()["paths"]
        content = paths["/api/chat"]["post"]["responses"]["200"]["content"]
        self.assertIn("text/event-stream", content)
        self.assertEqual(
            content["application/json"]["schema"]["$ref"], "#/components/schemas/ChatResponse"
        )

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

    def test_stream_reads_example_once(self):
        with patch("src.services.chat.read_example", wraps=read_example) as read:
            events = self.stream_chat("解释一下 hello.py")
        read.assert_called_once_with()
        self.assertEqual(events[0], {"type": "tool", "text": "hello.py"})
        self.assertEqual(events[1]["type"], "result")
        self.assertIn('print("Hello, Python!")', events[1]["text"])
        self.assertEqual({e["type"] for e in events[2:-1]}, {"delta"})
        self.assertEqual(events[-1], {"type": "done", "text": ""})

    def test_complete_reply(self):
        prompt = "回复已退款"
        response = self.client.post("/api/chat", json={"prompt": prompt, "stream": False})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["reply"], "已退款")
        self.assertEqual([e["type"] for e in body["events"]], ["delta", "delta", "done"])
        self.assertEqual(body["events"], self.stream_chat(prompt))

    def test_invalid_chat_requests(self):
        for payload in (
            {"prompt": "  \n\t"},
            {"prompt": "问" * 2001},
            {"prompt": "你好", "unknown": True},
        ):
            with self.subTest(fields=list(payload), length=len(payload["prompt"])):
                response = self.client.post("/api/chat", json=payload)
                self.assertEqual(response.status_code, 422)

    def test_read_error_ends_stream_without_disclosing_details(self):
        with patch(
            "src.services.chat.read_example", side_effect=OSError("/private/example")
        ):
            events = self.stream_chat("读取 hello.py")
        self.assertEqual([e["type"] for e in events], ["tool", "error"])
        self.assertNotIn("/private/example", events[-1]["text"])
