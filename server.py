#!/usr/bin/env python3
"""Local web dashboard for Claude Code projects.

Projects are discovered from the Claude Code memory directory (project_*.md),
enriched with local git repositories, GitHub issues, Claude session transcripts
and live Terminal.app sessions. User state (checked items, snoozes, manual
tasks and links) lives in a separate JSON file and never touches the sources.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import backlog
import aeman
import limits
import mimetypes
import urllib.parse

import docs
import finance
import chat
import remote
from summaries import Summarizer

HOME = Path.home()
CLAUDE_DIR = HOME / ".claude"
PROJECT_KEY = str(HOME).replace("/", "-")
MEMORY_DIR = Path(os.environ.get("CLAUDE_DASH_MEMORY", CLAUDE_DIR / "projects" / PROJECT_KEY / "memory"))
SESSIONS_DIR = CLAUDE_DIR / "sessions"
DATA_DIR = Path(os.environ.get("CLAUDE_DASH_DATA", HOME / ".claude-dashboard"))
STATE_FILE = DATA_DIR / "state.json"
GH_CACHE_FILE = DATA_DIR / "github-cache.json"
STATIC_DIR = Path(__file__).resolve().parent / "static"
HOST = os.environ.get("CLAUDE_DASH_HOST", "127.0.0.1")
PORT = int(os.environ.get("CLAUDE_DASH_PORT", "7733"))
STALE_SECONDS = 14 * 24 * 3600
LOCAL_SCAN_INTERVAL = 90
GH_REFRESH_INTERVAL = 30 * 60
# Where Claude sessions run: Terminal.app tabs on macOS, tmux sessions elsewhere.
TERMINAL = os.environ.get("CLAUDE_DASH_TERMINAL") or ("terminal-app" if sys.platform == "darwin" else "tmux")
# Web terminal that attaches to a tmux session; the session name is appended to this URL.
# Host names a reverse proxy serves the panel under (comma-separated); the proxy does the sign-in.
PUBLIC_HOSTS = {h.strip() for h in os.environ.get("CLAUDE_DASH_PUBLIC_HOSTS", "").split(",") if h.strip()}
WEB_TERMINAL_URL = os.environ.get("CLAUDE_DASH_TERMINAL_URL", "")
NO_TTY = ("??", "?", "")
APK_URL = "https://github.com/tym83/claude-dashboard-android/releases/latest/download/claude-dashboard.apk"

def env_list(name, default):
    value = os.environ.get(name)
    return tuple(x.strip() for x in value.split(",") if x.strip()) if value is not None else default


def editor_url():
    """Address of the web text editor for the editor tab; anything but an http(s) URL turns the tab off."""
    url = os.environ.get("CLAUDE_DASH_EDITOR_URL", "").strip()
    try:
        parts = urllib.parse.urlsplit(url)
        return url if parts.scheme in ("http", "https") and parts.hostname else ""
    except ValueError:
        return ""


# GitHub users and orgs whose "owner/repo" mentions in memory count as repositories.
GITHUB_OWNERS = env_list("CLAUDE_DASH_GITHUB_OWNERS", (
    "tym83", "aenix-org", "aenix-io", "cozystack", "sankofa-media", "kuberoot-dev",
    "kvaps-lab", "tatar-ncf", "kubercom", "sncfoundation", "cncf",
))
# Owners where every issue and push belongs to the user's own work; elsewhere only issues involving the user count.
PERSONAL_OWNERS = {o.lower() for o in env_list("CLAUDE_DASH_PERSONAL_OWNERS", (
    "tym83", "tatar-ncf", "kuberoot-dev", "sankofa-media", "kvaps-lab", "sncfoundation", "kubercom"))}
TLDS = "io|ru|black|com|org|net|eu|dev|academy|ai|kz|uz|cz|ch|app|me|site|cloud"
ROADMAP_FILES = ("BACKLOG.md", "ROADMAP.md", "TODO.md", "PLAN.md", "HANDOFF.md", "SESSION_LOG.md")
OPEN_HEADINGS = re.compile(r"(осталось|бэклог|backlog|todo|план|открыт|следующ|в работе|ждёт|ждет|впереди|хвост)", re.I)
DONE_HEADINGS = re.compile(r"(сделан|готово|done|влит|реализован|итоги|добивка|релиз|выпущен|опубликован)", re.I)
DATE_RE = re.compile(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?")


def now() -> float:
    return time.time()


def short_id(*parts: str) -> str:
    return hashlib.sha1("\x1f".join(parts).encode()).hexdigest()[:12]


def run(cmd, cwd=None, timeout=20) -> str:
    try:
        out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return out.stdout if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def load_session_file(path: Path) -> dict:
    """~/.claude/sessions/<pid>.json. Claude Code sometimes leaves stray bytes after the object
    (a shorter rewrite over a longer file), so only the first JSON value is read."""
    try:
        return json.JSONDecoder().raw_decode(path.read_text())[0]
    except (OSError, ValueError):
        return {}


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    tmp.replace(path)


def strip_md(text: str) -> str:
    text = re.sub(r"\[\[([^\]]+)\]\]", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    return re.sub(r"[*`]", "", text).strip()


def parse_date(text: str, fallback_year: int):
    m = DATE_RE.search(text)
    if not m:
        return None
    day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3) or fallback_year)
    try:
        return datetime(year, month, day, 12).timestamp()
    except ValueError:
        return None


# ---------------------------------------------------------------- state

class State:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.data = load_json(path, {})
        self.data.setdefault("focus", [])
        for key in ("checked", "snoozed", "manual", "links", "launched", "hidden", "chat", "session_project", "chat_read", "area", "article_status", "hidden_tasks", "hidden_articles", "aeman_done"):
            self.data.setdefault(key, {})

    def update(self, fn):
        with self.lock:
            result = fn(self.data)
            save_json(self.path, self.data)
            return result

    def get(self, key, pid, default):
        with self.lock:
            return json.loads(json.dumps(self.data[key].get(pid, default)))


# ---------------------------------------------------------------- memory

def parse_frontmatter(text: str):
    meta, body = {}, text
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            for line in text[3:end].splitlines():
                m = re.match(r"\s*([A-Za-z_]+):\s*(.*)", line)
                if m and m.group(2):
                    meta[m.group(1)] = m.group(2).strip().strip('"')
            body = text[end + 4:].lstrip("\n")
    return meta, body


def parse_index():
    """Map memory file name -> (title, hook, section heading) from MEMORY.md."""
    index = {}
    text = (MEMORY_DIR / "MEMORY.md").read_text() if (MEMORY_DIR / "MEMORY.md").exists() else ""
    section = ""
    for line in text.splitlines():
        if line.startswith("#"):
            section = line.lstrip("#").strip()
            continue
        for m in re.finditer(r"\[([^\]]+)\]\(([^)]+\.md)\)[ \t]*—?[ \t]*([^·\n]*)", line):
            index[m.group(2)] = (m.group(1).strip(), m.group(3).strip(), section)
    return index


# MEMORY.md sections whose projects are code: distributions, products, engineering.
CODE_SECTIONS = ("Продукты и инженерия", "Исследовательские дистрибутивы и арт")
CODE_WORDS = re.compile(r"(?<!kuber)netes|kuberoot|kubepkg|дистрибутив|оператор|esolang|компилятор", re.I)
# Research projects filed under community sections that are code at heart.
CODE_IDS = {"project_infra_tomorrow_movement"}


ARTICLE_WORDS = re.compile(r"стать[яиюей]|лонгрид|анонс|\barticle", re.I)
READY_WORDS = re.compile(r"готов[аыо]?\b|ждёт публикации|ждет публикации|на вычитке|на ревью|вычитан|свёрстан|сверстан", re.I)
WORK_WORDS = re.compile(r"черновик(?!а нет)|пишется|в работе|написан|перевод|правк|дописать|доделать|часть \d", re.I)


def article_status(text: str, kind: str) -> str:
    """ready / work / planned, guessed from how the roadmap line describes the article."""
    if re.search(r"черновика нет|ни черновика|текста нет|не начат|пишется с нуля|\bидея\b|\bплан\b\s+—", text, re.I):
        return "planned"
    if READY_WORDS.search(text):
        return "ready"
    if WORK_WORDS.search(text) or kind == "next":
        return "work"
    return "planned"


def area_of(section: str, title: str, pid: str) -> str:
    if section in CODE_SECTIONS or pid in CODE_IDS:
        return "code"
    if section in ("Закрытые", "") and CODE_WORDS.search(title + " " + pid):
        return "code"
    return "biz"


def extract_dirs(body: str):
    dirs = []
    for m in re.finditer(r"~/((?:[A-Za-z0-9._-]+/?)+)", body):
        parts = [p for p in m.group(1).split("/") if p]
        if not parts or parts[0].startswith(".") or parts[0] in ("Downloads", "Загрузки", "Library"):
            continue
        if parts[0] == "projects" and len(parts) == 1:
            continue
        depth = 2 if parts[0] == "projects" else 1
        path = HOME.joinpath(*parts[:depth])
        nested = HOME.joinpath(*parts[:depth + 1])
        if len(parts) > depth and is_group_dir(path) and nested.is_dir():
            path = nested
        if path.is_dir() and path not in dirs:
            dirs.append(path)
    return dirs


def is_group_dir(path: Path) -> bool:
    """A merged project's folder: not a repository itself, holds CLAUDE.md and several sub-projects."""
    return path.is_dir() and not (path / ".git").exists() and (path / "CLAUDE.md").is_file()


def expand_dir(path: Path):
    if not is_group_dir(path):
        return [path]
    return [path] + sorted(p for p in path.iterdir() if p.is_dir() and not p.is_symlink() and (p / ".git").is_dir())


