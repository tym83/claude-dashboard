"""Open aeman tasks of one person.

aeman keeps its board in a git repository (aenix-org/aeman-db): one Markdown
file per card with YAML front matter. The dashboard keeps a shallow clone,
pulls it every few minutes through the `gh` credentials and lists the tasks
assigned to the user that are in work and not finished.
"""
import os
import re
import subprocess
import threading
import time
from datetime import date
from pathlib import Path

REPO = os.environ.get("CLAUDE_DASH_AEMAN_REPO", "aenix-org/aeman-db")
PULL_INTERVAL = 300
GIT_AUTH = ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]
# aeman's colour zones, in the order they need attention.
ZONES = {
    "red": "До конца дня",
    "yellow": "Внеплановое",
    "gray": "По плану",
    "green": "Когда остальное закрыто",
    "": "Без зоны",
}


def front_matter(text: str):
    m = re.match(r"---\n(.*?)\n---\n?(.*)", text, re.S)
    if not m:
        return None, ""
    meta = {}
    for line in m.group(1).splitlines():
        if line[:1] in (" ", "\t", "-") or ":" not in line:
            continue
        key, value = line.split(":", 1)
        value = value.strip()
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1].replace('\\"', '"')
        meta[key.strip()] = value
    return meta, m.group(2).strip()


def names(value: str):
    return [n.strip().strip("\"'") for n in value.strip("[]").split(",") if n.strip()]


class Aeman:
    def __init__(self, data_dir: Path, user: str):
        self.dir = data_dir / "aeman-db"
        self.user = user
        self.tasks = []
        self.synced_at = 0
        self.error = None
        self.lock = threading.Lock()

    def git(self, *args, timeout=120):
        return subprocess.run(["git", *GIT_AUTH, *args], capture_output=True, text=True, timeout=timeout)

    def pull(self):
        if not (self.dir / ".git").exists():
            self.dir.parent.mkdir(parents=True, exist_ok=True)
            out = self.git("clone", "-q", "--depth", "1", f"https://github.com/{REPO}.git", str(self.dir), timeout=300)
        else:
            out = self.git("-C", str(self.dir), "pull", "-q", "--ff-only", "--depth", "1")
            if out.returncode != 0:  # history rewritten or shallow merge refused: take the remote state as is
                self.git("-C", str(self.dir), "fetch", "-q", "--depth", "1", "origin")
                out = self.git("-C", str(self.dir), "reset", "-q", "--hard", "origin/HEAD")
        return out.returncode == 0, (out.stderr or "").strip()[-300:]

    def parse(self):
        cards = {}
        for root, _, files in os.walk(self.dir / "cards"):
            for f in files:
                if not f.endswith(".md"):
                    continue
                meta, body = front_matter(Path(root, f).read_text(errors="replace"))
                if meta:
                    meta["_body"] = body
                    cards[f[:-3]] = meta
        today = date.today().isoformat()
        tasks = []
        for cid, c in cards.items():
            if c.get("type") or self.user not in names(c.get("assignees", "")):
                continue
            if c.get("doneAt") or c.get("progress") == "100" or c.get("parked") == "true":
                continue
            parent = cards.get(c.get("parent", ""), {})
            day = c.get("day") or c.get("start") or ""
            zone = c.get("zone", "") if c.get("zone", "") in ZONES else ""
            tasks.append({
                "id": cid,
                "title": c.get("title", "без названия"),
                "zone": zone,
                "zone_label": ZONES[zone],
                "team": c.get("team", ""),
                "progress": int(c["progress"]) if c.get("progress", "").isdigit() else 0,
                "day": day,
                "sprint": c.get("sprint", ""),
                "late": bool(zone == "red" and day and day < today),
                "epic": parent.get("title", ""),
                "body": c["_body"][:1500],
                "rank": c.get("rank", ""),
            })
        order = list(ZONES)
        tasks.sort(key=lambda t: (order.index(t["zone"]), t["day"] or "9999", t["rank"]))
        return tasks

    def refresh(self):
        ok, err = self.pull()
        tasks = self.parse() if (self.dir / "cards").exists() else []
        with self.lock:
            self.tasks, self.synced_at = tasks, time.time()
            self.error = None if ok else (err or "не удалось обновить доску aeman")

    def snapshot(self):
        with self.lock:
            return {"tasks": self.tasks, "synced_at": self.synced_at, "error": self.error,
                    "zones": [{"id": z, "label": l} for z, l in ZONES.items()]}

    def loop(self):
        while True:
            try:
                self.refresh()
            except Exception as exc:  # keep the loop alive; next tick retries
                with self.lock:
                    self.error = str(exc)[:300]
            time.sleep(PULL_INTERVAL)
