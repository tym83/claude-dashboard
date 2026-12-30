"""Articles: one card per article with its Russian and English files, comments,
publications and the work stage, plus tasks for the project's Claude session.

The text lives in the project's own Markdown files; the panel only keeps the
registry (which files make up an article, where it is published, comments) in
~/.claude-dashboard/docs.json. Articles listed in a series.json share one card (series.py). Articles are found in the "Статьи" sections of
the roadmaps and as article*.md files changed recently in the project folders;
any other file can be added by path.
"""
import hashlib
import tempfile
import subprocess
import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

import series

HOME = Path.home()
SITES = {
    "habr": "Хабр", "medium": "Medium", "devto": "dev.to", "linkedin": "LinkedIn",
    "aenix": "Блог aenix.io", "cozystack": "Блог cozystack.io", "opennet": "OpenNet", "other": "Другой ресурс",
}
STAGES = {
    "idea": "Идея", "draft": "Черновик", "review": "Вычитка", "agent": "Правки у нейросети",
    "ready": "Готова", "published": "Опубликована",
}
API = "http://127.0.0.1:7733"
PATH_RE = re.compile(r"(~/(?:\{[^}\s]*\}|[^\s,;)«»\"'])+|(?<![\w/])[\w.{},-]+(?:/[\w.{},-]+)+/?|[\w.{},-]+\.md\b|(?<![\w/.])[\w{},-][\w.{},-]*/(?=[\s,;)]|$))")
# Files and folders the project scan looks at: article.ru.md, article.md, article-notes.ru.md and the like.
ARTICLE_FILE = re.compile(r"^article[\w.-]*\.md$", re.I)
NOTES_FILE = re.compile(r"notes|idea|plan", re.I)
SKIP_DIRS = {"node_modules", "dist", "build", "vendor", "wt", "worktrees", "tmp", "_site", "public"}
SCAN_DEPTH = 5
RECENT_DAYS = 7
NOT_ARTICLES = {"README.MD", "README.RU.MD", "DESIGN.MD", "DESIGN.RU.MD", "CLAUDE.MD", "BACKLOG.MD", "AGENTS.MD", "SESSION_LOG.MD", "HANDOFF.MD", "CHANGELOG.MD"}


LANGS = ("ru", "en", "opennet")
OPENNET_FORM = "https://www.opennet.ru/announce_news.shtml?cache=off"
# How OpenNet news are written: https://wiki.opennet.ru/NewsRules, the form's own hints and published news.
OPENNET_RULES = """Правила новости для OpenNet (https://wiki.opennet.ru/NewsRules и подсказки формы https://www.opennet.ru/announce_news.shtml):
- Русский язык, третье лицо, нейтральный тон новостного сайта: никаких «мы», «наш», обращений к читателю, рекламы и оценок без подтверждения («лучший», «уникальный», «самый»). Автор и компания упоминаются как сторона: «компания Ænix», «разработчики проекта», «автор статьи».
- Заголовок — одна короткая фраза до 150 знаков, по которой сразу ясна суть. Типовые формы: «Выпуск X 1.2 …», «Опубликован …», «Представлен X, …», «Проект X …», «Для X подготовлен …». Без кликбейта и вырванных фраз.
- Первый абзац исчерпывает суть события. Первая ссылка в первом предложении ведёт на основной источник — конкретный материал, а не главную страницу. Для программного проекта в первом абзаце — ссылка на репозиторий, язык, на котором написан код, и лицензия («Код написан на языке Go и распространяется под лицензией Apache-2.0»).
- Без воды, канцелярита, штампов и усилителей. Длинные предложения разбивать. Перечни фактов и изменений — списком, по пункту на строку, а не в одном абзаце.
- Неочевидные термины — с английским вариантом в скобках, аббревиатуры расшифровывать. Имена команд, параметров и ресурсов — в прямых кавычках: "talosctl upgrade".
- Объём — обычно 200–600 слов: это пересказ сути источника для новостной ленты, а не перепечатка статьи. Копипаста запрещена, принимаются только оригинальные тексты, написанные для OpenNet.
- Разметка формы OpenNet, а не Markdown: ссылка в тексте — [[https://адрес текст ссылки]], пункт списка — строка, начинающаяся с «** », подзаголовок — строка с «++ ». Картинки не вставлять (при необходимости — просто ссылкой).
- Если при разработке проекта применялись AI-инструменты, OpenNet пишет об этом одной фразой («При разработке применяются AI-инструменты»).
Образец оформления — новость владельца о HeimdallOS: https://www.opennet.ru/opennews/art.shtml?num=66926"""


def opennet_path(d):
    """The OpenNet news text lives next to the article: <folder>/opennet.md."""
    base = d.get("ru") or d.get("en")
    return str(Path(base).parent / "opennet.md") if base else None


def lang_path(d, lang):
    return opennet_path(d) if lang == "opennet" else d.get(lang)


def digest(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:16]


def is_russian(text: str) -> bool:
    sample = text[:4000]
    letters = [c for c in sample if c.isalpha()]
    return bool(letters) and sum("а" <= c.lower() <= "я" or c in "ёЁ" for c in letters) / len(letters) > 0.3


def title_of(text: str) -> str:
    fm = re.match(r"---\n(.*?)\n---", text, re.S)
    if fm:
        m = re.search(r'^title:\s*["\']?(.*?)["\']?\s*$', fm.group(1), re.M)
        if m:
            return m.group(1)[:200]
        text = text[fm.end():]
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith(("---", "<!--", "![", ">", "|")):
            return re.sub(r"^#+\s*", "", line).strip("*_ ")[:200]
    return ""


def main_file(path: Path):
    """The article file inside a directory, or the file itself."""
    if path.is_file():
        return path if path.suffix == ".md" and path.name.upper() not in NOT_ARTICLES else None
    if not path.is_dir():
        return None
    for name in ("article.ru.md", "article.md", "index.ru.md", "index.md", "README.ru.md"):
        if (path / name).is_file():
            return path / name
    mds = [p for p in path.glob("*.md") if p.name.upper() not in NOT_ARTICLES]
    ru = [p for p in mds if p.name.endswith(".ru.md")]
    pool = ru or mds
    return max(pool, key=lambda p: p.stat().st_size) if pool else None


