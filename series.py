"""Article series: one card on the articles page, one editor tab per article.

A series is described by a series.json inside a project folder:
{"title": "…", "lang": "en", "sites": ["medium"], "articles": [{"tab": "…", "path": "one/article.md"}]}
Paths are relative to the file. Every article stays an ordinary article of the
panel (docs.py); this module only reads and checks the description.
"""
import json
import os
from pathlib import Path

FILE = "series.json"


def inside(path: Path, home: Path) -> bool:
    """The path, with every symlink followed, stays in the project folder."""
    return path.resolve().is_relative_to(home.resolve())


def load(path: Path, home: Path, sites, named=False):
    """The description with every problem collected in "errors", or None when the file is not
    about articles (other tools may keep a series.json too) and no roadmap line names it."""
    out = {"title": path.parent.name, "lang": "ru", "sites": [], "articles": [], "errors": []}
    fail = out["errors"].append
    try:
        if not inside(path, home):
            fail(f"{FILE} ведёт за пределы папки проекта")
            return out
        text = path.read_text(encoding="utf-8")
        if '"articles"' not in text and not named:
            return None
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        fail(f"{FILE} не читается: ошибка JSON в строке {exc.lineno}")
        return out
    except (OSError, ValueError, RuntimeError):  # RuntimeError: a symlink loop or endless nesting
        fail(f"{FILE} не читается")
        return out
    if not isinstance(raw, dict):
        fail(f"в {FILE} должен быть объект с полями title и articles")
        return out
    if isinstance(raw.get("title"), str) and raw["title"].strip():
        out["title"] = raw["title"].strip()[:200]
    else:
        fail("нет названия серии (title)")
    if raw.get("lang", "ru") in ("ru", "en"):
        out["lang"] = raw.get("lang", "ru")
    else:
        fail("язык серии (lang) — ru или en")
    wanted = raw.get("sites", [])
    if not isinstance(wanted, list):
        fail("площадки (sites) задаются списком")
        wanted = []
    for site in wanted:
        if isinstance(site, str) and site in sites:
            if site not in out["sites"]:
                out["sites"].append(site)
        else:
            fail(f"неизвестная площадка: {str(site)[:60]}")
    items = raw.get("articles")
    if not isinstance(items, list) or not items:
        fail("нет списка статей (articles)")
        return out
    seen = set()
    for n, item in enumerate(items, 1):
        tab, rel = (item.get("tab"), item.get("path")) if isinstance(item, dict) else (None, None)
        if not (isinstance(tab, str) and tab.strip() and isinstance(rel, str) and rel.strip()):
            fail(f"у статьи {n} нет tab или path")
            continue
        tab = tab.strip()[:80]
        try:
            file = Path(os.path.normpath(path.parent / rel.strip()))
            ok = inside(file, home)
            exists = file.exists()  # also refuses names the file system cannot hold
        except (OSError, ValueError, RuntimeError):
            fail(f"«{tab}»: неверный путь")
            continue
        if not ok:
            fail(f"«{tab}»: путь ведёт за пределы папки проекта")
        elif file.suffix != ".md" or (exists and not file.is_file()):
            fail(f"«{tab}»: нужен путь к файлу .md")
        elif str(file) in seen:
            fail(f"«{tab}»: эта статья уже есть в серии")
        else:
            seen.add(str(file))
            out["articles"].append({"tab": tab, "path": file})
    return out