def extract_repos(body: str):
    repos = []
    for m in re.finditer(r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", body, re.A):
        repos.append(f"{m.group(1)}/{m.group(2)}")
    owners = "|".join(map(re.escape, GITHUB_OWNERS))
    for m in [] if not owners else re.finditer(rf"(?<![\w./-])({owners})/([A-Za-z0-9_.-]+)(?![A-Za-z0-9_.*<-])", body, re.A):
        repos.append(f"{m.group(1)}/{m.group(2)}")
    clean = []
    for repo in repos:
        repo = re.sub(r"(\.git|[.,;:)-]+)$", "", repo)
        owner, _, name = repo.partition("/")
        if name and not name.startswith(".") or name == ".github":
            if repo.lower() not in [r.lower() for r in clean]:
                clean.append(repo)
    return clean


def extract_links(body: str):
    links = []
    for m in re.finditer(r"https?://[^\s)\]>`\"'*,;]+", body):
        links.append(m.group(0).rstrip("."))
    for m in re.finditer(rf"(?<![\w@/.-])((?:[a-z0-9-]+\.)+(?:{TLDS}))(?![\w.-]*\.\w)(/[^\s)\]`'\"*,;]*)?", body):
        host = m.group(1)
        if host.count(".") == 0 or host.startswith("github.com"):
            continue
        url = "https://" + host + (m.group(2) or "").rstrip(".")
        if not any(link.startswith(url) for link in links):
            links.append(url)
    result, seen = [], set()
    for url in links:
        if "github.com" in url and re.search(r"github\.com/[^/]+/[^/]+", url):
            continue
        key = url.rstrip("/")
        if key not in seen:
            seen.add(key)
            result.append({"label": link_label(url), "url": url, "kind": link_kind(url)})
    return result


def link_kind(url: str) -> str:
    if "t.me/" in url or "telegram" in url:
        return "telegram"
    if "github.com" in url or "github.io" in url:
        return "github"
    if "habr.com" in url:
        return "habr"
    if "docs.google.com" in url or "drive.google" in url:
        return "google"
    if "slack.com" in url:
        return "slack"
    return "web"


def link_label(url: str) -> str:
    label = re.sub(r"^https?://(www\.)?", "", url).rstrip("/")
    return label if len(label) <= 48 else label[:45] + "…"


def roadmap_from_markdown(text: str, source: str, year: int, file_mtime: float):
    """Pull tasks, next steps and dated events out of free-form markdown."""
    items, nexts = [], []
    section = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            if section and section[1] == "para":
                section = None
            continue
        box = re.match(r"[-*]\s+\[( |x|X)\]\s+(.*)", line)
        if box:
            items.append(task(source, strip_md(box.group(2)), box.group(1).lower() == "x"))
            continue
        m = re.match(r"\*\*Следующ[^*]*\*\*\s*(.*)", line) or re.match(r"Следующ\w* шаг\w*:\s*(.+)", line)
        if m and m.group(1).strip():
            text_next = strip_md(m.group(1))
            nexts.append(text_next)
            items.append(task(source, text_next, False, kind="next"))
            continue
        heading = re.match(r"(#{1,4})\s+(.*)", line)
        bold_head = re.match(r"\*\*([^*]{2,80}?):?\*\*:?\s*(.*)$", line)
        if heading:
            title = heading.group(2)
            if re.match(r"Следующ", title, re.I):
                section = ("open", "next")
            elif classify(title):
                section = (classify(title), "list")
            elif re.match(r"\d{1,2}:\d{2}", title) and source.endswith("SESSION_LOG.md"):
                items.append(event(source, strip_md(re.sub(r"^\d{1,2}:\d{2}\s*[—-]?\s*", "", title)), file_mtime))
                section = None
            else:
                section = None
            continue
        if bold_head and DATE_RE.match(bold_head.group(1).strip("~ ")):
            when = parse_date(bold_head.group(1), year)
            rest = strip_md(bold_head.group(2)) or strip_md(bold_head.group(1))
            items.append(event(source, rest, when, label=strip_md(bold_head.group(1))))
            section = None
            continue
        if bold_head and not bold_head.group(2):
            kind = classify(bold_head.group(1))
            section = (kind, "list") if kind else None
            continue
        bullet = re.match(r"(?:[-*•]|\d+\.)\s+(.*)", line)
        if section and section[1] == "next":
            text_next = strip_md(bullet.group(1) if bullet else line)
            if text_next:
                nexts.append(text_next)
                items.append(task(source, text_next, False, kind="next"))
            section = ("open", "para")
            continue
        if section and bullet:
            items.append(task(source, strip_md(bullet.group(1)), section[0] == "done"))
    return items, nexts


def classify(title: str):
    """A heading introduces done work if it is dated or says so, open work if it says so."""
    if DONE_HEADINGS.search(title) or DATE_RE.search(title):
        return "done"
    if OPEN_HEADINGS.search(title):
        return "open"
    return None


def task(source, text, done, kind="task"):
    return {"id": short_id(source, text), "text": text[:400], "done": done, "kind": kind, "source": source}


def event(source, text, when, label=None):
    return {"id": short_id(source, "event", text), "text": text[:500], "done": True, "kind": "event",
            "source": source, "date": when, "label": label}


def last_dated_paragraph(body: str, year: int):
    best = None
    for para in re.split(r"\n\s*\n|\n(?=\*\*\d)", body):
        m = re.match(r"\s*\*\*([^*]*\d{1,2}\.\d{1,2}[^*]*)\*\*:?\s*(.*)", para, re.S)
        if m:
            when = parse_date(m.group(1), year)
            if when and (best is None or when >= best[0]):
                best = (when, strip_md(m.group(1)) + " " + strip_md(m.group(2))[:700])
    return best


def memory_timestamp(body: str, year: int, mtime: float) -> float:
    """When the project itself last changed, by the dates written in its memory, not the file's mtime:
    reorganising memory files must not make every project look freshly updated."""
    stamps = [datetime.strptime(d, "%Y-%m-%d").timestamp() + 43200
              for d in re.findall(r"Обновлено:\*{0,2}\s*(\d{4}-\d{2}-\d{2})", body)]
    note = last_dated_paragraph(body, year)
    if note:
        stamps.append(note[0])
    stamps = [s for s in stamps if s <= mtime + 86400]
    return max(stamps) if stamps else mtime


def about_text(body: str) -> str:
    for para in re.split(r"\n\s*\n", body):
        para = para.strip()
        if para and not para.startswith("#"):
            return strip_md(para)[:700]
    return ""


# ---------------------------------------------------------------- git

def git_info(path: Path):
    top = run(["git", "-C", str(path), "rev-parse", "--show-toplevel"]).strip()
    if not top:
        return None
    # Only the user's own commits: fetched upstream history must not make a project look fresh.
    me = run(["git", "-C", top, "config", "user.email"]).strip()
    mine = [f"--author={me}"] if me else []
    log = run(["git", "-C", top, "log", "--all", "-20", *mine, "--format=%ct%x09%h%x09%s"])
    commits = []
    for line in log.splitlines():
        ts, sha, subject = (line.split("\t", 2) + ["", ""])[:3]
        if ts.isdigit():
            commits.append({"ts": int(ts), "sha": sha, "subject": subject})
    remote = run(["git", "-C", top, "remote", "get-url", "origin"]).strip()
    m = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?$", remote)
    count = run(["git", "-C", top, "rev-list", "--all", "--count", "--since=30.days", *mine]).strip()
    common = run(["git", "-C", top, "rev-parse", "--path-format=absolute", "--git-common-dir"]).strip()
    return {
        "path": str(Path(common).parent) if common.endswith("/.git") else top,
        "repo": f"{m.group(1)}/{m.group(2)}" if m else None,
        "commits": commits,
        "commits30": int(count) if count.isdigit() else 0,
    }


# ---------------------------------------------------------------- github

def is_personal(repo: str) -> bool:
    return repo.split("/")[0].lower() in PERSONAL_OWNERS


class GitHub:
    def __init__(self):
        self.cache = load_json(GH_CACHE_FILE, {})
        self.lock = threading.Lock()
        self.wanted = set()

    def get(self, repo):
        with self.lock:
            return self.cache.get(repo)

    def fetch(self, repo):
        meta = run(["gh", "api", f"repos/{repo}", "--jq",
                    "{full_name,html_url,homepage,description,pushed_at,private,stargazers_count,open_issues_count}"])
        if not meta:
            entry = {"missing": True, "fetched": now()}
        else:
            entry = json.loads(meta)
            scope = [] if is_personal(repo) else ["--search", "involves:@me"]
            issues = run(["gh", "issue", "list", "-R", repo, "--state", "all", "--limit", "40", *scope,
                          "--json", "number,title,state,url,updatedAt,closedAt"])
            entry["issues"] = json.loads(issues) if issues else []
            head = run(["gh", "api", f"repos/{repo}/commits?per_page=1", "--jq",
                        ".[0] | {sha: .sha[0:7], message: (.commit.message | split(\"\\n\")[0])}"])
            entry["head"] = json.loads(head) if head else None
            entry["fetched"] = now()
        with self.lock:
            self.cache[repo] = entry
        return entry

    def refresh(self, force=False):
        todo = [r for r in sorted(self.wanted)
                if force or now() - (self.get(r) or {}).get("fetched", 0) > GH_REFRESH_INTERVAL]
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(self.fetch, todo))
        with self.lock:
            save_json(GH_CACHE_FILE, self.cache)


# ---------------------------------------------------------------- sessions

class Sessions:
    """Index Claude transcripts by the project memory files they touch."""

    PATTERN = re.compile(rb'memory/(project_[A-Za-z0-9_-]+)\.md|"(?:aiTitle|customTitle)":"([^"]{1,200})"')
    CACHE_FILE = DATA_DIR / "sessions-cache.json"

    def __init__(self):
        self.cache = load_json(self.CACHE_FILE, {})

    def scan(self):
        """Transcripts are append-only, so only the bytes added since the last scan are read."""
        index = {}
        for path in (CLAUDE_DIR / "projects").glob("*/*.jsonl"):
            try:
                st = path.stat()
            except OSError:
                continue
            key = str(path)
            entry = self.cache.get(key)
            if not entry or entry.get("offset", 0) > st.st_size:
                entry = {"id": path.stem, "offset": 0, "title": None, "mentions": {}}
            if entry["offset"] < st.st_size:
                mentions = Counter(entry["mentions"])
                with path.open("rb") as fh:
                    fh.seek(entry["offset"])
                    chunk = fh.read()
                cut = chunk.rfind(b"\n") + 1
                for m in self.PATTERN.finditer(chunk, 0, cut):
                    if m.group(1):
                        mentions[m.group(1).decode()] += 1
                    else:
                        entry["title"] = m.group(2).decode(errors="replace")
                entry.update(offset=entry["offset"] + cut, mentions=dict(mentions))
            entry.update(mtime=st.st_mtime, total=sum(entry["mentions"].values()))
            self.cache[key] = entry
            index[path.stem] = entry
        save_json(self.CACHE_FILE, self.cache)
        return index

    @staticmethod
    def running():
        live = {}
        for path in SESSIONS_DIR.glob("*.json"):
            info = load_session_file(path)
            pid, sid = info.get("pid"), info.get("sessionId")
            if not pid or not sid:
                continue
            try:
                os.kill(pid, 0)
            except OSError:
                continue
            tty = run(["ps", "-o", "tty=", "-p", str(pid)]).strip()
            if tty in NO_TTY:
                continue
            live[sid] = {"pid": pid, "tty": "/dev/" + tty, "status": info.get("status"),
                         "name": info.get("name"), "updated": (info.get("updatedAt") or 0) / 1000}
        return live


def headless_sessions():
    """Claude sessions running without a terminal (claude -p --resume/--session-id): session id -> pid."""
    found = {}
    for line in run(["ps", "-axo", "pid=,tty=,command="]).splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3 or parts[1] not in NO_TTY:
            continue
        if not re.match(r"(\S*/)?claude(\s|$)", parts[2]):
            continue
        m = re.search(r"--(?:resume|session-id)[ =]([0-9a-f-]{36})", parts[2])
        if m:
            found[m.group(1)] = int(parts[0])
    return found