def pair_paths(path: Path):
    """(ru, en) paths for an article file; the missing one is where its translation should go."""
    name = path.name
    if path.parent.name == "en" and (path.parent.parent / name).exists():  # en/article.md next to article.md
        return path.parent.parent / name, path
    if (path.parent / "en" / name).exists():
        return path, path.parent / "en" / name
    text = path.read_text(errors="replace") if path.exists() else ""
    if name.endswith(".ru.md"):
        base = name[:-6]
        en = next((path.with_name(n) for n in (base + ".md", base + ".en.md") if path.with_name(n).exists()),
                  path.with_name(base + ".md"))
        return path, en
    if name.endswith(".en.md"):
        base = name[:-6]
        ru = next((path.with_name(n) for n in (base + ".ru.md", base + ".md") if path.with_name(n).exists()),
                  path.with_name(base + ".ru.md"))
        return ru, path
    base = name[:-3]
    if is_russian(text):
        return path, path.with_name(base + ".en.md")
    return path.with_name(base + ".ru.md"), path


def expand(raw: str):
    """`a.{en,ru}.md` -> [a.ru.md, a.en.md]: Russian first, the card is named by it."""
    m = re.search(r"\{([^}]+)\}", raw)
    if not m:
        return [raw]
    opts = sorted(m.group(1).split(","), key=lambda o: o != "ru")
    return [raw[:m.start()] + o + raw[m.end():] for o in opts]


def session_status(sid):
    """busy / idle / … of a Claude session running in a terminal right now, or None."""
    for p in (HOME / ".claude" / "sessions").glob("*.json"):
        try:
            info = json.JSONDecoder().raw_decode(p.read_text())[0]
        except (OSError, ValueError):
            continue
        if info.get("sessionId") == sid:
            try:
                os.kill(int(info.get("pid")), 0)
            except (OSError, TypeError, ValueError):
                continue  # an old file of the same session; a newer process may have its own
            return info.get("status") or "idle"
    return None


def recently_active(sid, seconds=180):
    for t in (HOME / ".claude" / "projects").glob(f"*/{sid}.jsonl"):
        return time.time() - t.stat().st_mtime < seconds
    return False


def named_paths(text: str, home):
    """Every place on disk a roadmap line may mean, in the order of the line."""
    for m in PATH_RE.finditer(text or ""):
        if re.search(r"материал\w*\s*[—:-]?\s*$", text[:m.start()]):
            continue  # source material for a future article, not the article itself
        for raw in expand(m.group(1).rstrip(".,:;")):
            if raw.startswith("~"):
                cands = [Path(os.path.expanduser(raw))]
            else:
                cands = ([Path(home) / raw] + [sub / raw for sub in Path(home).iterdir() if sub.is_dir()]
                         if home and Path(home).is_dir() else []) + [HOME / "projects" / raw]
            yield from cands


def find_path(text: str, home):
    if re.search(r"(текста|черновика) (ещё |пока )?нет", text or ""):
        return None
    return next((f for f in map(main_file, named_paths(text, home)) if f), None)


def find_series(text: str, home):
    """The series.json a roadmap line names, itself or by its folder, before any article."""
    for c in named_paths(text, home):
        for f in (c, c / series.FILE):
            if f.name == series.FILE and f.is_file():
                return f
        if main_file(c):
            return None
    return None


