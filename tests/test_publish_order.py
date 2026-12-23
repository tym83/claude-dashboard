"""The publish task puts the OpenNet news before Habr."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import docs  # noqa: E402


class PublishOrder(unittest.TestCase):
    def task(self, sites, canonical=None):
        with tempfile.TemporaryDirectory() as tmp:
            d = docs.Docs(Path(tmp))
            card = {"id": "a", "project": "p", "ru": tmp + "/article.ru.md", "en": tmp + "/article.md", "published": {}}
            sent = []
            d.get = lambda *a, **k: card
            d.update = lambda *a, **k: None
            d.send_task = lambda dash, did, kind, lines, ids=(): sent.append("\n".join(lines)) or {"ok": True}
            self.assertTrue(d.send_publish(None, "a", "T", sites, canonical, "")["ok"])
            return sent[0]

    def test_opennet_comes_before_habr(self):
        text = self.task(["habr", "opennet", "medium"])
        self.assertLess(text.index("OpenNet — русская новость"), text.index("Хабр — русская версия"))

    def test_canonical_stays_first(self):
        text = self.task(["habr", "devto", "opennet"], "devto")
        self.assertIn("1. dev.to", text)
        self.assertLess(text.index("2. OpenNet"), text.index("3. Хабр"))


if __name__ == "__main__":
    unittest.main()