# ---------------------------------------------------------------- terminal
#
# Two backends with one interface: Terminal.app through AppleScript on macOS and
# tmux on Linux, where the dashboard runs on a server and the browser reaches the
# sessions through a web terminal (CLAUDE_DASH_TERMINAL_URL).

def tmux(*args) -> str:
    return run(["tmux", *args], timeout=10)


def tmux_panes():
    """tty -> (pane id, session name) of every tmux pane."""
    panes = {}
    for line in tmux("list-panes", "-a", "-F", "#{pane_tty}\t#{pane_id}\t#{session_name}").splitlines():
        tty, pane, name = (line.split("\t") + ["", ""])[:3]
        if tty:
            panes[tty] = (pane, name)
    return panes


def tmux_name(text: str) -> str:
    """A tmux session name: ASCII letters, digits, "-" and "_", as the web terminal accepts them."""
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", text.lower()).strip("-")[:40]
    return name or "claude"


def session_name(proj) -> str:
    """The tmux session of a project is named after its folder: ~/projects/sankofa-media -> sankofa-media."""
    home = proj.get("home")
    return tmux_name(Path(home).name if home else proj["id"])


def terminal_url(session: str) -> str:
    return WEB_TERMINAL_URL + urllib.parse.quote(session) if WEB_TERMINAL_URL else ""


def applescript(script: str) -> str:
    return run(["osascript", "-e", script], timeout=15)


def as_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def terminal_tabs():
    if TERMINAL == "tmux":
        return {tty: name for tty, (_, name) in tmux_panes().items()}
    out = applescript('''tell application "Terminal"
set out to ""
repeat with w in windows
repeat with t in tabs of w
set out to out & (tty of t) & (character id 9) & (custom title of t) & linefeed
end repeat
end repeat
return out
end tell''')
    tabs = {}
    for line in out.splitlines():
        tty, _, title = line.partition("\t")
        if tty:
            tabs[tty] = title.lstrip("✳◐⠂⠐✻·* ").strip()
    return tabs


def focus_tty(tty: str):
    """Bring the session's terminal forward. With tmux there is no window to raise:
    the tmux session name is returned, and the browser opens it in the web terminal."""
    if TERMINAL == "tmux":
        pane = tmux_panes().get(tty)
        return pane[1] if pane else ""
    out = applescript(f'''tell application "Terminal"
repeat with w in windows
repeat with t in tabs of w
if tty of t is {as_string(tty)} then
set miniaturized of w to false
set selected tab of w to t
set index of w to 1
activate
return "ok"
end if
end repeat
end repeat
end tell
return "missing"''')
    return out.strip() == "ok"


def claude_in_front(tty: str) -> bool:
    """True when the foreground process of this terminal is Claude Code. Without the check a tab
    whose Claude has exited would take the text as a shell command."""
    out = run(["ps", "-t", tty.replace("/dev/", ""), "-o", "stat=,comm="])
    return any("+" in parts[0] and parts[-1].rsplit("/", 1)[-1] == "claude"
               for parts in (line.split() for line in out.splitlines()) if len(parts) >= 2)


def type_into_tty(tty: str, text: str) -> bool:
    """Type a line into the Terminal tab that owns this tty and submit it.

    `do script` writes the text and a carriage return in one burst; Claude Code's
    input box can take that burst for a paste and keep the return as part of the
    draft. A lone carriage return sent a moment later reads as a real Enter key.
    On an already submitted (empty) prompt it does nothing.
    """
    if not claude_in_front(tty):
        return False
    line = " ".join(text.split())
    if TERMINAL == "tmux":
        pane = tmux_panes().get(tty)
        if not pane:
            return False
        tmux("send-keys", "-t", pane[0], "-l", line)
        time.sleep(0.4)
        tmux("send-keys", "-t", pane[0], "Enter")
        return True
    out = applescript(f'''tell application "Terminal"
repeat with w in windows
repeat with t in tabs of w
if tty of t is {as_string(tty)} then
do script {as_string(line)} in t
delay 0.4
do script "" in t
return "ok"
end if
end repeat
end repeat
end tell
return "missing"''')
    return out.strip() == "ok"


def launch_session(command: str, name: str = "claude") -> str:
    """Run a command in a new Terminal tab; fall back to a new window, never to an existing tab.

    Terminal's AppleScript cannot create tabs, so a new tab means pressing ⌘T. If another
    app is frontmost at that moment the keystroke lands there, and typing into "the selected
    tab" would hit a tab that already runs Claude. So the new tab is accepted only when its
    tty did not exist before and nothing runs in it; otherwise the command gets a new window.
    With tmux the command starts in a new detached session; its name is returned as "tmux:<name>".
    """
    if TERMINAL == "tmux":
        existing = set(tmux("list-sessions", "-F", "#{session_name}").split())
        base, n = tmux_name(name), 2
        session = base
        while session in existing:
            session, n = f"{base}-{n}", n + 1
        run(["tmux", "new-session", "-d", "-s", session, "-c", str(HOME), "bash", "-lc", command + "; exec bash"])
        return "tmux:" + session if session in tmux("list-sessions", "-F", "#{session_name}").split() else ""
    out = applescript(f'''set cmd to {as_string(command)}
tell application "Terminal"
activate
if (count of windows) is 0 then
do script cmd
return "window"
end if
set prevTTYs to {{}}
repeat with w in windows
repeat with t in tabs of w
set end of prevTTYs to (tty of t)
end repeat
end repeat
end tell
tell application "System Events"
repeat 20 times
if frontmost of process "Terminal" then exit repeat
delay 0.1
end repeat
if frontmost of process "Terminal" then
tell process "Terminal" to keystroke "t" using command down
end if
end tell
delay 0.6
tell application "Terminal"
try
set t to selected tab of front window
if (prevTTYs does not contain (tty of t)) and (busy of t is false) then
do script cmd in t
return "tab"
end if
end try
do script cmd
return "window"
end tell''')
    return out.strip()


def launched_ok(where) -> bool:
    return where in ("tab", "window") or str(where).startswith("tmux:")


def launch_error() -> str:
    return ("tmux не запустил сессию" if TERMINAL == "tmux"
            else "Terminal не ответил (проверьте разрешение Automation)")


def opened_in(where) -> dict:
    """Where the session can be seen: a Terminal tab or window, or a tmux session and its web terminal."""
    if TERMINAL == "tmux":
        session = str(where).removeprefix("tmux:")
        return {"where": "tmux", "tmux": session, "url": terminal_url(session)}
    return {"where": where if where in ("tab", "window") else "tab"}


def help_page() -> str:
    """Cheat sheet for working on the server: every project with a link that opens its
    session in the web terminal, then how tabs, files and the desktop work."""
    import html
    esc = html.escape
    with DASH.lock:
        projects = [p for p in DASH.projects.values() if not p["closed"]]
    rows = []
    for p in sorted(projects, key=lambda p: p["title"].lower()):
        name = session_name(p)
        url = terminal_url(name)
        link = f'<a href="{esc(url)}" target="_blank">{esc(p["title"])}</a>' if url else esc(p["title"])
        rows.append(f"<tr><td>{link}</td><td><code>{esc(name)}</code></td></tr>")
    term = WEB_TERMINAL_URL.split("?")[0] if WEB_TERMINAL_URL else ""
    return f"""<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Справка: работа на сервере</title>
<style>body{{font:16px/1.55 -apple-system,system-ui,sans-serif;max-width:860px;margin:2rem auto;padding:0 1rem;color:#1d1d1f}}
h1{{font-size:1.6rem}}h2{{font-size:1.2rem;margin-top:2rem}}table{{border-collapse:collapse;width:100%}}
td{{padding:.35rem .5rem;border-bottom:1px solid #eee}}code{{background:#f3f3f5;padding:.1rem .3rem;border-radius:4px}}
a{{color:#0971eb;text-decoration:none}}a:hover{{text-decoration:underline}}kbd{{border:1px solid #ccc;border-radius:4px;padding:0 .3rem;font-size:.9em}}
@media (prefers-color-scheme:dark){{body{{background:#1c1c1e;color:#eee}}td{{border-color:#333}}code{{background:#2c2c2e}}}}</style></head><body>
<h1>Работа на сервере</h1>
<p>Каждый проект живёт в своей сессии на сервере. Сессия работает, даже когда вкладка закрыта, поэтому её можно открыть
с мака, а продолжить с телефона. Ссылка проекта открывает его сессию в веб-терминале; если сессии ещё нет, она
создаётся, и в ней запускается Claude.</p>
<h2>Проекты</h2>
<table>{"".join(rows)}</table>
<h2>Вкладки и переключение</h2>
<p>Новая вкладка проекта — это новая вкладка браузера с адресом <code>{esc(term)}?arg=имя</code>; переключаются
между проектами обычными вкладками браузера. Адрес без имени показывает все запущенные сессии и спрашивает, какую
открыть, а новое имя создаёт новую сессию с Claude. Внутри одной вкладки список сессий открывает
<kbd>Ctrl</kbd>+<kbd>B</kbd>, затем <kbd>S</kbd>: стрелками выбирается сессия, <kbd>Enter</kbd> переключает на неё.</p>
<h2>С мака в Терминале</h2>
<p>Команда <code>vm имя</code> открывает ту же сессию во вкладке Терминала, <code>vm</code> без имени показывает список,
а имя дополняется клавишей <kbd>Tab</kbd>. Команда <code>vm-get</code> забирает файлы из папки загрузок сервера в
<code>~/Downloads/from-vm</code>, а <code>vm-get файл</code> — один файл прямо в <code>~/Downloads</code>.</p>
<h2>Адреса</h2>
<p><a href="https://panel.agent.workshop.aenix.io">Панель проектов</a> показывает карточки, роадмапы и чат с Claude,
а кнопка «Открыть проект» открывает его сессию в веб-терминале.
<a href="https://desktop-tim.agent.workshop.aenix.io">Рабочий стол</a> нужен для Chrome: на нём входят на сайты, с которыми
потом работают агенты, и смотрят, что делают браузеры агентов.
<a href="https://files-tim.agent.workshop.aenix.io">Папка загрузок</a> открывает <code>~/Downloads</code> сервера:
отсюда готовые файлы скачиваются на компьютер или телефон, а файлы для Claude загружаются на сервер.</p>
</body></html>"""


# ---------------------------------------------------------------- model

