"""Usage limits of the AI accounts, for the panel's limits strip.

Claude: Claude Code passes rate limits to the statusline; a wrapper
(statusline-tee.py) saves them per account in ~/.claude-dashboard/limits/,
so the account that is not logged in right now shows its last known state.
Codex: its session logs carry rate_limits events.
No credentials are read here.
"""
import glob
import json
import os
import time
from pathlib import Path

WINDOW_NAMES = {300: "5 часов", 10080: "неделя", 43200: "месяц", 44640: "месяц"}
CLAUDE_WINDOWS = {"five_hour": "5 часов", "seven_day": "неделя", "seven_day_opus": "неделя, Opus",
                  "seven_day_sonnet": "неделя, Sonnet", "monthly": "месяц"}


def _mask(email: str) -> str:
    name, _, domain = (email or "").partition("@")
    return f"{name[:2]}…@{domain}" if domain else ""


def claude(data_dir: Path):
    accounts = []
    for path in sorted(glob.glob(str(data_dir / "limits" / "claude-*.json"))):
        try:
            d = json.load(open(path))
        except (OSError, ValueError):
            continue
        windows = []
        for key, w in (d.get("rate_limits") or {}).items():
            if not isinstance(w, dict):
                continue
            pct = w.get("used_percentage", w.get("utilization"))
            if pct is None:
                continue
            windows.append({"name": CLAUDE_WINDOWS.get(key, key), "used": float(pct), "resets_at": w.get("resets_at")})
        order = list(CLAUDE_WINDOWS.values())
        windows.sort(key=lambda w: order.index(w["name"]) if w["name"] in order else 99)
        accounts.append({"service": "Claude", "account": _mask(d.get("email", "")), "plan": d.get("plan", ""),
                         "updated": d.get("ts"), "windows": windows})
    accounts.sort(key=lambda a: -(a["updated"] or 0))
    return accounts


def _tail_rate_limits(path: str):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 400_000))
            lines = fh.read().decode(errors="replace").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if '"rate_limits"' not in line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        stack = [obj]
        while stack:
            cur = stack.pop()
            if isinstance(cur, dict):
                if isinstance(cur.get("rate_limits"), dict):
                    return cur["rate_limits"], obj.get("timestamp")
                stack.extend(cur.values())
            elif isinstance(cur, list):
                stack.extend(cur)
    return None


def codex(home: Path):
    files = sorted(glob.glob(str(home / ".codex" / "sessions" / "*" / "*" / "*" / "*.jsonl")),
                   key=lambda p: os.path.getmtime(p), reverse=True)[:15]
    for path in files:
        found = _tail_rate_limits(path)
        if not found:
            continue
        rl, ts = found
        windows = []
        for key in ("secondary", "primary"):
            w = rl.get(key)
            if isinstance(w, dict) and w.get("used_percent") is not None:
                minutes = w.get("window_minutes") or 0
                windows.append({"name": WINDOW_NAMES.get(minutes, f"{minutes // 60} ч" if minutes else key),
                                "used": float(w["used_percent"]), "resets_at": w.get("resets_at"),
                                "minutes": minutes})
        windows.sort(key=lambda w: w.get("minutes") or 0)
        return [{"service": "Codex", "account": "", "plan": rl.get("plan_type") or "", "updated": os.path.getmtime(path),
                 "windows": windows, "reached": rl.get("rate_limit_reached_type")}]
    return [{"service": "Codex", "account": "", "plan": "", "updated": None, "windows": []}]


def kimi():
    # Kimi does not write its quota anywhere on disk; reading it needs the account's login token.
    return [{"service": "Kimi", "account": "мак", "plan": "", "updated": None, "windows": [],
             "note": "нужен доступ к входу Kimi"},
            {"service": "Kimi", "account": "кластер, drift-evolver", "plan": "", "updated": None, "windows": [],
             "note": "нужен доступ к входу Kimi"}]


def snapshot(home: Path, data_dir: Path):
    return {"accounts": claude(data_dir) + codex(home) + kimi(), "now": time.time()}
