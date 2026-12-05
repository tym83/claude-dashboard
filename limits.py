"""Usage limits of the AI accounts, for the panel's limits strip.

Claude: Claude Code passes rate limits to the statusline; a wrapper
(statusline-tee.py) saves them per account in ~/.claude-dashboard/limits/,
so the account that is not logged in right now shows its last known state.
Codex: its session logs carry rate_limits events.
Kimi: the coding API's /usages, asked with the kimi CLI's own login (see
kimi_usage.py); accounts logged in inside Kubernetes pods are listed in
CLAUDE_DASH_KIMI_PODS and asked from inside their pods.
"""
import glob
import json
import os
import subprocess
import threading
import time
from pathlib import Path

import kimi_usage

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


KIMI_TTL = 600
# Kimi accounts logged in inside Kubernetes pods, one per line of CLAUDE_DASH_KIMI_PODS:
#   label|kubeconfig|context|namespace|label selector|kimi home in the pod|uid
KIMI_PODS = [line.split("|") for line in os.environ.get("CLAUDE_DASH_KIMI_PODS", "").splitlines()
             if line.count("|") == 6]
_kimi = {"at": 0, "busy": False, "accounts": {}}
_kimi_lock = threading.Lock()


def _kimi_mac(home: Path):
    windows, _ = kimi_usage.usage(home / ".kimi-code")
    return windows


def _kimi_pod(kubeconfig, context, namespace, selector, kimi_home, uid):
    """Ask from inside the pod, as the pod's own user, so its login is refreshed in place."""
    kube = ["kubectl", "--kubeconfig", os.path.expanduser(kubeconfig), "--context", context, "-n", namespace]
    pod = subprocess.run(kube + ["get", "pods", "-o", "name", "-l", selector], capture_output=True, text=True, timeout=30).stdout.split()
    if not pod:
        raise RuntimeError("под не найден")
    script = Path(kimi_usage.__file__).read_text() + f'\nimport json as _j\nprint(_j.dumps(usage(Path({kimi_home!r}))[0]))\n'
    out = subprocess.run(kube + ["exec", "-i", pod[0], "--", "setpriv", f"--reuid={uid}", f"--regid={uid}", "--clear-groups",
                                 "env", f"HOME={os.path.dirname(kimi_home)}", "python3", "-"], input=script,
                         capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError((out.stderr or "ошибка запроса").strip().splitlines()[-1][:200])
    return json.loads(out.stdout.strip().splitlines()[-1])


def _kimi_sources(home: Path):
    sources = [("мак", lambda: _kimi_mac(home))] if (home / ".kimi-code" / "credentials").is_dir() else []
    for label, *args in KIMI_PODS:
        sources.append((label, lambda a=args: _kimi_pod(*a)))
    return sources


def _kimi_refresh(home: Path):
    result = {}
    for label, fn in _kimi_sources(home):
        try:
            result[label] = {"windows": fn(), "updated": time.time()}
        except Exception as exc:  # keep the previous numbers and show why they are old
            prev = _kimi["accounts"].get(label) or {}
            result[label] = {"windows": prev.get("windows", []), "updated": prev.get("updated"), "error": str(exc)[:200]}
    with _kimi_lock:
        _kimi.update(accounts=result, at=time.time(), busy=False)


def kimi(home: Path):
    with _kimi_lock:
        stale = time.time() - _kimi["at"] > KIMI_TTL and not _kimi["busy"]
        if stale:
            _kimi["busy"] = True
    if stale:
        threading.Thread(target=_kimi_refresh, args=(home,), daemon=True).start()
    out = []
    for label, _ in _kimi_sources(home):
        d = _kimi["accounts"].get(label) or {}
        out.append({"service": "Kimi", "account": label, "plan": "", "updated": d.get("updated"),
                    "windows": d.get("windows", []), "note": d.get("error") or ("" if d else "загружаю…")})
    return out


def snapshot(home: Path, data_dir: Path):
    return {"accounts": claude(data_dir) + codex(home) + kimi(home), "now": time.time()}