class Dashboard:
    def __init__(self):
        self.state = State(STATE_FILE)
        self.github = GitHub()
        self.sessions = Sessions()
        self.summaries = Summarizer(DATA_DIR)
        self.runner = chat.Runner(HOME, DATA_DIR / "chat-logs", on_answer=lambda sid, pid: self.note_answer(sid, pid),
                                  idle_hours=float(os.environ.get("CLAUDE_DASH_CHAT_IDLE_HOURS", "8")))
        self.docs = docs.Docs(DATA_DIR)
        self.terminal = TERMINAL
        self.finance = finance.Store()
        self.asker = finance.Asker(self.finance, self.finance.path.parent / "asks.json")
        self.projects = {}
        self.live = {}
        self.lock = threading.Lock()
        self.scanned_at = 0
        self.devices = remote.Devices(self.state)
        self.aeman = aeman.Aeman(DATA_DIR, os.environ.get("CLAUDE_DASH_AEMAN_USER", "tym83"))
        self.aeman_writer = aeman.AemanWriter(DATA_DIR, Path(os.environ.get(
            "CLAUDE_DASH_AEMAN_BIN", DATA_DIR / "bin" / "aeman")))
        self.events = remote.Events()
        self.listener = None
        self.answers = {}  # transcript path -> (mtime, time of the last Claude answer)

    # -- scanning
    def scan(self):
        index = parse_index()
        sessions = self.sessions.scan()
        live = Sessions.running()
        tabs = terminal_tabs()
        for sid, info in live.items():
            info["tab_title"] = tabs.get(info["tty"])
        files = sorted(MEMORY_DIR.glob("project_*.md"))
        raw = [self.read_memory(path, index) for path in files]
        raw = [p for p in raw if p]
        for p in raw:
            expanded = []
            for d in p["dirs"]:
                for e in expand_dir(d):
                    if e not in expanded:
                        expanded.append(e)
            p["dirs"] = expanded
        all_dirs = {d for p in raw for d in p["dirs"]}
        with ThreadPoolExecutor(8) as pool:
            gits = dict(zip(all_dirs, pool.map(git_info, all_dirs)))
        projects = {}
        for proj in raw:
            repos = {}
            for d in proj["dirs"]:
                info = gits.get(d)
                if info and info["path"] not in repos:
                    repos[info["path"]] = info
            proj["git"] = list(repos.values())
            names = list(proj["repos_mentioned"])
            for info in proj["git"]:
                if info["repo"] and info["repo"].lower() not in [n.lower() for n in names]:
                    names.insert(0, info["repo"])
            proj["repos"] = names[:10]
            proj["own_repos"] = {r for r in proj["repos"] if is_personal(r)} | \
                {g["repo"] for g in proj["git"] if g["repo"]}
            self.github.wanted.update(proj["repos"])
            proj["sessions"] = self.match_sessions(proj, sessions)
            projects[proj["id"]] = proj
        # Sessions pinned by hand belong to exactly one project.
        pins = self.state.data.get("session_project", {})
        for p in projects.values():
            p["sessions"] = [s for s in p["sessions"] if pins.get(s["id"], p["id"]) == p["id"]]
            for s in p["sessions"]:
                if pins.get(s["id"]) == p["id"]:
                    s["primary"] = s["origin"] = True
        for sid, pid in pins.items():
            proj = projects.get(pid)
            if proj and sid in sessions and not any(s["id"] == sid for s in proj["sessions"]):
                s = sessions[sid]
                proj["sessions"].insert(0, {"id": sid, "title": s["title"], "mtime": s["mtime"], "mentions": 0,
                                            "share": 0, "score": 99, "origin": True, "primary": True, "titled": False})
        # A session that is a main topic of many projects is a general one (reorganising, reviews):
        # it should not be offered as "the" session of each of them.
        spread = Counter(s["id"] for p in projects.values() for s in p["sessions"] if s["primary"])
        for p in projects.values():
            for s in p["sessions"]:
                if s["primary"] and spread[s["id"]] > 3 and not s["origin"] and not s.get("titled"):
                    s["primary"] = False
        with self.lock:
            before = self.live
            self.projects, self.live, self.scanned_at = projects, live, now()
        # A terminal session that was busy on the previous scan and is idle now has answered.
        for sid, info in live.items():
            if before.get(sid, {}).get("status") == "busy" and info.get("status") != "busy":
                self.note_answer(sid)

    def read_memory(self, path: Path, index):
        text = path.read_text(errors="replace")
        meta, body = parse_frontmatter(text)
        title, hook, section = index.get(path.name, (None, "", ""))
        if "не поднимать" in hook or "удалено по личным причинам" in hook:
            return None
        description = meta.get("description", "")
        title = title or re.split(r"\s+[—-]\s+", description, maxsplit=1)[0] or path.stem
        mtime = path.stat().st_mtime
        year = datetime.fromtimestamp(mtime).year
        items, nexts = roadmap_from_markdown(body, "memory", year, mtime)
        candidates = [(mtime, nexts[-1])] if nexts else []
        dirs = extract_dirs(body)
        for d in dirs:
            for name in ROADMAP_FILES:
                f = d / name
                if f.is_file():
                    fmtime = f.stat().st_mtime
                    fitems, fnexts = roadmap_from_markdown(f.read_text(errors="replace"), f"{d.name}/{name}",
                                                           year, fmtime)
                    items += fitems[-80:]
                    if fnexts:
                        candidates.append((fmtime, fnexts[-1]))
        next_up = max(candidates)[1] if candidates else None
        for item in items:
            if item["kind"] == "next" and item["text"] != next_up:
                item["kind"] = "task"
        closed = (meta["status"] == "closed") if meta.get("status") else \
            bool(re.search(r"ЗАКРЫТО|закрыт полностью|РЕАЛИЗОВАН .*хвостов нет", hook))
        home = Path(os.path.expanduser(meta["home"])) if meta.get("home") else next(
            (d for d in dirs if is_group_dir(d)), None)
        if home and home not in dirs and home.is_dir():
            dirs.insert(0, home)
        backlog_path = home / "BACKLOG.md" if home and (home / "BACKLOG.md").is_file() else None
        return {
            "id": path.stem,
            "file": str(path),
            "title": title,
            "hook": hook,
            "section": section,
            "description": description,
            "about": about_text(body),
            "body": body,
            "closed": closed,
            "memory_mtime": mtime,
            "last_note": last_dated_paragraph(body, year),
            "memory_ts": memory_timestamp(body, year, mtime),
            "origin_session": meta.get("originSessionId"),
            "aliases": [proj_id.strip() for proj_id in meta.get("merged_from", "").split(",") if proj_id.strip()],
            "dirs": dirs,
            "repos_mentioned": extract_repos(body),
            "links": extract_links(body),
            "items": dedupe(items),
            "next": next_up,
            "home": str(home) if home else None,
            "backlog": backlog_path,
        }

    @staticmethod
    def match_sessions(proj, sessions):
        result = []
        for sid, s in sessions.items():
            names = {proj["id"], *proj["aliases"]}
            count = sum(s["mentions"].get(n, 0) for n in names)
            origin = sid == proj["origin_session"]
            if not count and not origin:
                continue
            share = count / s["total"] if s["total"] else 0
            top = max(s["mentions"].values(), default=0)
            titled = title_match(s["title"], proj["title"])
            # A session belongs to a project when this project is among its main topics.
            primary = origin or titled or (count >= 3 and count >= 0.4 * top)
            score = share * 10 + min(count, 30) / 3 + (5 if origin else 0) + (8 if titled else 0)
            result.append({"id": sid, "title": s["title"], "mtime": s["mtime"], "mentions": count,
                           "share": round(share, 3), "score": round(score, 2), "origin": origin,
                           "primary": primary, "titled": titled})
        result.sort(key=lambda s: (-s["score"], -s["mtime"]))
        return result[:15]

    # -- views
    def build(self, pid, full=False):
        with self.lock:
            proj = self.projects.get(pid)
            live = dict(self.live)
        if not proj:
            return None
        checked = self.state.get("checked", pid, {})
        manual = self.state.get("manual", pid, [])
        extra_links = self.state.get("links", pid, [])
        snoozed = self.state.get("snoozed", pid, 0)
        hidden = bool(self.state.get("hidden", pid, 0))
        launched = self.state.get("launched", pid, [])

        curated = None
        if proj["backlog"] and proj["backlog"].is_file():
            curated = backlog.parse(proj["backlog"])
        items = [dict(i) for i in proj["items"]] if not curated else [
            dict(i, source=i["section"], date=date_ts(i["date"])) for i in curated["items"]]
        for m in manual:
            items.append({"id": m["id"], "text": m["text"], "done": m.get("done", False), "kind": "manual",
                          "source": "вручную", "date": m.get("created")})
        updates = [(proj["memory_ts"], "memory", proj["last_note"][1] if proj["last_note"] else proj["description"])]
        commits30 = 0
        for g in proj["git"]:
            commits30 += g["commits30"]
            if g["commits"]:
                head = g["commits"][0]
                same_day = [c["subject"] for c in g["commits"] if head["ts"] - c["ts"] < 86400][:5]
                updates.append((head["ts"], f"git · {Path(g['path']).name}", "; ".join(same_day)))
        open_issues = 0
        repo_links = []
        for repo in proj["repos"]:
            gh = self.github.get(repo) or {}
            if gh.get("missing"):
                continue
            repo_links.append({"label": repo, "url": gh.get("html_url") or f"https://github.com/{repo}",
                               "kind": "github"})
            if gh.get("homepage"):
                proj_home = gh["homepage"]
                if not proj_home.startswith("http"):
                    proj_home = "https://" + proj_home
                repo_links.append({"label": link_label(proj_home), "url": proj_home, "kind": link_kind(proj_home)})
            if gh.get("pushed_at") and (repo in proj["own_repos"]):
                ts = datetime.fromisoformat(gh["pushed_at"].replace("Z", "+00:00")).timestamp()
                head = gh.get("head") or {}
                updates.append((ts, f"push · {repo}", head.get("message") or "Обновление в репозитории на GitHub"))
            for issue in gh.get("issues", []):
                is_open = issue["state"] == "OPEN"
                open_issues += is_open
                if not is_open or repo not in proj["own_repos"]:
                    continue
                items.append({"id": short_id("issue", repo, str(issue["number"])), "text": issue["title"],
                              "done": not is_open, "kind": "issue", "source": repo, "label": f"#{issue['number']}",
                              "url": issue["url"], "github_state": issue["state"], "section": "Issues на GitHub",
                              "date": iso_ts(issue.get("closedAt") or issue.get("updatedAt"))})
        for item in items:
            if item["id"] in checked:
                item["done"] = checked[item["id"]]
                item["overridden"] = True

        last_ts, last_source, last_what = max(updates, key=lambda u: u[0])
        raw_what = last_what
        if last_source.startswith(("git", "push")):
            day = [u[2] for u in updates if u[1].startswith(("git", "push")) and last_ts - u[0] < 86400]
            raw_what = "\n".join(dict.fromkeys(day))
        human = self.summaries.get(pid, proj["title"], datetime.fromtimestamp(last_ts).strftime("%d.%m.%Y"), raw_what)
        session_ids = {s["id"] for s in proj["sessions"] if s["primary"]} | set(launched)
        live_sessions = [dict(live[sid], id=sid) for sid in session_ids if sid in live]
        unread = self.unread(pid, live_sessions)
        if curated:
            tasks = [i for i in items if i["kind"] not in ("issue",)]
            open_tasks = [i for i in tasks if not i["done"] and i["kind"] in ("next", "waiting", "manual")]
            nexts = [i["text"] for i in items if i["kind"] in ("next", "manual") and not i["done"]]
            next_up = nexts[0] if nexts else None
        else:
            tasks = [i for i in items if i["kind"] in ("task", "next", "manual", "issue")]
            open_tasks = [i for i in tasks if not i["done"]]
            nexts = [i["text"] for i in items if i["kind"] == "next" and not i["done"]]
            next_up = nexts[0] if nexts else (open_tasks[0]["text"] if open_tasks else None)
        if proj["closed"] and not nexts:
            next_up = None
        articles_open = len(self.docs.without_tabs(self, [{"project": pid, "item": i["id"], "text": i["text"]}
                                                          for i in items if i["kind"] == "articles" and not i["done"]]))
        anchor = max(last_ts, snoozed or 0)
        stale = not proj["closed"] and not hidden and now() - anchor > STALE_SECONDS
        links = dedupe_links(repo_links + proj["links"] + [dict(l, kind=l.get("kind") or link_kind(l["url"]), custom=True)
                                                          for l in extra_links])
        card = {
            "id": pid,
            "title": proj["title"],
            "description": proj["description"],
            "hook": proj["hook"],
            "section": proj["section"],
            "area": self.state.get("area", pid, None) or area_of(proj["section"], proj["title"], pid),
            "closed": proj["closed"],
            "hidden": hidden,
            "last_update": last_ts,
            "last_source": last_source,
            "last_what": human or last_what,
            "last_human": bool(human),
            "snoozed_at": snoozed or None,
            "stale": stale,
            "stale_at": anchor + STALE_SECONDS,
            "next": next_up,
            "tasks_total": len(tasks),
            "tasks_done": sum(1 for i in tasks if i["done"]),
            "articles_open": articles_open,
            "curated": bool(curated),
            "tasks_open": len(open_tasks),
            "issues_open": open_issues,
            "commits30": commits30,
            "sessions": len(proj["sessions"]),
            "live": len(live_sessions),
            "unread": unread,
            "links": links[:6],
            "repos": proj["repos"],
        }
        if not full:
            return card
        card.update({
            "about": (curated or {}).get("intro") or proj["about"],
            "home": proj["home"],
            "backlog_file": str(proj["backlog"]) if proj["backlog"] else None,
            "chat_session": self.state.get("chat", pid, None),
            "file": proj["file"],
            "dirs": [str(d) for d in proj["dirs"]],
            "git": [{"path": g["path"], "repo": g["repo"], "commits30": g["commits30"]} for g in proj["git"]],
            "links": links,
            "items": items if curated else sorted(items, key=item_order),
            "recent_commits": sorted(({"ts": c["ts"], "subject": c["subject"], "repo": Path(g["path"]).name}
                                      for g in proj["git"] for c in g["commits"][:8]), key=lambda c: -c["ts"])[:10],
            "session_list": [dict(s, live=s["id"] in live) for s in proj["sessions"]],
            "live_sessions": live_sessions,
            "updates": sorted([{"ts": u[0], "source": u[1], "what": u[2]} for u in updates],
                              key=lambda u: -u["ts"])[:6],
        })
        return card

    def last_answer(self, sid):
        """Time of Claude's last text answer in a session, cached by transcript mtime."""
        path = chat.find_transcript(CLAUDE_DIR, sid)
        if not path:
            return 0
        mtime = path.stat().st_mtime
        cached = self.answers.get(path)
        if cached and cached[0] == mtime:
            return cached[1]
        msgs = chat.read_log(path, max(0, path.stat().st_size - 300_000))["messages"]
        ts = next((iso_ts(m["ts"]) for m in reversed(msgs) if m["role"] == "assistant" and m.get("ts")), 0) or 0
        self.answers[path] = (mtime, ts)
        return ts

    def unread(self, pid, live_sessions):
        """True when Claude finished an answer in this project's chats after the chat was last opened."""
        busy = {s["id"] for s in live_sessions if s.get("status") == "busy"}
        sids = {s["id"] for s in live_sessions}
        own = self.state.get("chat", pid, None)
        if own:
            sids.add(own)
        answer = max((self.last_answer(sid) for sid in sids if sid not in busy and not self.runner.busy(sid)),
                     default=0)
        if not answer:
            return False
        read_at = self.state.get("chat_read", pid, None)
        if read_at is None:  # first sight: what was there before the indicator existed counts as read
            self.state.update(lambda d: d["chat_read"].__setitem__(pid, answer))
            return False
        return answer > read_at

    def mark_read(self, pid):
        self.state.update(lambda d: d["chat_read"].__setitem__(pid, now()))

    def articles(self):
        """Unpublished articles and longreads from every project's roadmap."""
        with self.lock:
            projects = list(self.projects.values())
        out = []
        for proj in projects:
            if proj["closed"] or not proj["backlog"] or self.state.get("hidden", proj["id"], None):
                continue
            try:
                items = backlog.parse(proj["backlog"])["items"]
            except OSError:
                continue
            # Articles live in the "Статьи" section, but sessions also put them in "Дальше" or "Ждёт":
            # such a step counts when it names an article in its first words.
            overrides = self.state.data.get("article_status", {})
            for i in items:
                if i["done"]:
                    continue
                if i["kind"] != "articles" and (i["kind"] not in ("next", "waiting")
                                                or not ARTICLE_WORDS.search(i["text"][:45])
                                                or re.match(r"\W*после\b", i["text"], re.I)):
                    continue
                key = f"{proj['id']}:{i['id']}"
                out.append({"project": proj["id"], "project_title": proj["title"], "item": i["id"], "text": i["text"],
                            "part": i.get("part"), "from": i["kind"],
                            "status": overrides.get(key) or article_status(i["text"], i["kind"])})
        return out

    def aeman_done(self, uid, done):
        """Mark an aeman card done (or reopen it) through the local aeman replica."""
        if not self.aeman_writer.available():
            return {"ok": False, "error": "нет локального aeman: положите бинарник в ~/.claude-dashboard/bin/aeman"}
        try:
            self.aeman_writer.done(uid) if done else self.aeman_writer.reopen(uid)
        except Exception as exc:
            return {"ok": False, "error": f"aeman: {exc}"}

        def apply(d):
            if done:
                d["aeman_done"][uid] = now()
            else:
                d["aeman_done"].pop(uid, None)
        self.state.update(apply)
        # The replica pushes within seconds; pull the board after that so the list catches up.
        threading.Timer(25, self.aeman.refresh).start()
        return {"ok": True}

    def focus(self):
        """Today's focus list with fresh titles from the projects, articles and aeman."""
        with self.state.lock:
            items = [dict(i) for i in self.state.data["focus"]]
        articles = {f"{a['project']}:{a['item']}": a for a in self.articles()} \
            if any(i["type"] == "article" for i in items) else {}
        tasks = {t["id"]: t for t in self.aeman.snapshot()["tasks"]}
        for i in items:
            i["gone"] = False
            if i["type"] == "project":
                p = self.projects.get(i["ref"])
                if p:
                    i["text"], i["meta"] = p["title"], ""
                    card = self.build(i["ref"])
                    i["meta"] = ("Дальше: " + card["next"]) if card and card["next"] else ""
                else:
                    i["gone"] = True
            elif i["type"] == "article":
                a = articles.get(i["ref"])
                if a:
                    i["text"], i["meta"], i["project"] = a["text"], a["project_title"], a["project"]
                else:
                    i["gone"] = True  # published or removed from the roadmap
                    i["project"] = i["ref"].split(":")[0]
            elif i["type"] == "doc":
                s = self.docs.find_series(self, i["ref"])
                d = None if s else self.docs.get(self, i["ref"])
                if s:
                    i["text"], i["project"] = s["title"], s["project"]
                    i["meta"] = " · ".join([self.projects[s["project"]]["title"], "серия статей"])
                elif d and not d.get("hidden"):
                    sm = self.docs.summary(self, d)
                    i["text"], i["project"] = sm["title"], sm["project"]
                    i["meta"] = " · ".join([sm["project_title"], docs.STAGES.get(sm["stage"], "").lower()])
                else:
                    i["gone"] = True
            elif i["type"] == "aeman":
                t = tasks.get(i["ref"])
                if t:
                    i["text"] = t["title"]
                    i["meta"] = " · ".join(x for x in (t["zone_label"], t["epic"], t["team"]) if x)
                    i["zone"] = t["zone"]
                else:
                    i["gone"] = True  # finished or parked in aeman
        return items

    def focus_add(self, kind, ref, text):
        item = {"id": uuid.uuid4().hex[:10], "type": kind, "ref": ref, "text": text[:400], "added": now(), "done_at": None}

        def apply(d):
            if kind != "own" and any(i["type"] == kind and i["ref"] == ref for i in d["focus"]):
                return
            d["focus"].append(item)
        self.state.update(apply)

    def focus_update(self, fid, **changes):
        def apply(d):
            for i in d["focus"]:
                if i["id"] == fid:
                    i.update(changes)
            if changes.get("removed"):
                d["focus"] = [i for i in d["focus"] if i["id"] != fid]
            # Done items stay a day so today's progress is visible, then leave the list.
            d["focus"] = [i for i in d["focus"] if not i.get("done_at") or now() - i["done_at"] < 36 * 3600]
        self.state.update(apply)

    def cards(self):
        with self.lock:
            ids = list(self.projects)
        return [self.build(pid) for pid in ids]

    # -- actions
    def open_project(self, pid):
        card = self.build(pid, full=True)
        if not card:
            return {"ok": False, "error": "unknown project"}
        launched = self.state.get("launched", pid, [])
        live = card["live_sessions"]
        if live:
            order = {s["id"]: i for i, s in enumerate(card["session_list"])}
            live.sort(key=lambda s: (s["id"] not in launched, order.get(s["id"], 99)))
            target = live[0]
            focused = focus_tty(target["tty"])
            if focused:
                return {"ok": True, "action": "focused", "tty": target["tty"], "title": target.get("tab_title"),
                        **opened_in(focused)}
        # One project, one thread: if Claude is answering in the background right now, a second
        # session would work on the same files in parallel and neither would know about the other.
        own = card["chat_session"]
        candidates = [s for s in card["session_list"] if s.get("primary") or s["id"] in launched]
        if own and not any(s["id"] == own for s in candidates):
            candidates.append({"id": own, "title": "Чат с панели", "mtime": 0})
        headless = headless_sessions()
        for s in candidates:
            # An idle background session of the panel steps aside: the terminal resumes it.
            if self.runner.owns(s["id"]) and self.runner.stop(s["id"]):
                continue
            if s["id"] in headless or self.runner.busy(s["id"]):
                return {"ok": False, "busy": True,
                        "error": f"по проекту сейчас работает фоновая сессия «{(s.get('title') or 'Чат с панели')[:60]}». "
                                 "Дождитесь, пока она закончит, иначе в проекте пойдут две параллельные работы; "
                                 "потом кнопка откроет эту же сессию в терминале"}
        # Otherwise continue the project's latest session instead of starting a parallel one.
        def mtime(s):
            if s.get("mtime"):
                return s["mtime"]
            path = chat.find_transcript(CLAUDE_DIR, s["id"])
            return path.stat().st_mtime if path else 0
        candidates = [s for s in candidates if chat.find_transcript(CLAUDE_DIR, s["id"])]
        if candidates:
            target = max(candidates, key=mtime)
            command = f"cd {sh_quote(str(HOME))} && claude --resume {target['id']}"
            where = launch_session(command, session_name(card))
            if not launched_ok(where):
                return {"ok": False, "error": launch_error()}
            return {"ok": True, "action": "resumed", "session": target["id"],
                    "title": target.get("title"), **opened_in(where)}
        session_id = str(uuid.uuid4())
        prompt = (
            f"Проект «{card['title']}». Собери всю информацию по нему: memory-файл {card['file']}"
            + (f", каталоги {', '.join(card['dirs'])}" if card["dirs"] else "")
            + (f", репозитории {', '.join(card['repos'])}" if card["repos"] else "")
            + ", прошлые сессии Claude по этому проекту. Ответь коротко: что это за проект, что уже сделано, "
              "что на очереди. Ничего не меняй, пока я не скажу."
        )
        command = (f"cd {sh_quote(str(HOME))} && claude --session-id {session_id} "
                   f"-n {sh_quote(card['title'][:60])} {sh_quote(prompt)}")
        where = launch_session(command, session_name(card))
        if not launched_ok(where):
            return {"ok": False, "error": launch_error()}
        self.state.update(lambda d: d["launched"].setdefault(pid, []).append(session_id))
        return {"ok": True, "action": "launched", "session": session_id, **opened_in(where)}

    def backlog_of(self, pid):
        proj = self.projects.get(pid)
        return proj["backlog"] if proj and proj["backlog"] and proj["backlog"].is_file() else None

    def check(self, pid, item_id, done):
        path = self.backlog_of(pid)
        if path and backlog.toggle(path, item_id, done):
            return

        def apply(d):
            for m in d["manual"].get(pid, []):
                if m["id"] == item_id:
                    m["done"] = done
                    return
            d["checked"].setdefault(pid, {})[item_id] = done
        self.state.update(apply)

    def pin_session(self, sid, pid):
        self.state.update(lambda d: d["session_project"].__setitem__(sid, pid))
        self.scan()

    def snooze(self, pid):
        self.state.update(lambda d: d["snoozed"].__setitem__(pid, now()))

    def set_hidden(self, pid, hidden):
        def apply(d):
            if hidden:
                d["hidden"][pid] = now()
            else:
                d["hidden"].pop(pid, None)
        self.state.update(apply)

    def add_item(self, pid, text):
        path = self.backlog_of(pid)
        if path:
            backlog.add(path, text[:400])
            return
        item = {"id": "m" + uuid.uuid4().hex[:11], "text": text.strip()[:400], "done": False, "created": now()}
        self.state.update(lambda d: d["manual"].setdefault(pid, []).append(item))

    def delete_item(self, pid, item_id):
        path = self.backlog_of(pid)
        if path and not item_id.startswith("m"):
            backlog.delete(path, item_id)
            return
        self.state.update(lambda d: d["manual"].__setitem__(
            pid, [m for m in d["manual"].get(pid, []) if m["id"] != item_id]))

    def terminal_send(self, pid, text, prefer=None):
        """Give the text to Claude in the project's tmux session (the one `?arg=<folder>` opens).

        In order: Claude already running in that tmux session gets the text typed in; the
        preferred session, if it is open in another tmux session, gets it there; otherwise
        Claude starts in the project's tmux session (a new window if the session exists),
        resuming the preferred or the latest session of the project, with the text as its
        first message. Nothing is started in the background."""
        card = self.build(pid, full=True)
        if not card:
            return {"ok": False, "error": "unknown project"}
        name = session_name(card)
        running = Sessions.running()
        panes = tmux_panes()

        def typed(sid, tty, where):
            if not type_into_tty(tty, text):
                return None
            return {"ok": True, "session": sid, "via": "terminal", **opened_in("tmux:" + where)}

        here = [(sid, s["tty"]) for sid, s in running.items()
                if panes.get(s["tty"], ("", ""))[1] == name and claude_in_front(s["tty"])]
        here.sort(key=lambda x: x[0] != prefer)
        for sid, tty in here:
            res = typed(sid, tty, name)
            if res:
                return res
        if prefer and prefer in running and running[prefer]["tty"] in panes:
            res = typed(prefer, running[prefer]["tty"], panes[running[prefer]["tty"]][1])
            if res:
                return res
        # Start Claude: resume the preferred session, else the project's latest one.
        launched = self.state.get("launched", pid, [])
        candidates = ([prefer] if prefer else []) + [
            s["id"] for s in sorted(card["session_list"], key=lambda s: -(s.get("mtime") or 0))
            if s.get("primary") or s["id"] in launched]
        if card.get("chat_session"):
            candidates.append(card["chat_session"])
        target = next((c for c in candidates if c and chat.find_transcript(CLAUDE_DIR, c)), None)
        if target and self.runner.owns(target) and not self.runner.stop(target):
            return {"ok": False, "busy": True, "error": "эта сессия сейчас отвечает в фоне; дождитесь, пока она закончит"}
        if target and (target in headless_sessions() or target in running):
            return {"ok": False, "busy": True,
                    "error": "эта сессия сейчас работает вне терминала проекта; дождитесь, пока она закончит"}
        if target:
            command = f"cd {sh_quote(str(HOME))} && claude --chrome --resume {target} {sh_quote(text)}"
        else:
            target = str(uuid.uuid4())
            context = (f"Проект «{card['title']}». Память проекта: {card['file']}."
                       + (f" Папка проекта: {card['home']}." if card.get("home") else "")
                       + (f" Роадмап: {card['backlog_file']}." if card.get("backlog_file") else ""))
            command = (f"cd {sh_quote(str(HOME))} && claude --chrome --session-id {target} "
                       f"-n {sh_quote(card['title'][:60])} {sh_quote(context + chr(10) + chr(10) + text)}")
            self.state.update(lambda d: d["launched"].setdefault(pid, []).append(target))
        if name in tmux("list-sessions", "-F", "#{session_name}").split():
            run(["tmux", "new-window", "-t", name + ":", "-c", str(HOME), "bash", "-lc", command + "; exec bash"])
            where = "tmux:" + name
        else:
            where = launch_session(command, name)
        if not launched_ok(where):
            return {"ok": False, "error": launch_error()}
        return {"ok": True, "session": target, "via": "terminal", "started": True, **opened_in(where)}

    def chat_sessions(self, pid, include=None):
        card = self.build(pid, full=True)
        live = {s["id"]: s for s in card["live_sessions"]}
        result, seen = [], set()
        own = card["chat_session"]
        panes = tmux_panes() if TERMINAL == "tmux" else {}
        for s in card["live_sessions"]:
            pane = panes.get(s.get("tty"))
            result.append({"id": s["id"], "title": s.get("tab_title") or "сессия в терминале", "live": True,
                           "status": s.get("status"), **({"tmux": pane[1], "url": terminal_url(pane[1])} if pane else {})})
            seen.add(s["id"])
        if include and include not in seen and chat.find_transcript(CLAUDE_DIR, include):
            running = Sessions.running().get(include)
            pane = panes.get(running["tty"]) if running else None
            result.append({"id": include, "title": "сессия, которой ушло задание", "live": bool(running),
                           **({"tmux": pane[1], "url": terminal_url(pane[1])} if pane else {})})
            seen.add(include)
        if own and own not in seen:
            result.append({"id": own, "title": "Чат с панели", "live": False})
            seen.add(own)
        for s in card["session_list"][:6]:
            if s["id"] not in seen:
                result.append({"id": s["id"], "title": s["title"] or "прошлая сессия", "live": s["id"] in live,
                               "mtime": s["mtime"]})
                seen.add(s["id"])
        return result

    def project_of_session(self, sid):
        with self.lock:
            for p in self.projects.values():
                if any(s["id"] == sid for s in p["sessions"]):
                    return p
            pid = next((k for k, v in self.state.data["chat"].items() if v == sid), None)
            return self.projects.get(pid)

    def note_answer(self, sid, pid=None):
        """Record that Claude finished a turn in this session, for phone notifications."""
        proj = self.projects.get(pid) if pid else self.project_of_session(sid)
        path = chat.find_transcript(CLAUDE_DIR, sid)
        text = ""
        if path:
            size = path.stat().st_size
            msgs = chat.read_log(path, max(0, size - 200_000))["messages"]
            text = next((m["text"] for m in reversed(msgs) if m["role"] == "assistant"), "")
        self.events.add(proj["id"] if proj else "", proj["title"] if proj else "Claude", sid, text)

    def chat_log(self, sid, after):
        path = chat.find_transcript(CLAUDE_DIR, sid)
        if not path:
            return {"messages": [], "offset": 0, "missing": True, "busy": self.runner.busy(sid)}
        log = chat.read_log(path, after)
        with self.lock:
            live = self.live.get(sid)
        log["busy"] = self.runner.busy(sid) or bool(live and live.get("status") == "busy")
        log["queued"] = self.runner.queued(sid)
        return log

    def chat_send(self, pid, sid, text):
        text = text.strip()
        if not text:
            return {"ok": False, "error": "пустое сообщение"}
        with self.lock:
            live = self.live.get(sid) if sid else None
        if sid and not live:
            # The scan is up to 90 s old: a session opened since then must not get a second,
            # background copy of itself.
            live = Sessions.running().get(sid)
        if sid and not live and not self.runner.owns(sid) and sid in headless_sessions():
            # A background run the panel did not start (another tool resumed this session).
            return {"ok": False, "error": "эта сессия сейчас работает в фоне вне панели; дождитесь, пока она закончит"}
        if live:
            ok = type_into_tty(live["tty"], text)
            pane = tmux_panes().get(live["tty"]) if TERMINAL == "tmux" else None
            return {"ok": ok, "session": sid, "via": "terminal",
                    **(opened_in("tmux:" + pane[1]) if pane else {}),
                    **({} if ok else {"error": "во вкладке этой сессии Claude уже не работает или вкладка закрыта"})}
        if TERMINAL == "tmux":
            # On the server nothing runs in the background: the message goes to the project's
            # tmux session, the one its web terminal opens, so the work can always be watched.
            return self.terminal_send(pid, text, sid)
        card = self.build(pid, full=True)
        new = not sid or not chat.find_transcript(CLAUDE_DIR, sid)
        if not sid:
            sid = chat.new_session_id()
            self.state.update(lambda d: d["chat"].__setitem__(pid, sid))
        context = (f"Пользователь пишет из карточки проекта «{card['title']}» на локальной панели проектов. "
                   f"Память проекта: {card['file']}."
                   + (f" Папка проекта: {card['home']}." if card.get("home") else "")
                   + (f" Роадмап: {card['backlog_file']}." if card.get("backlog_file") else "")
                   + " Отвечай по этому проекту; ответ увидят в браузере, поэтому пиши обычным текстом с Markdown.")
        res = self.runner.send(sid, text, new, context, f"Панель: {card['title'][:50]}", project=pid)
        if res == "queued":
            return {"ok": True, "session": sid, "via": "queued", "queued": self.runner.queued(sid)}
        return {"ok": True, "session": sid, "via": "headless"}

    def add_link(self, pid, label, url):
        if not re.match(r"https?://", url):
            url = "https://" + url
        link = {"label": label.strip()[:60] or link_label(url), "url": url}
        self.state.update(lambda d: d["links"].setdefault(pid, []).append(link))

    def delete_link(self, pid, url):
        self.state.update(lambda d: d["links"].__setitem__(
            pid, [l for l in d["links"].get(pid, []) if l["url"] != url]))


