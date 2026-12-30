"""Saving from the editor merges with changes a session made on disk meanwhile."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import docs  # noqa: E402

BASE = "Title\n\nFirst paragraph.\n\nSecond paragraph.\n\nThird paragraph.\n"


class Merge(unittest.TestCase):
    def test_both_sides_kept(self):
        mine = BASE.replace("First paragraph.", "First paragraph, edited by the owner.")
        theirs = BASE.replace("Third paragraph.", "Third paragraph, edited by a session.")
        out = docs.Docs.merge3(mine, BASE, theirs)
        self.assertIn("edited by the owner", out)
        self.assertIn("edited by a session", out)

    def test_same_lines_editor_wins(self):
        mine = BASE.replace("Second paragraph.", "Second, the owner's way.")
        theirs = BASE.replace("Second paragraph.", "Second, the session's way.")
        out = docs.Docs.merge3(mine, BASE, theirs)
        self.assertIn("the owner's way", out)
        self.assertNotIn("the session's way", out)
        self.assertNotIn("<<<<<<<", out)

    def test_write_merges_against_remembered_base(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = docs.Docs.__new__(docs.Docs)
            d.versions_dir = Path(tmp) / "versions"
            d.remember("x", "ru", BASE)
            self.assertEqual(d.version("x", "ru", docs.digest(BASE)), BASE)
            self.assertIsNone(d.version("x", "ru", "0" * 16))


if __name__ == "__main__":
    unittest.main()