class Docs:
    def __init__(self, data_dir: Path):
        self.path = data_dir / "docs.json"
        self.task_dir = data_dir / "docs" / "tasks"
        self.backup_dir = data_dir / "docs" / "backup"
        self.versions_dir = data_dir / "docs" / "versions"
        self.lock = threading.RLock()
        self._walk, self._walk_at = [], 0
        self._named = {}  # series.json named in a roadmap -> (project, home, path, roadmap line)
        self._members = {}  # article id -> (its series, its entry there)
        self._unsaved = {}  # articles of the series that are not in the registry yet
        try:
            self.data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.data = {}

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1))
        os.replace(tmp, self.path)

    # ---------- registry ----------

    def walk(self, dash, fresh=True):
        """(project, home, folder, file names) of the folders that hold article files or a series."""
        if self._walk_at and (not fresh or time.time() - self._walk_at < 60):
            return self._walk
        out = []
        for pid, proj in list(dash.projects.items()):
            home = proj.get("home")
            if proj.get("closed") or not home or not Path(home).is_dir() or Path(home) == HOME:
                continue
            for root, dirs, files in os.walk(home):
                depth = Path(root).relative_to(home).parts
                dirs[:] = [] if len(depth) >= SCAN_DEPTH else [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
                names = [f for f in files if ARTICLE_FILE.match(f) or f == series.FILE]
                if names:
                    out.append((pid, Path(home), Path(root), names))
        self._walk, self._walk_at = out, time.time()
        return out

    def scan_files(self, dash, known):
        """Article files that sessions wrote in project folders without naming them in a roadmap:
        any article*.md changed in the last RECENT_DAYS days, one card per folder."""
        out, roadmaps = {}, {}
        for pid, home, folder, names in self.walk(dash):
            names = [n for n in names if n != series.FILE]
            if not names or folder.name == "en":
                continue  # "en" is a translation next to its Russian original
            paths = [folder / n for n in names]
            if any(str(x) in known for x in paths):
                continue
            try:
                if time.time() - max(x.stat().st_mtime for x in paths) > RECENT_DAYS * 86400:
                    continue
            except OSError:
                continue  # removed after the walk
            if pid not in roadmaps:
                try:
                    roadmaps[pid] = Path(dash.projects[pid]["backlog"]).read_text(errors="replace")
                except (OSError, KeyError, TypeError):  # no roadmap, or the project is gone
                    roadmaps[pid] = ""
            short = "~/" + str(folder.relative_to(HOME)) if folder.is_relative_to(HOME) else str(folder)
            if short in roadmaps[pid] or str(folder.relative_to(home)) in roadmaps[pid]:
                continue  # the roadmap already names this article, e.g. as published
            try:
                f = next((folder / n for n in ("article.ru.md", "article.md") if n in names), None) or \
                    max(paths, key=lambda x: x.stat().st_size)
                ru, en = pair_paths(f)
                did = digest(str(ru))
                title = title_of(f.read_text(errors="replace")) or folder.name
            except OSError:
                continue
            d = {"id": did, "project": pid, "item": None, "ru": str(ru), "en": str(en), "title": title,
                 "note": f"Найдена в папке проекта: {short}", "status_hint": None,
                 "published": {}, "comments": [], "discovered": True}
            if NOTES_FILE.search(f.name):
                d["stage"] = "idea"
            out[did] = d
        return out

    # ---------- series ----------

    def series(self, dash, fresh=False):
        """Every series with its articles. An article is found in the registry by its file, so its
        comments and stage stay with it when the file joins or leaves a series."""
        found = dict(self._named)
        for pid, home, folder, names in self.walk(dash, fresh):
            if series.FILE in names:
                key = str((folder / series.FILE).resolve())
                # a project inside another project's folder owns its own series
                if key not in found or (not found[key][3] and len(str(found[key][1])) < len(str(home))):
                    found[key] = (pid, home, folder / series.FILE, None)
        out, members, unsaved = [], {}, {}
        with self.lock:
            by_path = {d[k]: (d["id"], k) for d in self.data.values() for k in ("en", "ru") if d.get(k)} if found else {}
        for key, (pid, home, path, line) in sorted(found.items()):
            s = series.load(path, home, SITES, named=bool(line)) if path.is_file() else None
            if not s:
                continue
            s.update(id=digest(key), project=pid, path=str(path), note=line and line["text"], item=line and line["item"])
            for a in s["articles"][:]:
                file, lang = a["path"], s["lang"]
                if str(file) in by_path:
                    did, lang = by_path[str(file)]
                else:
                    pair = dict(zip(("ru", "en"), pair_paths(file)))
                    if pair[lang] != file:  # the series says which language the file is in
                        other = "en" if lang == "ru" else "ru"
                        pair = {lang: file, other: file.with_name(f"{file.stem}.{other}.md")}
                    did = digest(str(pair["ru"]))
                    unsaved.setdefault(did, {
                        "id": did, "project": pid, "item": None, "ru": str(pair["ru"]), "en": str(pair["en"]),
                        "title": a["tab"], "note": f"Статья «{a['tab']}» серии «{s['title']}»", "status_hint": None,
                        "published": {}, "comments": [], "discovered": True})
                if any(x.get("id") == did for x in s["articles"]):
                    s["errors"].append(f"«{a['tab']}»: эта статья уже есть в серии")
                    s["articles"].remove(a)
                    continue
                a.update(id=did, lang=lang, path=str(file))
                members.setdefault(did, (s, a))
            out.append(s)
        self._members, self._unsaved = members, unsaved
        return out

    def series_view(self, dash, s):
        """What the card and the editor tabs show about a series."""
        proj = dash.projects.get(s["project"])
        arts = []
        for a in s["articles"]:
            d = self.data.get(a["id"]) or self._unsaved.get(a["id"])
            if d:
                arts.append({"id": a["id"], "tab": a["tab"], "lang": a["lang"], "exists": Path(a["path"]).is_file(),
                             "stage": self.stage(dash, d)})
        return {**{k: s[k] for k in ("id", "project", "title", "lang", "sites", "path", "note", "item", "errors")},
                "project_title": proj["title"] if proj else s["project"], "articles": arts}

    def find_series(self, dash, sid):
        return next((s for s in self.series(dash) if s["id"] == sid), None)

    def series_of(self, dash, did):
        """The series card for the editor of one article, or None."""
        self.series(dash)
        m = self._members.get(did)
        return self.series_view(dash, m[0]) if m else None

    def hide_series(self, dash, s, hidden):
        """A series is off the panel when every article of it is."""
        for a in s["articles"]:
            self.update(dash, a["id"], lambda d: d.__setitem__("hidden", True) if hidden else d.pop("hidden", None))

    def sort_lines(self, dash, lines):
        """Roadmap lines about articles -> (about single articles, about a series: its id -> the line,
        about one article of a series: [(series id, line)])."""
        shown = self.series(dash)
        single, named, tabs = [], {}, []
        files = {a["path"]: s["id"] for s in shown for a in s["articles"]}
        for line in lines:
            home = (dash.projects.get(line["project"]) or {}).get("home")
            f = find_series(line["text"], home)
            sid = digest(str(f.resolve())) if f else None
            if f and (sid in {s["id"] for s in shown} or home and series.inside(f, Path(home))):
                named.setdefault(sid, dict(line, series_file=f))
                continue
            tab = self.series_article(line["text"], home, files) if files else None
            if tab:
                tabs.append((tab, line))
            else:
                single.append(line)
        return single, named, tabs

    @staticmethod
    def series_article(text, home, files):
        """The id of the series whose article a roadmap line names by its file or folder, or None."""
        for c in named_paths(text, home):
            f = main_file(c)
            if f or str(c) in files:
                return files.get(str(f or c))
            sid = next((sid for path, sid in files.items() if Path(path).parent == c), None)
            if sid:
                return sid  # the folder of an article that is not written yet
        return None

    def roadmap(self, dash):
        """(lines about single articles, items of the lines that a series card stands for)."""
        lines = dash.articles()
        _, named, _ = self.sort_lines(dash, lines)
        self._named = {}
        for line in named.values():
            home, f = (dash.projects.get(line["project"]) or {}).get("home"), line["series_file"]
            if home and series.inside(f, Path(home)):
                self._named[str(f.resolve())] = (line["project"], Path(home), f, line)
        single, named, tabs = self.sort_lines(dash, lines)  # now with the series only the roadmap knows
        return single, {f"{x['project']}:{x['item']}" for x in [*named.values(), *(line for _, line in tabs)]}

    def without_tabs(self, dash, lines):
        """Roadmap lines for the project page: a series that has its own line stands for its articles."""
        _, named, tabs = self.sort_lines(dash, lines)
        drop = [line for sid, line in tabs if sid in named]
        return [x for x in lines if x not in drop]

    def listing(self, dash):
        """Everything the articles page shows: articles, series and what was taken off the panel."""
        every = self.all(dash)
        shown = self.series(dash)
        gone = [s for s in shown if s["articles"] and all(every.get(a["id"], {}).get("hidden") for a in s["articles"])]
        shown = [s for s in shown if s not in gone]
        in_shown = {a["id"] for s in shown for a in s["articles"]}
        in_gone = {a["id"] for s in gone for a in s["articles"]} - in_shown
        items = [self.summary(dash, d) for k, d in every.items() if k in in_shown or not d.get("hidden")]
        items.sort(key=lambda d: -(d["mtime"] or 0))
        hidden = [{"id": s["id"], "title": s["title"], "project": s["project"], "series": True} for s in gone] + \
            [{"id": d["id"], "title": d.get("title") or "без названия", "project": d.get("project")}
             for k, d in every.items() if d.get("hidden") and k not in in_shown | in_gone]
        return {"docs": items, "series": [self.series_view(dash, s) for s in shown], "hidden": hidden}

    def discover(self, dash, lines=None):
        """Articles named in the roadmaps that are not registered yet."""
        if lines is None:
            lines, _ = self.roadmap(dash)
        every = [*self.data.values(), *self._unsaved.values()]
        known = {d.get("ru") for d in every} | {d.get("en") for d in every}
        known_items = {d.get("item") for d in self.data.values()}
        out = {}
        for a in lines:
            proj = dash.projects.get(a["project"])
            f = find_path(a["text"], proj.get("home") if proj else None)
            ru = en = None
            if f:
                r, e = pair_paths(f)
                ru, en = str(r), str(e)
                if ru in known or en in known:
                    continue
            key = f"{a['project']}:{a['item']}"
            if key in known_items:
                if ru:
                    self.attach_file(key, ru, en)
                continue
            did = digest(ru or key)
            m = re.search(r"«([^»]+)»", a["text"])
            out[did] = {"id": did, "project": a["project"], "item": key, "ru": ru, "en": en,
                        "title": (m.group(1) if m else a["text"].split(" — ")[0])[:200], "note": a["text"],
                        "status_hint": a["status"], "published": {}, "comments": [], "discovered": True}
        known |= {d.get("ru") for d in out.values()} | {d.get("en") for d in out.values()}
        for k, v in self.scan_files(dash, known).items():
            out.setdefault(k, v)
        return out

    def attach_file(self, item, ru, en):
        """A registered article that had no file yet gets the one its roadmap line now names."""
        with self.lock:
            for d in self.data.values():
                if d.get("item") == item and not any(d.get(k) and Path(d[k]).is_file() for k in ("ru", "en")):
                    d["ru"], d["en"] = ru, en
                    self.save()

    def all(self, dash):
        self.series(dash, fresh=True)
        lines, taken = self.roadmap(dash)
        with self.lock:
            items = {k: dict(v) for k, v in self.data.items()}
        # A card opened when its roadmap line had no files yet gives way to the series card.
        items = {k: v for k, v in items.items() if k in self._members or v.get("item") not in taken
                 or any(v.get(x) and Path(v[x]).is_file() for x in ("ru", "en"))}
        for k, v in {**self._unsaved, **self.discover(dash, lines)}.items():
            items.setdefault(k, v)
        return items

    def get(self, dash, did, register=False):
        self.series(dash)
        with self.lock:
            if did in self.data:
                return self.data[did]
        d = self._unsaved.get(did) or self.discover(dash).get(did)
        if d and register:
            d = dict(d, discovered=False, added=time.time())
            with self.lock:
                self.data[did] = d
                self.save()
        return d

    def add(self, dash, project, path, title="", item=None):
        path = Path(os.path.normpath(os.path.expanduser(path.strip())))
        f = next((x for x in (path, path / series.FILE) if x.name == series.FILE and x.is_file()), None)
        if f:
            self._walk_at = 0
            sid = digest(str(f.resolve()))
            if self.find_series(dash, sid):
                return {"ok": True, "id": sid}
            return {"ok": False, "error": "серия должна лежать в папке проекта"}
        f = main_file(path)
        if not f:
            return {"ok": False, "error": "файл статьи не найден"}
        member = next((a["id"] for s in self.series(dash) for a in s["articles"] if a["path"] == str(f)), None)
        if member:
            return {"ok": True, "id": member}
        ru, en = pair_paths(f)
        did = digest(str(ru))
        with self.lock:
            if did not in self.data:
                self.data[did] = {"id": did, "project": project, "ru": str(ru), "en": str(en), "title": title,
                                  "item": item, "published": {}, "comments": [], "added": time.time()}
                self.save()
        return {"ok": True, "id": did}

    def update(self, dash, did, fn):
        d = self.get(dash, did, register=True)
        if not d:
            return None
        with self.lock:
            fn(self.data[did])
            self.save()
            return self.data[did]

    # ---------- files ----------

    @staticmethod
    def read(path):
        if not path:
            return None
        p = Path(path)
        if not p.is_file():
            return None
        text = p.read_text(errors="replace")
        return {"text": text, "hash": digest(text), "mtime": p.stat().st_mtime}

    # ---------- versions and merging ----------
    # The editor saves against the version it loaded (its base). When a session
    # has changed the file meanwhile, the editor's text and the file on disk are
    # merged three ways against that base, so neither side's edits are lost.

    def remember(self, did, lang, text):
        """Keep a text by its hash, so a later save based on it can be merged."""
        vdir = self.versions_dir / did
        vdir.mkdir(parents=True, exist_ok=True)
        f = vdir / f"{lang}-{digest(text)}.md"
        if not f.exists():
            f.write_text(text)
            for old in sorted(vdir.glob(f"{lang}-*.md"), key=lambda x: x.stat().st_mtime)[:-60]:
                old.unlink()

    def version(self, did, lang, h):
        f = self.versions_dir / did / f"{lang}-{h}.md"
        return f.read_text() if h and f.is_file() else None

    @staticmethod
    def merge3(mine, base, theirs):
        """Three-way merge of lines. Where both sides changed the same lines,
        the editor's text (mine) wins: the person editing has the last word."""
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name, text in (("mine", mine), ("base", base), ("theirs", theirs)):
                f = Path(tmp) / name
                f.write_text(text)
                paths.append(str(f))
            r = subprocess.run(["git", "merge-file", "-p", "--ours", *paths], capture_output=True, text=True)
            if r.returncode < 0 or r.returncode > 127:
                return None
            return r.stdout

    def write(self, dash, did, lang, text, base, force=False):
        d = self.get(dash, did, register=True)
        if not d or not lang_path(d, lang):
            return {"ok": False, "error": "у статьи нет файла для этого языка"}
        p = Path(lang_path(d, lang))
        cur = self.read(p)
        mine = text
        if cur and cur["hash"] != base:
            old = self.version(did, lang, base)
            merged = self.merge3(text, old, cur["text"]) if old is not None else None
            if merged is not None:
                text = merged
            elif not force:
                return {"ok": False, "conflict": True, "error": "файл изменился на диске", "hash": cur["hash"]}
        if cur:
            bdir = self.backup_dir / did
            bdir.mkdir(parents=True, exist_ok=True)
            last = max((b.stat().st_mtime for b in bdir.glob(f"{lang}-*.md")), default=0)
            if time.time() - last > 600:
                shutil.copy2(p, bdir / f"{lang}-{int(time.time())}.md")
                for old in sorted(bdir.glob(f"{lang}-*.md"))[:-30]:
                    old.unlink()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".dash-tmp")
        tmp.write_text(text)
        os.replace(tmp, p)
        self.remember(did, lang, mine)
        self.remember(did, lang, text)
        with self.lock:
            self.data[did]["edited"] = time.time()
            self.save()
        # The editor's own text is the base of its next save. When the file got
        # more than that text, the next poll loads the merged file into the editor.
        return {"ok": True, "hash": digest(mine), "merged": text != mine}

    def file_path(self, dash, did, lang, rel):
        """An image or other file next to the article, never outside its project."""
        d = self.get(dash, did)
        if not d or not lang_path(d, lang):
            return None
        base = Path(lang_path(d, lang)).parent
        p = (base / rel).resolve()
        proj = dash.projects.get(d["project"])
        roots = [base.resolve()] + ([Path(proj["home"]).resolve()] if proj and proj.get("home") else [])
        return p if p.is_file() and any(str(p).startswith(str(r) + os.sep) for r in roots) else None

    # ---------- state ----------

    def job_running(self, dash, d):
        job = d.get("job")
        if not job:
            return False
        if job.get("released"):
            return False
        # A translation is done once its file appeared after the task was sent: the session
        # that took it may stay busy with other work for hours and must not lock the article.
        kind = job.get("kind", "")
        if kind.startswith("translate-"):
            p = lang_path(d, kind.split("-", 1)[1])
            if p and Path(p).is_file() and Path(p).stat().st_mtime > job.get("at", 0):
                return False
        # A comments job is over once the session has answered every comment it was given,
        # even if that session stays busy with other work.
        ids = set(job.get("comments") or [])
        if job.get("kind") == "comments" and ids and all(
                c.get("status") == "done" for c in d.get("comments", []) if c.get("id") in ids):
            return False
        sid = job.get("sid")
        if dash.runner.busy(sid):
            return True
        if session_status(sid) == "busy":  # read fresh: the panel's own list is up to 90 s old
            return True
        return time.time() - job.get("at", 0) < 45  # the session has not picked the task up yet

    def settle(self, dash, d):
        """Close a finished job. Comments stay "sent" until the session answers through /resolve:
        the end of a turn alone does not say the edits were made."""
        if d.get("job") and not d.get("discovered") and not self.job_running(dash, d):
            with self.lock:
                cur = self.data.get(d["id"])
                if cur and cur.get("job"):
                    cur["last_job"] = dict(cur["job"], done_at=time.time())
                    cur["job"] = None
                    self.save()
                    d.update(cur)

    def stage(self, dash, d):
        if self.job_running(dash, d):
            return "agent"
        if d.get("published"):
            return "published"
        if d.get("stage"):
            return d["stage"]
        ru, en = d.get("ru"), d.get("en")
        if not (ru and Path(ru).is_file()) and not (en and Path(en).is_file()):
            return "ready" if d.get("status_hint") == "ready" else "idea"
        if d.get("status_hint") == "ready":
            return "ready"
        if d.get("status_hint") == "planned" and NOTES_FILE.search(Path(ru or en).name):
            return "idea"  # only notes for an article that is not written yet
        if d.get("comments") or d.get("edited"):
            return "review"
        return "draft"

    def summary(self, dash, d, with_text=False):
        self.settle(dash, d)
        proj = dash.projects.get(d["project"])
        out = {k: d.get(k) for k in ("id", "project", "item", "published", "note", "job", "last_job", "retake_en", "discovered", "canonical")}
        out["project_title"] = proj["title"] if proj else d["project"]
        out["stage"] = self.stage(dash, d)
        out["comments"] = d.get("comments", [])
        for lang in LANGS:
            f = self.read(lang_path(d, lang))
            info = {"path": lang_path(d, lang), "exists": bool(f)}
            if f:
                info.update(hash=f["hash"], mtime=f["mtime"])
                if with_text:
                    info["text"] = f["text"]
                    self.remember(d["id"], lang, f["text"])
                info["title"] = title_of(f["text"])
            out[lang] = info
        out["title"] = out["ru"].get("title") or d.get("title") or out["en"].get("title") or "Без названия"
        if d["id"] in self._members:
            s, a = self._members[d["id"]]
            out["series"] = s["id"]
            out["title"] = out[a["lang"]].get("title") or a["tab"]
        out["mtime"] = max(out["ru"].get("mtime") or 0, out["en"].get("mtime") or 0) or d.get("added") or 0
        return out

    # ---------- comments ----------

    def comment(self, dash, did, lang, quote, before, text):
        c = {"id": uuid.uuid4().hex[:8], "lang": lang, "quote": quote[:2000], "before": before[-80:],
             "text": text.strip()[:4000], "status": "open", "at": time.time()}
        return self.update(dash, did, lambda d: d.setdefault("comments", []).append(c))

    def comment_delete(self, dash, did, cid):
        return self.update(dash, did, lambda d: d.__setitem__("comments", [c for c in d.get("comments", []) if c["id"] != cid]))

    def resolve(self, dash, did, ids, note):
        def fn(d):
            for c in d.get("comments", []):
                if not ids or c["id"] in ids:
                    if c["status"] in ("open", "sent"):
                        c["status"] = "done"
                    if note:
                        c["reply"] = note[:2000]
        return self.update(dash, did, fn)

    # ---------- tasks for the project's Claude ----------

    def header(self, d, title):
        lines = [f"# Задание из редактора статей панели проектов", "",
                 f"Статья: «{title}». Проект: {d['project']}.",
                 f"Русская версия: {d.get('ru') or 'нет'}" + ("" if d.get("ru") and Path(d["ru"]).is_file() else " (файла пока нет)"),
                 f"Английская версия: {d.get('en') or 'нет'}" + ("" if d.get("en") and Path(d["en"]).is_file() else " (файла пока нет)"),
                 *self.series_note(d), "",
                 "Владелец правит текст прямо в панели, поэтому работай с текущей версией файла на диске и не откатывай его правки. "
                 "Тексты пиши по правилам «Тексты для людей» из ~/.claude/CLAUDE.md.", ""]
        return lines

    def series_note(self, d):
        if d["id"] not in self._members:
            return []
        s, a = self._members[d["id"]]
        return [f"Это статья «{a['tab']}» из серии «{s['title']}» ({s['path']}), её файл — {a['path']}. "
                "Остальные статьи серии не меняй."]

    def footer(self, did, extra=""):
        return ["", "Когда закончишь, коротко ответь, что сделано." + extra,
                f"Панель API: {API}, каждый POST-запрос — с заголовком `X-Dashboard: 1`."]

    def send_task(self, dash, did, kind, lines, comment_ids=()):
        d = self.get(dash, did, register=True)
        if not d:
            return {"ok": False, "error": "статья не найдена"}
        if self.job_running(dash, d):
            return {"ok": False, "error": "нейросеть ещё работает над прошлым заданием по этой статье"}
        self.task_dir.mkdir(parents=True, exist_ok=True)
        path = self.task_dir / f"{did}-{kind}-{int(time.time())}.md"
        path.write_text("\n".join(lines) + "\n")
        sid = self.author_session(dash, d)
        if getattr(dash, "terminal", None) == "tmux":
            pass  # the project's terminal takes the task: dash.terminal_send picks or starts the session
        elif sid:
            if session_status(sid) is None and recently_active(sid):
                return {"ok": False, "error": "сессия, в которой писалась статья, сейчас работает не в терминале. "
                                              "Дождитесь, пока она закончит, и отправьте снова"}
        else:
            card = dash.build(d["project"], full=True)
            live = [s for s in card["live_sessions"] if s.get("tty")]
            sid = (sorted(live, key=lambda s: s.get("status") == "busy")[0]["id"] if live else card.get("chat_session"))
        msg = f"Задание из редактора статей панели: прочитай файл {path} и выполни его."
        res = dash.chat_send(d["project"], sid, msg)
        if not res.get("ok"):
            return res
        job = {"kind": kind, "sid": res["session"], "via": res.get("via"), "at": time.time(), "task": str(path),
               "comments": list(comment_ids), "tmux": res.get("tmux"), "url": res.get("url")}

        def fn(x):
            x["job"] = job
            for c in x.get("comments", []):
                if c["id"] in comment_ids:
                    c["status"] = "sent"
        self.update(dash, did, fn)
        return {"ok": True, "via": res.get("via"), "session": res["session"], "tmux": res.get("tmux"), "url": res.get("url")}

    def author_session(self, dash, d):
        """The Claude session that last wrote one of the article's files: it knows the article best."""
        files = [f for f in (d.get("ru"), d.get("en")) if f]
        best = (0, None)
        for t in (HOME / ".claude" / "projects").glob("*/*.jsonl"):
            try:
                mtime = t.stat().st_mtime
            except OSError:
                continue
            if mtime <= best[0]:
                continue
            try:
                with t.open("rb") as fh:
                    for line in fh:
                        if b'"tool_use"' in line and (b'"Edit"' in line or b'"Write"' in line) and \
                                any(f'"file_path":"{f}"'.encode() in line for f in files):
                            best = (mtime, t.stem)
                            break
            except OSError:
                continue
        return best[1]

    def send_comments(self, dash, did, title):
        d = self.get(dash, did, register=True)
        open_c = [c for c in d.get("comments", []) if c["status"] == "open"]
        if not open_c:
            return {"ok": False, "error": "новых комментариев нет"}
        lines = self.header(d, title)
        lines += ["Владелец оставил комментарии к фрагментам текста. Внеси правки по каждому прямо в файл. "
                  "Если правка касается смысла, поправь и вторую языковую версию, если она есть.", ""]
        for n, c in enumerate(open_c, 1):
            lang = {"ru": "русская версия", "en": "английская версия"}.get(c["lang"], "новость для OpenNet, " + str(opennet_path(d)))
            lines += [f"{n}. [{c['id']}, {lang}] Фрагмент: «{c['quote']}»", f"   Комментарий: {c['text']}", ""]
        lines += self.footer(did, f" Если по какому-то комментарию нужно что-то сказать владельцу, запиши ответ в панель: "
                             f"`curl -s -X POST {API}/api/doc/{did}/resolve -H 'X-Dashboard: 1' -d '{{\"ids\":[\"<id>\"],\"note\":\"…\"}}'`.")
        return self.send_task(dash, did, "comments", lines, [c["id"] for c in open_c])

    def send_translate(self, dash, did, title, to, retake):
        d = self.get(dash, did, register=True)
        src, dst = ("ru", "en") if to == "en" else ("en", "ru")
        if not d.get(src) or not Path(d[src]).is_file():
            return {"ok": False, "error": "нечего переводить: исходного файла нет"}
        self.update(dash, did, lambda x: x.__setitem__("retake_en" if to == "en" else "retake_ru", bool(retake)))
        target = d[dst]
        lang = "английский" if to == "en" else "русский"
        lines = self.header(d, title)
        lines += [f"Переведи статью на {lang} и сохрани перевод в {target}.",
                  "Перевод должен читаться как текст, написанный на этом языке: без подстрочника и калек, "
                  "с той же структурой разделов и теми же ссылками." +
                  (" Английский текст — по правилам английских текстов владельца." if to == "en" else ""), ""]
        if retake:
            img = Path(target).parent / ("img-en" if to == "en" else "img-ru")
            lines += [f"Картинки нужно переснять для этой версии: скриншоты и GIF с интерфейсом и текстом на языке перевода. "
                      f"Снимай на стенде по правилам из ~/.claude/CLAUDE.md, сохраняй в {img} с теми же номерами имён "
                      f"и ссылайся на них из перевода. То, что переснять нельзя, оставь из исходной версии."]
        else:
            lines += ["Картинки оставь те же, что в исходной версии."]
        lines += self.footer(did)
        return self.send_task(dash, did, "translate-" + to, lines)

    def send_opennet(self, dash, did, title):
        d = self.get(dash, did, register=True)
        src = next((d[k] for k in ("ru", "en") if d.get(k) and Path(d[k]).is_file()), None)
        if not src:
            return {"ok": False, "error": "не из чего собирать новость: у статьи нет текста"}
        target = opennet_path(d)
        links = "; ".join(f"{SITES.get(k, k)}: {v}" for k, v in (d.get("published") or {}).items() if k != "opennet")
        lines = self.header(d, title)
        lines += [f"Собери из статьи новость для OpenNet и сохрани её в {target}.", "",
                  "Формат файла: первая строка — заголовок новости; вторая — «Источник: <адрес>»; дальше пустая строка и "
                  "текст новости в разметке формы OpenNet. Этот файл владелец правит в панели, а публикатор переносит "
                  "в форму как есть: заголовок — в поле «Название», текст — в «Текст», адрес источника — в «Ссылка».",
                  "Источник — страница релиза, анонс на сайте проекта или репозиторий, а не статья на Хабре: новость "
                  "выходит на OpenNet раньше неё." + (f" Статья уже опубликована: {links}." if links else "") +
                  " Если подходящего адреса нет, оставь во второй строке «Источник: (появится после публикации)».", "",
                  OPENNET_RULES, "",
                  "Новость пиши сам, своими словами, по фактам статьи: не сокращай и не пересказывай статью абзац за абзацем."]
        lines += self.footer(did)
        return self.send_task(dash, did, "opennet", lines)

    def send_draft(self, dash, did, title, wishes):
        d = self.get(dash, did, register=True)
        proj = dash.projects.get(d["project"])
        _, tab = self._members.get(did, (None, None))
        target = tab["path"] if tab else d.get("ru")
        if not target:
            slug = re.sub(r"[^a-z0-9]+", "-", digest(title)).strip("-")
            home = Path(proj["home"]) if proj and proj.get("home") else HOME / "projects" / d["project"]
            target = str(home / "articles" / f"{slug}" / "article.ru.md")
            self.update(dash, did, lambda x: (x.__setitem__("ru", target), x.__setitem__("en", target.replace(".ru.md", ".md"))))
        lines = self.header(self.get(dash, did), title)
        lang = {"en": " на английском", "ru": " на русском"}[tab["lang"]] if tab else ""
        lines += [f"Напиши черновик статьи{lang} и сохрани его в {target} (картинки — в папку img/ рядом, реальные скриншоты и GIF со стенда).",
                  f"Что о статье сказано в роадмапе: {d.get('note') or title}"]
        if wishes.strip():
            lines += ["", f"Пожелания владельца: {wishes.strip()}"]
        lines += self.footer(did)
        return self.send_task(dash, did, "draft", lines)

    EN_SITES = ("aenix", "cozystack", "medium", "devto", "linkedin", "other")

    def send_publish(self, dash, did, title, sites, canonical, note):
        """One task for every ticked site, in an order that lets the canonical URL exist first."""
        d = self.get(dash, did, register=True)
        sites = [x for x in SITES if x in sites]
        if not sites:
            return {"ok": False, "error": "отметьте хотя бы одну площадку"}
        en_sites = [x for x in sites if x in self.EN_SITES]
        if canonical and canonical not in en_sites and not (d.get("published") or {}).get(canonical):
            return {"ok": False, "error": "каноническая площадка должна быть среди отмеченных или уже опубликована"}
        self.update(dash, did, lambda x: x.__setitem__("canonical", canonical or None))
        rec = lambda site: (f"`curl -s -X POST {API}/api/doc/{did}/published -H 'X-Dashboard: 1' "
                            f"-d '{{\"site\":\"{site}\",\"url\":\"<ссылка>\"}}'`")
        how = {
            "habr": "Хабр — русская версия, в аккаунте владельца через Claude in Chrome. Разметка Хабра: первая строка — "
                    "заголовок без #, разделы #, подразделы ##, без ###; картинки PNG, JPG или GIF до 5 МБ. Сначала выгрузка "
                    "в ~/Downloads/<короткое-имя>-habr/ (article.md и img/ 01…NN по порядку появления). Если статья про "
                    "Cozystack или Ænix — в блоге компании Ænix. Заполни текст и картинки и дойди до экрана, где выбирают "
                    "хабы и теги; хабы не заполняй и дальше не нажимай — дальше владелец сам. На этом шаге запиши в панель "
                    f"адрес черновика: {rec('habr')}.",
            "medium": "Medium — английская версия, в аккаунте владельца через Claude in Chrome, с картинками.",
            "devto": "dev.to — английская версия, через Claude in Chrome (или API, если есть DEVTO_API_KEY), с обложкой и тегами.",
            "linkedin": "LinkedIn — английская версия как статья LinkedIn (не пост), через Claude in Chrome, с картинками.",
            "aenix": "Блог aenix.io — по правилам ~/projects/aenix-site/aenix.io/CLAUDE.md: EN и DE, автор Тимур, "
                     "PR в aenix-io/aenix.io, мерж после зелёного CI; адрес — страница поста после деплоя.",
            "cozystack": "Блог cozystack.io — по правилам раздела «Блог cozystack.io» в ~/.claude/CLAUDE.md (английская "
                         "версия, ветка blog/<slug>, page bundle). Это чужой репозиторий: текст PR покажи владельцу и создай "
                         "PR только после его одобрения; адрес появится после мержа мейнтейнерами.",
            "opennet": f"OpenNet — русская новость из файла {opennet_path(d)} (вкладка «OpenNet» в редакторе; если файла "
                       "нет, сначала собери его по правилам ниже). Публикуй её до Хабра и не жди его. Источник — "
                       "страница релиза, анонс на сайте проекта, репозиторий или уже вышедшая публикация, но не статья на "
                       "Хабре; если в строке «Источник:» стоит заглушка, подставь такой адрес. Открой через Claude in Chrome форму " + OPENNET_FORM + " и заполни: "
                       "«Название» — первая строка файла, «Текст» — всё после строки «Источник:», «Ссылка» — адрес источника, "
                       "«Автор новости» — tym83, «Email» оставь пустым. Код с картинки и кнопку «Добавить» оставь владельцу: "
                       "форма защищена капчей. Новость появится в ленте после проверки редакцией; когда она появится, запиши "
                       f"её адрес: {rec('opennet')}.\n\n" + OPENNET_RULES,
            "other": "Другой ресурс — так, как просит владелец: " + (note.strip() or "(владелец не написал куда)"),
        }
        lines = self.header(d, title)
        lines += ["Владелец отметил площадки в панели и нажал «Опубликовать отмеченные»: это его одобрение текста, "
                  "публикуй без дополнительного согласования. Площадки:", ""]
        order = ([canonical] if canonical and not (d.get("published") or {}).get(canonical) else []) + \
            (["opennet"] if "opennet" in sites else []) + [x for x in sites if x not in (canonical, "opennet")]
        for n, site in enumerate(order, 1):
            lines.append(f"{n}. {how[site]}")
        lines.append("")
        done_url = (d.get("published") or {}).get(canonical) if canonical else None
        if canonical and done_url:
            others = [SITES[x] for x in en_sites if x != canonical]
            lines += [f"Канонический адрес английской версии уже есть: {done_url} ({SITES[canonical]}). "
                      "Заново там не публикуй, используй этот адрес."]
        elif canonical:
            others = [SITES[x] for x in en_sites if x != canonical]
            lines += [f"Канонический адрес английской версии — {SITES[canonical]}. Опубликуй её первой и запиши адрес "
                      f"в панель: {rec(canonical)}."]
            if others:
                lines += [f"Остальные английские площадки ({', '.join(others)}) публикуй только после того, как канонический "
                          "адрес появился, и везде указывай его как канонический: на Medium — импорт или «Originally published at», "
                          "на dev.to — canonical_url, в статье LinkedIn и на других площадках — строка «Originally published at <адрес>» "
                          "в начале. Если канонический адрес пока не появился (например, PR ждёт мейнтейнеров), остальные "
                          "английские площадки не публикуй и напиши владельцу, что ждёшь."]
        if "habr" in sites:
            lines += ["Хабр от канонического адреса не зависит: это русская версия, её можно готовить сразу."]
        if "opennet" in sites:
            lines += ["OpenNet всегда публикуй до Хабра: сначала заполни форму OpenNet, потом готовь Хабр."]
        lines += ["", "После каждой публикации запиши её адрес в панель той же командой с кодом площадки "
                      f"({', '.join(order)}) и отметь публикацию в разделе «Статьи» роадмапа проекта."]
        if did in self._members:
            lines += ["Строку серии в роадмапе отмечай сделанной, только когда опубликованы все её статьи."]
        if not order:
            return {"ok": False, "error": "отмеченные площадки уже опубликованы"}
        if note.strip() and "other" not in sites:
            lines += ["", f"Дополнительно от владельца: {note.strip()}"]
        lines += self.footer(did)
        return self.send_task(dash, did, "publish", lines)

    def send_announce(self, dash, did, title, note):
        d = self.get(dash, did, register=True)
        links = "; ".join(f"{SITES.get(k, k)}: {v}" for k, v in (d.get("published") or {}).items()) or "ссылок пока нет"
        lines = self.header(d, title)
        lines += ["Подготовь анонс статьи для соцсетей: пост для Telegram по правилам площадки из ~/.claude/CLAUDE.md "
                  "(файл ~/Downloads/post-N-<короткое-имя>.txt), пост для LinkedIn на английском и короткий пост для X.",
                  f"Ссылки на публикации: {links}."]
        if note.strip():
            lines += [f"Пожелания владельца к анонсу: {note.strip()}"]
        lines += ["Анонсы только подготовь и покажи в ответе, сам не публикуй."] + self.footer(did)
        return self.send_task(dash, did, "announce", lines)