def words(text: str):
    return {w for w in re.findall(r"\w{4,}", (text or "").lower())}


# Words that name a kind of work, not a project: sharing one of them says nothing about the topic.
GENERIC_WORDS = {"сайт", "сайта", "сайты", "проект", "проекта", "проекты", "панель", "панели", "статья", "статьи",
                 "статей", "курс", "курсы", "блог", "материалы", "переписка", "работа", "задачи", "план", "разбор",
                 "обновление", "настройка", "новый", "новая", "система", "отдельно", "через", "project", "site",
                 "website", "blog", "article", "articles", "with", "from"}


def title_match(session_title, project_title) -> bool:
    a = words(session_title) - GENERIC_WORDS
    b = words(project_title) - GENERIC_WORDS
    # Most of the project's own words must be in the session title, not the other way round:
    # "Cozystack AI/ML Platform" shares only "platform" with "Aenix Enterprise Platform".
    return bool(a and b) and len(a & b) / len(b) >= 0.5


def sh_quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def date_ts(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").replace(hour=12).timestamp()
    except ValueError:
        return None


def iso_ts(value):
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def dedupe(items):
    seen, out = set(), []
    for item in items:
        if item["text"] and item["id"] not in seen:
            seen.add(item["id"])
            out.append(item)
    return out


def dedupe_links(links):
    seen, out = set(), []
    for link in links:
        key = link["url"].rstrip("/").lower()
        if key not in seen:
            seen.add(key)
            out.append(link)
    return out


def item_order(item):
    rank = {"next": 0, "manual": 1, "task": 2, "issue": 3, "event": 4, "commit": 5}[item["kind"]]
    return (item["done"], rank, -(item.get("date") or 0))


# ---------------------------------------------------------------- http

DASH = Dashboard()


UNPAIRED_PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Проекты Claude</title><body style="font:16px -apple-system,sans-serif;padding:32px;max-width:520px">
<h2>Телефон не привязан</h2><p>Откройте панель на маке, нажмите «Телефон» и отсканируйте QR-код
привязки в приложении «Проекты Claude».</p></body>""".encode()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    @property
    def remote(self):
        return getattr(self.server, "remote", False)

    def allowed_host(self):
        host = (self.headers.get("Host") or "").split(":")[0]
        if self.remote:
            return bool(DASH.listener and host == DASH.listener.ip)
        return host in ("127.0.0.1", "localhost") or host in PUBLIC_HOSTS

    def device(self):
        """The paired device behind a remote request, or None."""
        auth = self.headers.get("Authorization") or ""
        token = auth[7:].strip() if auth.startswith("Bearer ") else ""
        if not token:
            cookie = SimpleCookie(self.headers.get("Cookie") or "")
            token = cookie["dash_token"].value if "dash_token" in cookie else ""
        return DASH.devices.check(token)

    def send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the page went away or reloaded; the action itself has already happened

    def query(self):
        return dict(q.split("=", 1) for q in self.path.partition("?")[2].split("&") if "=" in q)

    def do_GET(self):
        if not self.allowed_host():
            return self.send(403, {"error": "forbidden"})
        path = self.path.split("?")[0]
        if self.remote and not self.device():
            if path.startswith("/api/"):
                return self.send(401, {"error": "device not paired"})
            return self.send(401, UNPAIRED_PAGE, "text/html; charset=utf-8")
        if path == "/help":
            return self.send(200, help_page().encode(), "text/html; charset=utf-8")
        if path in ("/", "/index.html"):
            return self.send(200, (STATIC_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/static/qrcode.js" and not self.remote:
            return self.send(200, (STATIC_DIR / "qrcode.js").read_bytes(), "text/javascript; charset=utf-8")
        if path == "/api/projects":
            return self.send(200, {"projects": DASH.cards(), "scanned_at": DASH.scanned_at,
                                   "stale_days": STALE_SECONDS // 86400, "remote": self.remote,
                                   "web_terminal": bool(TERMINAL == "tmux" and WEB_TERMINAL_URL),
                                   "editor_url": "" if self.remote else editor_url()})
        if path == "/static/docs.js":
            return self.send(200, (STATIC_DIR / "docs.js").read_bytes(), "text/javascript; charset=utf-8")
        if path == "/api/docs":
            return self.send(200, {**DASH.docs.listing(DASH), "sites": docs.SITES, "stages": docs.STAGES, "home": str(Path.home()),
                                   "projects": [{"id": p["id"], "title": p["title"]} for p in DASH.cards() if not p["closed"]]})
        m = re.fullmatch(r"/api/doc/(\w+)(/file)?", path)
        if m:
            if m.group(2):
                q = self.query()
                f = DASH.docs.file_path(DASH, m.group(1), q.get("lang", "ru"), urllib.parse.unquote(q.get("p", "")))
                if not f:
                    return self.send(404, {"error": "not found"})
                return self.send(200, f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream")
            s = DASH.docs.find_series(DASH, m.group(1))  # the address of a series opens its first article
            did = s["articles"][0]["id"] if s and s["articles"] else m.group(1)
            d = DASH.docs.get(DASH, did)
            if not d:
                return self.send(404, {"error": "; ".join(s["errors"]) if s else "not found"})
            return self.send(200, dict(DASH.docs.summary(DASH, d, with_text=self.query().get("text") != "0"),
                                       series=DASH.docs.series_of(DASH, did)))
        if path == "/static/finance.js":
            return self.send(200, (STATIC_DIR / "finance.js").read_bytes(), "text/javascript; charset=utf-8")
        if path.startswith("/api/finance"):
            return self.finance_get(path)
        if path == "/api/limits":
            return self.send(200, limits.snapshot(HOME, DATA_DIR))
        if path == "/api/focus":
            return self.send(200, {"focus": DASH.focus()})
        if path == "/api/articles":
            hidden = DASH.state.data["hidden_articles"]
            return self.send(200, {"articles": [dict(a, hidden=f"{a['project']}:{a['item']}" in hidden)
                                                for a in DASH.docs.without_tabs(DASH, DASH.articles())]})
        if path == "/api/aeman":
            snap = DASH.aeman.snapshot()
            hidden = DASH.state.data["hidden_tasks"]
            # Marked done from the panel and not yet gone from the pulled board: keep them off the list.
            done = {k for k, t in DASH.state.data["aeman_done"].items() if now() - t < 3600}
            snap["tasks"] = [t for t in snap["tasks"] if t["id"] not in done]
            snap["tasks"] = [dict(t, hidden=t["id"] in hidden) for t in snap["tasks"]]
            return self.send(200, snap)
        if path == "/api/events":
            after = self.query().get("after", "0")
            return self.send(200, DASH.events.since(int(after) if after.isdigit() else 0))
        if path == "/api/devices" and not self.remote:
            return self.send(200, {"devices": DASH.devices.list(), "url": DASH.listener.url() if DASH.listener else None,
                                   "apk": APK_URL})
        m = re.fullmatch(r"/api/projects/([\w-]+)/chat/sessions", path)
        if m and m.group(1) in DASH.projects:
            inc = self.query().get("include", "")
            return self.send(200, {"sessions": DASH.chat_sessions(m.group(1), inc if re.fullmatch(r"[0-9a-f-]{36}", inc) else None)})
        m = re.fullmatch(r"/api/sessions/([0-9a-f-]{36})/log", path)
        if m:
            query = self.query()
            after = int(query.get("after", "-1")) if query.get("after", "-1").lstrip("-").isdigit() else -1
            return self.send(200, DASH.chat_log(m.group(1), after))
        m = re.fullmatch(r"/api/projects/([\w-]+)", path)
        if m:
            card = DASH.build(m.group(1), full=True)
            return self.send(200, card) if card else self.send(404, {"error": "not found"})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        # The custom header blocks cross-site form posts; Host check blocks DNS rebinding.
        if not self.allowed_host() or self.headers.get("X-Dashboard") != "1":
            return self.send(403, {"error": "forbidden"})
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self.send(400, {"error": "bad json"})
        path = self.path.split("?")[0]
        if self.remote and path == "/api/pair":
            token = DASH.devices.pair(str(body.get("code", "")), str(body.get("name", "")))
            return self.send(200, {"token": token}) if token else self.send(403, {"error": "код устарел, покажите новый"})
        if self.remote and not self.device():
            return self.send(401, {"error": "device not paired"})
        if path.startswith("/api/devices/"):
            if self.remote:
                return self.send(403, {"error": "только с мака"})
            if path == "/api/devices/pair":
                url = DASH.listener.url() if DASH.listener else None
                if not url:
                    return self.send(200, {"ok": False, "error": "Tailscale на маке не запущен"})
                code = DASH.devices.start_pairing()
                return self.send(200, {"ok": True, "url": url, "code": code,
                                       "link": f"claudedash://pair?url={url}&code={code}"})
            if path == "/api/devices/revoke":
                DASH.devices.revoke(str(body.get("id", "")))
                return self.send(200, {"devices": DASH.devices.list()})
            return self.send(404, {"error": "not found"})
        if path == "/api/focus/add":
            kind, ref, text = body.get("type"), str(body.get("ref", "")), str(body.get("text", "")).strip()
            if kind not in ("project", "article", "aeman", "own", "doc") or (kind == "own" and not text) \
                    or (kind != "own" and not re.fullmatch(r"[\w:-]{3,120}", ref)):
                return self.send(400, {"error": "bad request"})
            DASH.focus_add(kind, ref, text)
            return self.send(200, {"focus": DASH.focus()})
        if path in ("/api/focus/done", "/api/focus/remove", "/api/focus/move"):
            fid = str(body.get("id", ""))
            if path == "/api/focus/done":
                DASH.focus_update(fid, done_at=now() if body.get("done") else None)
            elif path == "/api/focus/remove":
                DASH.focus_update(fid, removed=True)
            else:
                order = [str(x) for x in body.get("order", [])]
                DASH.state.update(lambda d: d["focus"].sort(key=lambda i: order.index(i["id"]) if i["id"] in order else 999))
            return self.send(200, {"focus": DASH.focus()})
        if path == "/api/aeman/done":
            uid = str(body.get("id", ""))
            if not re.fullmatch(r"[0-9A-Z]{26}", uid):
                return self.send(400, {"error": "bad id"})
            return self.send(200, DASH.aeman_done(uid, bool(body.get("done", True))))
        if path in ("/api/aeman/hide", "/api/articles/hide"):
            key = str(body.get("key", ""))
            if not re.fullmatch(r"[\w:-]{6,120}", key):
                return self.send(400, {"error": "bad key"})
            field = "hidden_tasks" if path == "/api/aeman/hide" else "hidden_articles"
            hide = bool(body.get("hidden"))
            DASH.state.update(lambda d: d[field].__setitem__(key, now()) if hide else d[field].pop(key, None))
            return self.send(200, {"ok": True})
        if path.startswith("/api/finance/"):
            return self.finance_post(path, body)
        if path == "/api/docs/add":
            if body.get("project") not in DASH.projects:
                return self.send(400, {"error": "выберите проект"})
            return self.send(200, DASH.docs.add(DASH, body["project"], str(body.get("path", "")), str(body.get("title", "")),
                                                body.get("item") or None))
        m = re.fullmatch(r"/api/doc/(\w+)/(\w+)", path)
        if m:
            did, action = m.groups()
            D = DASH.docs
            s = D.find_series(DASH, did)
            if s and action in ("hide", "unhide"):
                D.hide_series(DASH, s, action == "hide")
                return self.send(200, {"ok": True})
            d = D.get(DASH, did)
            if not d:
                return self.send(404, {"error": "статья не найдена"})
            title = D.summary(DASH, d)["title"]
            lang = body.get("lang") if body.get("lang") in docs.LANGS else "ru"
            if action == "save":
                return self.send(200, D.write(DASH, did, lang, str(body.get("text", "")), body.get("base"), bool(body.get("force"))))
            if action == "comment" and str(body.get("quote", "")).strip() and str(body.get("text", "")).strip():
                D.comment(DASH, did, lang, str(body["quote"]), str(body.get("before", "")), str(body["text"]))
            elif action == "comment_delete":
                D.comment_delete(DASH, did, str(body.get("id", "")))
            elif action == "resolve":
                D.resolve(DASH, did, [str(i) for i in body.get("ids", [])], str(body.get("note", "")))
            elif action == "published" and body.get("site") in docs.SITES:
                url = str(body.get("url", "")).strip()
                D.update(DASH, did, lambda x: x.setdefault("published", {}).__setitem__(body["site"], url) if url
                         else x.setdefault("published", {}).pop(body["site"], None))
            elif action == "stage" and (body.get("stage") in docs.STAGES or not body.get("stage")):
                D.update(DASH, did, lambda x: x.__setitem__("stage", body.get("stage") or None))
            elif action == "canonical" and (body.get("site") in docs.SITES or not body.get("site")):
                D.update(DASH, did, lambda x: x.__setitem__("canonical", body.get("site") or None))
            elif action == "release":
                D.update(DASH, did, lambda x: x.get("job") and x["job"].__setitem__("released", True))
            elif action == "hide":
                D.update(DASH, did, lambda x: x.__setitem__("hidden", True))
            elif action == "unhide":
                D.update(DASH, did, lambda x: x.pop("hidden", None))
            elif action == "send":
                return self.send(200, D.send_comments(DASH, did, title))
            elif action == "translate":
                return self.send(200, D.send_translate(DASH, did, title, "ru" if body.get("to") == "ru" else "en", bool(body.get("retake"))))
            elif action == "opennet":
                return self.send(200, D.send_opennet(DASH, did, title))
            elif action == "draft":
                return self.send(200, D.send_draft(DASH, did, title, str(body.get("note", ""))))
            elif action == "publish":
                sites = [x for x in (body.get("sites") or [body.get("site")]) if x in docs.SITES]
                canonical = body.get("canonical") if body.get("canonical") in docs.SITES else None
                return self.send(200, D.send_publish(DASH, did, title, sites, canonical, str(body.get("note", ""))))
            elif action == "announce":
                return self.send(200, D.send_announce(DASH, did, title, str(body.get("note", ""))))
            else:
                return self.send(400, {"error": "bad request"})
            return self.send(200, D.summary(DASH, D.get(DASH, did)))
        if path == "/api/refresh":
            DASH.scan()
            threading.Thread(target=DASH.github.refresh, kwargs={"force": True}, daemon=True).start()
            return self.send(200, {"ok": True})
        m = re.fullmatch(r"/api/projects/([\w-]+)/(\w+)", path)
        if not m or m.group(1) not in DASH.projects:
            return self.send(404, {"error": "not found"})
        pid, action = m.groups()
        if action == "open":
            return self.send(200, DASH.open_project(pid))
        if action == "pin_session" and re.fullmatch(r"[0-9a-f-]{36}", body.get("session", "")):
            DASH.pin_session(body["session"], pid)
            return self.send(200, DASH.build(pid, full=True))
        if action == "chat":
            return self.send(200, DASH.chat_send(pid, body.get("session"), body.get("text", "")))
        if action == "area" and body.get("area") in ("code", "biz"):
            DASH.state.update(lambda d: d["area"].__setitem__(pid, body["area"]))
            return self.send(200, DASH.build(pid, full=True))
        if action == "article_status" and body.get("status") in ("ready", "work", "planned") \
                and re.fullmatch(r"[0-9a-f]{12}", body.get("item", "")):
            DASH.state.update(lambda d: d["article_status"].__setitem__(f"{pid}:{body['item']}", body["status"]))
            return self.send(200, {"ok": True})
        if action == "chat_read":
            DASH.mark_read(pid)
            return self.send(200, {"ok": True})
        if action == "check":
            DASH.check(pid, body["item"], bool(body["done"]))
        elif action == "snooze":
            DASH.snooze(pid)
        elif action == "hide":
            DASH.set_hidden(pid, True)
        elif action == "unhide":
            DASH.set_hidden(pid, False)
        elif action == "add_item" and body.get("text", "").strip():
            DASH.add_item(pid, body["text"])
        elif action == "delete_item":
            DASH.delete_item(pid, body["item"])
        elif action == "add_link" and body.get("url", "").strip():
            DASH.add_link(pid, body.get("label", ""), body["url"].strip())
        elif action == "delete_link":
            DASH.delete_link(pid, body["url"])
        else:
            return self.send(400, {"error": "bad request"})
        self.send(200, DASH.build(pid, full=True))

    def finance_get(self, path):
        F = DASH.finance
        if path == "/api/finance":
            return self.send(200, {**F.overview(), "lists": F.lists()})
        if path == "/api/finance/tx":
            month = self.query().get("month", "")
            return self.send(200, {"transactions": F.transactions(month if re.fullmatch(r"\d{4}-\d{2}", month) else None)})
        if path == "/api/finance/asks":
            return self.send(200, {"asks": DASH.asker.list()})
        m = re.fullmatch(r"/api/finance/ask/(\w+)", path)
        if m:
            item = DASH.asker.get(m.group(1))
            return self.send(200, item) if item else self.send(404, {"error": "not found"})
        return self.send(404, {"error": "not found"})

    def finance_post(self, path, body):
        F = DASH.finance
        try:
            if path == "/api/finance/save":
                rid = F.save(str(body.get("table")), body.get("values") or {}, body.get("id"))
                return self.send(200, {"ok": True, "id": rid})
            if path == "/api/finance/delete":
                F.delete(str(body.get("table")), body.get("id"))
                return self.send(200, {"ok": True})
            if path == "/api/finance/balance":
                F.set_balance(body["account_id"], body["amount"], body.get("date") or None)
                return self.send(200, {"ok": True})
            if path == "/api/finance/settings":
                F.set_settings(body)
                threading.Thread(target=F.refresh_fx, daemon=True).start()
                return self.send(200, {"ok": True})
            if path == "/api/finance/rate":
                F.set_rate(str(body["currency"]), float(body["per_usd"]))
                return self.send(200, {"ok": True})
            if path == "/api/finance/prices":
                F.refresh_fx(force=True)
                done, failed = F.refresh_prices()
                return self.send(200, {"ok": True, "updated": done, "failed": failed})
            if path == "/api/finance/checkin":
                return self.send(200, F.checkin(body.get("balances") or {}, body.get("prices") or {},
                                                body.get("spend") or {}, str(body.get("note", "")),
                                                body.get("date") or None, bool(body.get("book_untracked"))))
            if path == "/api/finance/ask":
                q = str(body.get("q", "")).strip()
                if not q:
                    return self.send(400, {"error": "пустой вопрос"})
                return self.send(200, DASH.asker.ask(q[:4000], body.get("follow") or None))
            if path == "/api/finance/ask_remove":
                DASH.asker.remove(str(body.get("id", "")))
                return self.send(200, {"ok": True})
        except (ValueError, KeyError, TypeError) as exc:
            return self.send(400, {"error": str(exc) or "неверный запрос"})
        return self.send(404, {"error": "not found"})


def finance_loop():
    while True:
        try:
            DASH.finance.refresh_fx()
            DASH.finance.backup()
        except Exception as exc:  # the next tick retries
            print("finance refresh failed:", exc, flush=True)
        time.sleep(6 * 3600)


def background():
    while True:
        try:
            DASH.github.refresh()
        except Exception as exc:  # keep the loop alive; the next tick retries
            print("github refresh failed:", exc, flush=True)
        time.sleep(LOCAL_SCAN_INTERVAL)
        try:
            DASH.scan()
        except Exception as exc:
            print("scan failed:", exc, flush=True)


def main():
    DASH.scan()
    threading.Thread(target=background, daemon=True).start()
    threading.Thread(target=finance_loop, daemon=True).start()
    threading.Thread(target=DASH.aeman.loop, daemon=True).start()
    DASH.aeman_writer.start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Claude dashboard: http://{HOST}:{PORT}", flush=True)
    DASH.listener = remote.Listener(lambda ip, port: ThreadingHTTPServer((ip, port), Handler), PORT)
    threading.Thread(target=DASH.listener.loop, daemon=True).start()
    server.serve_forever()


if __name__ == "__main__":
    main()
