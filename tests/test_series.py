"""A series.json turns several articles into one card; each article stays an ordinary one."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import backlog  # noqa: E402
import docs  # noqa: E402
import series  # noqa: E402


class Series(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "projects" / "demo"
        self.folder = self.home / "netes"
        self.folder.mkdir(parents=True)
        (self.root / "data").mkdir()
        self.lines = []
        self.dash = SimpleNamespace(
            projects={"demo": {"id": "demo", "title": "Demo", "home": str(self.home), "closed": False,
                               "backlog": self.home / "BACKLOG.md"}},
            runner=SimpleNamespace(busy=lambda sid: False), terminal="tmux", sent=[],
            articles=lambda: [{"project": "demo", "item": backlog.item_id(t), "text": t, "status": "planned"}
                              for t in self.lines])
        self.dash.chat_send = lambda pid, sid, msg: self.dash.sent.append(msg) or {"ok": True, "session": "s"}
        self.docs = docs.Docs(self.root / "data")

    def describe(self, *articles, **extra):
        data = {"title": "The netes series", "lang": "en", "sites": ["linkedin", "medium"],
                "articles": [{"tab": t, "path": p} for t, p in articles], **extra}
        (self.folder / "series.json").write_text(json.dumps(data))

    def write(self, rel, text="# Hello\n\nText.\n"):
        f = self.folder / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        return f

    def listing(self):
        self.docs._walk_at = 0
        return self.docs.listing(self.dash)

    def two(self):
        self.describe(("One", "one/article.md"), ("Two", "two/article.md"))
        self.write("one/article.md")
        out = self.listing()
        self.assertEqual(len(out["series"]), 1)
        return out, [a["id"] for a in out["series"][0]["articles"]]

    def test_one_card_with_all_articles(self):
        out, ids = self.two()
        s = out["series"][0]
        self.assertEqual((s["title"], s["sites"], s["errors"]), ("The netes series", ["linkedin", "medium"], []))
        self.assertEqual([(a["tab"], a["exists"], a["stage"]) for a in s["articles"]],
                         [("One", True, "draft"), ("Two", False, "idea")])
        self.assertEqual({d["id"]: (d["title"], d["series"]) for d in out["docs"]},
                         {ids[0]: ("Hello", s["id"]), ids[1]: ("Two", s["id"])})

    def test_roadmap_lines_make_no_cards(self):
        self.lines = ["«The netes series» — запланирована — netes/", "«Two» — черновика нет — netes/two/",
                      "«One» — netes/one/article.md", "«Alone» — идея"]
        out, ids = self.two()
        self.assertEqual(sorted(d["title"] for d in out["docs"]), ["Alone", "Hello", "Two"])
        self.assertEqual(out["series"][0]["note"], self.lines[0])
        left = self.docs.without_tabs(self.dash, self.dash.articles())
        self.assertEqual([a["text"] for a in left], [self.lines[0], self.lines[3]])

    def test_card_opened_before_the_series_existed(self):
        self.lines = ["«The netes series» — запланирована — netes/"]
        old = self.listing()["docs"][0]["id"]
        self.docs.update(self.dash, old, lambda d: d.__setitem__("stage", "idea"))
        out, ids = self.two()
        self.assertEqual({d["id"] for d in out["docs"]}, set(ids))

    def test_article_keeps_its_state_when_it_joins_a_series(self):
        f = self.write("one/article.md")
        did = self.docs.add(self.dash, "demo", str(f))["id"]
        self.docs.comment(self.dash, did, "en", "Text", "", "Better")
        _, ids = self.two()
        self.assertEqual(ids[0], did)
        self.assertEqual(self.docs.add(self.dash, "demo", str(f))["id"], did)

    def test_missing_article_is_written_to_its_own_file(self):
        _, ids = self.two()
        target = self.folder / "two/article.md"
        self.assertTrue(self.docs.send_draft(self.dash, ids[1], "Two", "")["ok"])
        task = next((self.root / "data/docs/tasks").glob("*-draft-*")).read_text()
        self.assertIn(f"на английском и сохрани его в {target}", task)
        self.assertTrue(self.docs.write(self.dash, ids[1], "en", "# Новый\n\nПо-русски.\n", None)["ok"])
        self.assertTrue(target.is_file())
        s = self.listing()["series"][0]
        self.assertEqual([a["id"] for a in s["articles"]], ids)  # the same card after the text appeared

    def test_published_separately(self):
        _, ids = self.two()
        self.docs.update(self.dash, ids[0], lambda d: d["published"].__setitem__("medium", "https://m/1"))
        self.assertEqual([a["stage"] for a in self.listing()["series"][0]["articles"]], ["published", "idea"])
        self.assertTrue(self.docs.send_publish(self.dash, ids[0], "Hello", ["linkedin"], None, "")["ok"])
        task = next((self.root / "data/docs/tasks").glob("*-publish-*")).read_text()
        self.assertIn("только когда опубликованы все её статьи", task)
        self.assertNotIn("two/article.md", task)

    def test_hide_and_return(self):
        out, ids = self.two()
        s = self.docs.find_series(self.dash, out["series"][0]["id"])
        self.docs.hide_series(self.dash, s, True)
        out = self.listing()
        self.assertEqual((out["docs"], out["series"], [h["title"] for h in out["hidden"]]), ([], [], ["The netes series"]))
        self.docs.hide_series(self.dash, s, False)
        out = self.listing()
        self.assertEqual((len(out["docs"]), len(out["series"]), out["hidden"]), (2, 1, []))

    def test_paths_stay_in_the_project(self):
        secret = self.root / "secret.md"
        secret.write_text("# Secret")
        (self.folder / "link.md").symlink_to(secret)
        (self.folder / "out").symlink_to(self.root)
        self.describe(("Up", "../../../secret.md"), ("Abs", str(secret)), ("Link", "link.md"), ("Dir", "out/secret.md"),
                      ("Null", "a\0.md"), ("Long", "a" * 5000 + ".md"), ("Text", "notes.txt"), ("Good", "good/article.md"))
        s = self.listing()["series"][0]
        self.assertEqual([a["tab"] for a in s["articles"]], ["Good"])
        self.assertEqual(len(s["errors"]), 7, s["errors"])
        self.assertEqual(sum("за пределы папки проекта" in e for e in s["errors"]), 4)
        self.assertNotIn("Secret", json.dumps(self.listing()))

    def test_broken_description_is_an_error_on_the_card(self):
        self.write("one/article.md")
        self.lines = ["«The netes series» — netes/"]
        for text, error in (("{\n  \"title\": \"x\",\n", "строке"), ("[]", "объект"), ("{}", "articles"), ("", "строке"),
                            ('{"title": "x", "articles": [1, {"tab": "a"}]}', "статьи 1"),
                            ('{"title": "x", "sites": ["vk", []], "articles": []}', "vk"), ("[" * 200000, "не читается")):
            with self.subTest(text=text[:40]):
                (self.folder / "series.json").write_text(text)
                out = self.listing()
                self.assertIn(error, " ".join(out["series"][0]["errors"]))
                self.assertEqual([d["title"] for d in out["docs"]], ["Hello"])  # the text stays within reach

    def test_same_article_twice(self):
        self.docs.add(self.dash, "demo", str(self.write("one/article.md")))  # one card for both languages
        self.describe(("One", "one/article.md"), ("Again", "x/../one/article.md"), ("Pair", "one/article.ru.md"))
        s = self.listing()["series"][0]
        self.assertEqual([a["tab"] for a in s["articles"]], ["One"])
        self.assertEqual(len(s["errors"]), 2)

    def test_foreign_series_json_is_ignored(self):
        (self.folder / "series.json").write_text('{"points": [1, 2]}')
        self.assertEqual(self.listing()["series"], [])

    def test_add_a_series_by_its_folder(self):
        out, _ = self.two()
        self.assertEqual(self.docs.add(self.dash, "demo", str(self.folder)), {"ok": True, "id": out["series"][0]["id"]})
        stray = self.root / "stray"
        stray.mkdir()
        (stray / series.FILE).write_text('{"title": "x", "articles": []}')
        self.assertFalse(self.docs.add(self.dash, "demo", str(stray))["ok"])

    def test_scan_still_finds_single_articles(self):
        self.two()
        alone = self.home / "alone" / "article.md"
        alone.parent.mkdir()
        alone.write_text("# Alone\n")
        old = self.home / "old" / "article.md"
        old.parent.mkdir()
        old.write_text("# Old\n")
        os.utime(old, (time.time() - 30 * 86400,) * 2)
        self.assertEqual(sorted(d["title"] for d in self.listing()["docs"]), ["Alone", "Hello", "Two"])


if __name__ == "__main__":
    unittest.main()
