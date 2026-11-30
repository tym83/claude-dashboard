"""Access to the dashboard from a phone over Tailscale.

The dashboard normally listens on 127.0.0.1 only. When the Mac has a Tailscale
address (100.64.0.0/10), a second listener starts on that address. Requests
that arrive there must carry a device token, either as the `dash_token`
cookie or as `Authorization: Bearer <token>`. A phone gets its token once by
scanning a pairing QR code shown in the dashboard on the Mac; the code is
single-use and expires after ten minutes. Tokens are stored hashed and can be
revoked from the Mac.

Panel chat replies and finished terminal turns are recorded as events, so the
phone app can show notifications.
"""
import hashlib
import ipaddress
import re
import secrets
import subprocess
import threading
import time
from collections import deque

TAILNET = ipaddress.ip_network("100.64.0.0/10")
PAIR_TTL = 600
EVENTS_MAX = 200


def tailnet_ip():
    try:
        out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for addr in re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", out):
        if ipaddress.ip_address(addr) in TAILNET:
            return addr
    return None


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Devices:
    """Paired phones, kept in the dashboard state under `devices`."""

    def __init__(self, state):
        self.state = state
        self.state.data.setdefault("devices", {})
        self.pairing = {}  # code -> expiry
        self.lock = threading.Lock()

    def start_pairing(self) -> str:
        code = secrets.token_urlsafe(18)
        with self.lock:
            t = time.time()
            self.pairing = {c: exp for c, exp in self.pairing.items() if exp > t}
            self.pairing[code] = t + PAIR_TTL
        return code

    def pair(self, code: str, name: str):
        with self.lock:
            exp = self.pairing.pop(code, 0)
        if exp < time.time():
            return None
        token = secrets.token_urlsafe(32)
        device = {"id": secrets.token_hex(6), "name": (name or "телефон").strip()[:60],
                  "hash": token_hash(token), "created": time.time(), "seen": time.time()}
        self.state.update(lambda d: d["devices"].__setitem__(device["id"], device))
        return token

    def check(self, token: str):
        if not token:
            return None
        h = token_hash(token)
        with self.state.lock:
            for dev in self.state.data["devices"].values():
                if secrets.compare_digest(dev["hash"], h):
                    if time.time() - dev.get("seen", 0) > 300:
                        dev["seen"] = time.time()
                        dirty = True
                    else:
                        dirty = False
                    break
            else:
                return None
        if dirty:
            self.state.update(lambda d: None)
        return dev["id"]

    def list(self):
        with self.state.lock:
            return [{k: v for k, v in d.items() if k != "hash"} for d in self.state.data["devices"].values()]

    def revoke(self, device_id: str):
        self.state.update(lambda d: d["devices"].pop(device_id, None))


class Events:
    """Recent 'Claude answered' events for phone notifications."""

    def __init__(self):
        self.items = deque(maxlen=EVENTS_MAX)
        self.lock = threading.Lock()
        self.seq = int(time.time() * 1000)  # survives restarts: ids keep growing

    def add(self, pid: str, title: str, sid: str, text: str):
        with self.lock:
            self.seq += 1
            self.items.append({"id": self.seq, "ts": time.time(), "project": pid, "title": title,
                               "session": sid, "text": " ".join((text or "").split())[:300]})

    def since(self, after: int):
        with self.lock:
            return {"events": [e for e in self.items if e["id"] > after], "last": self.seq}


class Listener:
    """Keeps a second HTTP listener bound to the current Tailscale address."""

    def __init__(self, make_server, port: int):
        self.make_server = make_server
        self.port = port
        self.ip = None
        self.server = None

    def url(self):
        return f"http://{self.ip}:{self.port}" if self.ip and self.server else None

    def tick(self):
        ip = tailnet_ip()
        if ip == self.ip and (self.server or not ip):
            return
        if self.server:
            self.server.shutdown()
            self.server.server_close()
            self.server = None
        self.ip = ip
        if not ip:
            return
        try:
            server = self.make_server(ip, self.port)
        except OSError as exc:
            print(f"tailnet listener on {ip}:{self.port} failed: {exc}", flush=True)
            self.ip = None
            return
        server.remote = True
        self.server = server
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(f"Claude dashboard on Tailscale: http://{ip}:{self.port}", flush=True)

    def loop(self):
        while True:
            try:
                self.tick()
            except Exception as exc:  # keep watching; Tailscale may come and go
                print("tailnet watch failed:", exc, flush=True)
            time.sleep(20)
