"""Curated project roadmap: BACKLOG.md in the project's home folder.

Format: "# Роадмап: <title>", an intro paragraph, then "## <section>" blocks of
"- [ ] item" / "- [x] YYYY-MM-DD — item" lines. The panel reads it and writes
checkmarks and new items back, so sessions and the panel share one file.
"""
import hashlib
import re
import threading
from pathlib import Path

SECTIONS = (
    ("дальше", "next"),
    ("ждёт", "waiting"),
    ("ждет", "waiting"),
    ("стать", "articles"),
    ("курс", "courses"),
    ("позже", "later"),
    ("сделано", "done"),
)
ITEM_RE = re.compile(r"^(\s*[-*]\s+\[)( |x|X)(\]\s+)(.*\S)\s*$")
DATED_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s+[—–-]\s+(.*)$")
_lock = threading.Lock()


def section_kind(title: str) -> str:
    low = title.lower()
    for key, kind in SECTIONS:
        if key in low:
            return kind
    return "other"


def item_id(text: str) -> str:
    return hashlib.sha1(re.sub(r"\s+", " ", text.strip()).encode()).hexdigest()[:12]


def parse(path: Path):
    lines = path.read_text(errors="replace").splitlines()
    title, intro, items, section, sub = None, [], [], None, None
    for no, line in enumerate(lines):
        if line.startswith("# ") and title is None:
            title = re.sub(r"^Роадмап:\s*", "", line[2:].strip())
            continue
        subheading = re.match(r"###\s+(.*)", line)
        if subheading and section:
            sub = subheading.group(1).strip()
            continue
        heading = re.match(r"##\s+(.*)", line)
        if heading:
            section, sub = (heading.group(1).strip(), section_kind(heading.group(1))), None
            continue
        m = ITEM_RE.match(line)
        if m and section:
            raw = m.group(4)
            text, date = raw, None
            dated = DATED_RE.match(raw)
            if dated:
                date, text = dated.group(1), dated.group(2)
            items.append({"id": item_id(raw), "text": text, "date": date, "done": m.group(2).lower() == "x",
                          "section": f"{section[0]} · {sub}" if sub else section[0], "kind": section[1],
                          "part": sub, "line": no})
        elif section is None and title and line.strip():
            intro.append(line.strip())
    return {"title": title, "intro": " ".join(intro), "items": items}


def _rewrite(path: Path, fn):
    with _lock:
        lines = path.read_text().splitlines()
        lines = fn(lines)
        path.write_text("\n".join(lines) + "\n")


def toggle(path: Path, wanted: str, done: bool) -> bool:
    found = []

    def apply(lines):
        for i, line in enumerate(lines):
            m = ITEM_RE.match(line)
            if m and item_id(m.group(4)) == wanted:
                lines[i] = f"{m.group(1)}{'x' if done else ' '}{m.group(3)}{m.group(4)}"
                found.append(i)
                break
        return lines
    _rewrite(path, apply)
    return bool(found)


def add(path: Path, text: str):
    text = re.sub(r"\s+", " ", text).strip()

    def apply(lines):
        start = next((i for i, l in enumerate(lines) if re.match(r"##\s+.*дальше", l, re.I)), None)
        if start is None:
            first = next((i for i, l in enumerate(lines) if l.startswith("## ")), len(lines))
            return lines[:first] + ["## Дальше", "", f"- [ ] {text}", ""] + lines[first:]
        end = start + 1
        while end < len(lines) and not lines[end].startswith("## "):
            end += 1
        insert = end
        while insert > start + 1 and not lines[insert - 1].strip():
            insert -= 1
        return lines[:insert] + [f"- [ ] {text}"] + lines[insert:]
    _rewrite(path, apply)


def delete(path: Path, wanted: str):
    def apply(lines):
        return [l for l in lines if not ((m := ITEM_RE.match(l)) and item_id(m.group(4)) == wanted)]
    _rewrite(path, apply)
