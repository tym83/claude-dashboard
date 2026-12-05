"""Kimi Code quota for an account logged in with the kimi CLI.

Reads the CLI's OAuth token from ~/.kimi-code/credentials, refreshes it the
same way the CLI does when it has expired (writing the new pair back so the
CLI keeps working), and asks the coding API for /usages. The answer holds
5-hour, 7-day and monthly windows as used ratios.
"""
import json
import os
import platform
import re
import socket
import time
import urllib.parse
import urllib.request
from pathlib import Path

CLIENT_ID = "17e5f671-d194-4dfb-9706-5516cb48c098"
WINDOWS = [("limit_5h", "5 часов"), ("limit_7d", "неделя"), ("limit_month_total", "месяц"), ("limit_month_code", "месяц, код")]


def _config(home: Path):
    text = (home / "config.toml").read_text() if (home / "config.toml").exists() else ""
    base = re.search(r'base_url\s*=\s*"([^"]+/coding/v1)"', text)
    host = re.search(r'oauth_host\s*=\s*"([^"]+)"', text)
    # The .ai hosts in the CLI config sit behind a browser check (Cloudflare 1010); the .com hosts are what the CLI itself calls.
    base_url = (base.group(1) if base else "https://api.kimi.com/coding/v1").replace("api.kimi.ai", "api.kimi.com")
    oauth = (host.group(1) if host else "https://auth.kimi.com").replace("auth.kimi.ai", "auth.kimi.com")
    return base_url, oauth


def _headers(home: Path):
    try:
        device = (home / "device_id").read_text().strip()
    except OSError:
        device = ""
    return {"X-Msh-Platform": "kimi_code_cli", "X-Msh-Version": "1", "X-Msh-Device-Name": socket.gethostname().encode("ascii", "ignore").decode() or "mac",
            "X-Msh-Device-Model": platform.machine(), "X-Msh-Os-Version": platform.release(), "X-Msh-Device-Id": device}


def _token(home: Path, oauth_host: str):
    files = sorted((home / "credentials").glob("*.json"))
    if not files:
        raise RuntimeError("Kimi не залогинен")
    path = files[0]
    tok = json.loads(path.read_text())
    if tok.get("expires_at", 0) - 60 > time.time():
        return tok["access_token"]
    body = urllib.parse.urlencode({"client_id": CLIENT_ID, "grant_type": "refresh_token", "refresh_token": tok["refresh_token"]}).encode()
    req = urllib.request.Request(oauth_host.rstrip("/") + "/api/oauth/token", data=body,
                                 headers={"Content-Type": "application/x-www-form-urlencoded", **_headers(home)})
    data = json.load(urllib.request.urlopen(req, timeout=15))
    new = {"access_token": data["access_token"], "refresh_token": data["refresh_token"],
           "expires_at": int(time.time()) + int(data["expires_in"]), "scope": data.get("scope", tok.get("scope", "")),
           "token_type": data.get("token_type", tok.get("token_type", "")), "expires_in": int(data["expires_in"])}
    tmp = path.with_suffix(".json.dash-tmp")
    tmp.write_text(json.dumps(new))
    os.chmod(tmp, os.stat(path).st_mode & 0o777)
    os.replace(tmp, path)
    return new["access_token"]


def usage(home: Path):
    base, oauth_host = _config(home)
    token = _token(home, oauth_host)
    req = urllib.request.Request(base.rstrip("/") + "/usages", headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    payload = json.load(urllib.request.urlopen(req, timeout=15))
    usages = payload.get("usages") or {}
    windows = []
    for key, name in WINDOWS:
        w = usages.get(key)
        if not isinstance(w, dict) or w.get("used_ratio") is None:
            continue
        reset = w.get("reset_time")
        ts = None
        if reset:
            try:
                from datetime import datetime
                ts = datetime.fromisoformat(reset.replace("Z", "+00:00")).timestamp()
            except ValueError:
                pass
        windows.append({"name": name, "used": float(w["used_ratio"]) * 100, "resets_at": ts})
    return windows, payload
