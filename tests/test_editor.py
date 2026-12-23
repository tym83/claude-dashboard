"""The editor tab address in GET /api/projects."""
import json
import os
import sys
import tempfile
import threading
import types
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
TMP = tempfile.TemporaryDirectory()
# server.py opens its state on import: keep it away from the real data.
with mock.patch.dict(os.environ, {"CLAUDE_DASH_DATA": TMP.name, "CLAUDE_DASH_MEMORY": TMP.name,
                                  "CLAUDE_DASH_FINANCE_DB": str(Path(TMP.name) / "finance.db")}):
    import server  # noqa: E402


class EditorUrl(unittest.TestCase):
    def projects(self, url, remote=False):
        """GET /api/projects from a real server started with this CLAUDE_DASH_EDITOR_URL."""
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        httpd.remote = remote
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        env = {} if url is None else {"CLAUDE_DASH_EDITOR_URL": url}
        try:
            with mock.patch.dict(os.environ, env), \
                    mock.patch.object(server.DASH, "listener", types.SimpleNamespace(ip="127.0.0.1")), \
                    mock.patch.object(server.DASH.devices, "check", lambda token: "phone"):
                if url is None:
                    os.environ.pop("CLAUDE_DASH_EDITOR_URL", None)
                with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_port}/api/projects", timeout=10) as r:
                    return json.load(r)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_valid_url_is_exposed(self):
        for url in ("https://editor.example.com/?arg=1", "http://127.0.0.1:3000/"):
            self.assertEqual(self.projects(url)["editor_url"], url)

    def test_other_values_are_empty(self):
        for url in (None, "", "javascript:alert(1)", "file:///etc/passwd", "editor.example.com", "https://", "http://[bad"):
            with self.subTest(url=url):
                self.assertEqual(self.projects(url)["editor_url"], "")

    def test_hidden_for_remote(self):
        data = self.projects("https://editor.example.com/", remote=True)
        self.assertTrue(data["remote"])
        self.assertEqual(data["editor_url"], "")


if __name__ == "__main__":
    unittest.main()
