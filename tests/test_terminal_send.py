"""Messages and article tasks go to the project's tmux session, never to a hidden background run."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

_TMP = tempfile.mkdtemp()
os.environ["HOME"] = _TMP  # the module builds its dashboard on import: keep it away from real state
os.environ["CLAUDE_DASH_DATA"] = _TMP + "/data"
os.environ["CLAUDE_DASH_TERMINAL"] = "tmux"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server  # noqa: E402


class FakeState:
    def __init__(self):
        self.data = {"launched": {}}

    def get(self, key, pid, default):
        return self.data.get(key, {}).get(pid, default)

    def update(self, fn):
        fn(self.data)


class TerminalSend(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.typed = []
        card = {"id": "p", "title": "Demo", "home": "/x/projects/demo", "file": "m.md", "chat_session": None,
                "session_list": [{"id": "old", "mtime": 1, "primary": True}], "live_sessions": []}
        self.fake = SimpleNamespace(build=lambda pid, full=False: card, state=FakeState(),
                                    runner=SimpleNamespace(owns=lambda s: False, stop=lambda s: True))
        self.running = {}
        self.panes = {}
        self.sessions = []
        patches = {
            "Sessions": SimpleNamespace(running=lambda: self.running),
            "tmux_panes": lambda: self.panes,
            "claude_in_front": lambda tty: True,
            "type_into_tty": lambda tty, text: self.typed.append((tty, text)) or True,
            "tmux": lambda *a: "\n".join(self.sessions),
            "run": lambda cmd, **k: self.calls.append(cmd) or "",
            "launch_session": lambda cmd, name: self.calls.append(["launch", name, cmd]) or "tmux:" + name,
            "headless_sessions": lambda: {},
        }
        self.saved = {k: getattr(server, k) for k in patches}
        for k, v in patches.items():
            setattr(server, k, v)
        self.saved_find = server.chat.find_transcript
        server.chat.find_transcript = lambda d, sid: Path("/t") if sid in ("old", "author") else None

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(server, k, v)
        server.chat.find_transcript = self.saved_find

    def send(self, prefer=None):
        return server.Dashboard.terminal_send(self.fake, "p", "do it", prefer)

    def test_types_into_claude_in_project_session(self):
        self.running = {"s1": {"tty": "/dev/pts/1"}}
        self.panes = {"/dev/pts/1": ("%1", "demo")}
        res = self.send("author")
        self.assertEqual(self.typed, [("/dev/pts/1", "do it")])
        self.assertEqual((res["session"], res["tmux"]), ("s1", "demo"))
        self.assertTrue(res["url"] is not None)

    def test_starts_claude_in_project_session_instead_of_background(self):
        res = self.send("author")
        self.assertEqual(self.typed, [])
        launch = self.calls[-1]
        self.assertEqual(launch[:2], ["launch", "demo"])
        self.assertIn("claude --chrome --resume author", launch[2])
        self.assertEqual((res["session"], res["tmux"], res["via"]), ("author", "demo", "terminal"))

    def test_new_window_when_project_session_has_no_claude(self):
        self.sessions = ["demo"]
        res = self.send()
        self.assertEqual(self.calls[-1][:4], ["tmux", "new-window", "-t", "demo:"])
        self.assertIn("claude --chrome --resume old", self.calls[-1][-1])
        self.assertEqual(res["tmux"], "demo")


if __name__ == "__main__":
    unittest.main()
