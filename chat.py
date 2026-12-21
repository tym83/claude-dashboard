"""Talk to Claude from a project card.

The panel shows any session's transcript and sends messages two ways:
- a session running in a Terminal tab gets the text typed into that tab;
- any other session (or a new one for the project) runs in the background as a
  long-lived `claude -p` process that writes to the same transcript the panel reads.
"""
import json
import os
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path

TAIL_BYTES = 600_000
SKIP_PREFIXES = ("<local-command", "<system-reminder", "<command-message", "Caveat:")


def find_transcript(claude_dir: Path, sid: str):
    matches = list((claude_dir / "projects").glob(f"*/{sid}.jsonl"))
    return max(matches, key=lambda p: p.stat().st_mtime) if matches else None


def _tool_line(block):
    inp = block.get("input") or {}
    detail = (inp.get("description") or inp.get("command") or inp.get("file_path") or inp.get("pattern")
              or inp.get("url") or inp.get("prompt") or "")
    return f"{block.get('name', 'tool')}: {str(detail).splitlines()[0][:200] if detail else ''}".rstrip(": ")


def parse_line(line: str):
    try:
        d = json.loads(line)
    except ValueError:
        return []
    kind = d.get("type")
    origin = d.get("origin") or {}
    if kind == "user" and origin.get("kind") == "peer" and origin.get("body"):
        # A message another Claude session sent to this one.
        body = origin["body"].split("<artifact-content-authored-by-others", 1)[0].strip()
        return [{"role": "peer", "from": origin.get("name") or "другая сессия", "text": body, "ts": d.get("timestamp")}]
    if kind not in ("user", "assistant") or d.get("isMeta") or d.get("isSidechain"):
        return []
    ts = d.get("timestamp")
    content = (d.get("message") or {}).get("content")
    out = []
    if kind == "user":
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else (content or [])
        for b in blocks:
            if b.get("type") != "text":
                continue
            text = b.get("text", "").strip()
            if not text or text.startswith(SKIP_PREFIXES):
                continue
            if text.startswith("<command-name>"):
                name = text.split("<command-name>", 1)[1].split("</command-name>", 1)[0]
                args = text.split("<command-args>", 1)[1].split("</command-args>", 1)[0] if "<command-args>" in text else ""
                out.append({"role": "user", "text": f"{name} {args}".strip(), "ts": ts})
            elif text.startswith("<task-notification>") or text.startswith("<cross-session-message"):
                out.append({"role": "event", "text": "фоновая задача завершилась" if "task" in text[:20] else "сообщение от другой сессии", "ts": ts})
            else:
                out.append({"role": "user", "text": text, "ts": ts})
    else:
        for b in content or []:
            if b.get("type") == "text" and b.get("text", "").strip():
                out.append({"role": "assistant", "text": b["text"].strip(), "ts": ts})
            elif b.get("type") == "tool_use":
                out.append({"role": "tool", "text": _tool_line(b), "ts": ts})
    return out


def read_log(path: Path, after: int):
    size = path.stat().st_size
    start = after if 0 <= after <= size else max(0, size - TAIL_BYTES)
    with path.open("rb") as fh:
        fh.seek(start)
        chunk = fh.read()
    if after < 0 and start > 0:
        cut = chunk.find(b"\n") + 1
        chunk, start = chunk[cut:], start + cut
    end_cut = chunk.rfind(b"\n") + 1
    messages = []
    for raw in chunk[:end_cut].decode(errors="replace").splitlines():
        messages += parse_line(raw)
    return {"messages": messages, "offset": start + end_cut, "truncated": after < 0 and start > 0}


class Runner:
    """Background sessions that stay alive between messages.

    Each session runs as one long-lived `claude -p --input-format stream-json` process.
    Between turns it sits idle but stays registered, so its name and address do not change
    and other Claude sessions can write to it directly. Messages go in through a named pipe
    and answers land in the session transcript the panel already reads. The process runs in
    its own process group and survives a panel restart; the panel picks it up again from
    `procs.json`. A session idle longer than `idle_hours` is stopped and resumes on the
    next message."""

    def __init__(self, home: Path, log_dir: Path, on_answer=None, idle_hours: float = 8):
        self.home = home
        self.log_dir = log_dir
        self.on_answer = on_answer  # (sid, project) after every finished turn
        self.idle = idle_hours * 3600
        self.reg_path = log_dir / "procs.json"
        self.procs = {}  # sid -> {"pid", "project", "pending", "last"}
        self.lock = threading.Lock()
        log_dir.mkdir(parents=True, exist_ok=True)
        self._load()
        threading.Thread(target=self._reaper, daemon=True).start()

    # ---------- registry ----------

    def _load(self):
        try:
            reg = json.loads(self.reg_path.read_text())
        except (OSError, ValueError):
            reg = {}
        for sid, info in reg.items():
            if _alive(info.get("pid")):
                self.procs[sid] = {"pid": info["pid"], "project": info.get("project", ""),
                                   "pending": 0, "last": time.time()}
                self._follow(sid)
        self._save()

    def _save(self):
        with self.lock:
            reg = {sid: {"pid": p["pid"], "project": p["project"]} for sid, p in self.procs.items()}
        tmp = self.reg_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(reg))
        os.replace(tmp, self.reg_path)

    # ---------- state ----------

    def owns(self, sid: str) -> bool:
        with self.lock:
            p = self.procs.get(sid)
        return bool(p and _alive(p["pid"]))

    def busy(self, sid: str) -> bool:
        with self.lock:
            p = self.procs.get(sid)
        if not p or not _alive(p["pid"]):
            return False
        # A turn can also start without the panel: a message from another Claude session.
        return p["pending"] > 0 or session_status(sid) == "busy"

    def queued(self, sid: str) -> int:
        with self.lock:
            p = self.procs.get(sid)
        return max(0, p["pending"] - 1) if p else 0

    # ---------- turns ----------

    def send(self, sid: str, text: str, new: bool, system_prompt: str = "", name: str = "", project: str = ""):
        """Hand a message to the session. Returns "queued" when it waits behind a turn in progress."""
        if not self.owns(sid):
            self._spawn(sid, new, system_prompt, name, project)
        with self.lock:
            p = self.procs[sid]
            waiting = p["pending"] > 0
            p["pending"] += 1
            p["last"] = time.time()
        line = json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n"
        fd = os.open(self._fifo(sid), os.O_WRONLY | os.O_NONBLOCK)
        try:
            os.write(fd, line.encode())
        finally:
            os.close(fd)
        return "queued" if waiting else True

    def stop(self, sid: str) -> bool:
        """Stop an idle session, e.g. before it is opened in a terminal. Refuses while it works."""
        if self.busy(sid):
            return False
        with self.lock:
            p = self.procs.pop(sid, None)
        if p and _alive(p["pid"]):
            try:
                os.killpg(p["pid"], signal.SIGTERM)
            except OSError:
                pass
            for _ in range(50):
                if not _alive(p["pid"]):
                    break
                time.sleep(0.1)
        self._save()
        return True

    # ---------- internals ----------

    def _fifo(self, sid):
        return self.log_dir / f"{sid}.in"

    def _spawn(self, sid, new, system_prompt, name, project):
        fifo = self._fifo(sid)
        if not fifo.exists():
            os.mkfifo(fifo, 0o600)
        cmd = ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
               "--permission-mode", "auto",
               # Print mode leaves Claude in Chrome off by default; articles are published through it.
               "--chrome"]
        cmd += ["--session-id", sid] if new else ["--resume", sid]
        if name:
            cmd += ["-n", name]
        if system_prompt:
            cmd += ["--append-system-prompt", system_prompt]
        # Read-write: the session itself keeps a writer open, so it never sees end of input
        # between messages or while the panel restarts.
        fd = os.open(fifo, os.O_RDWR)
        log = (self.log_dir / f"{sid}.log").open("ab")
        try:
            proc = subprocess.Popen(cmd, cwd=self.home, stdin=fd, stdout=log, stderr=log, start_new_session=True)
        finally:
            os.close(fd)
            log.close()
        with self.lock:
            self.procs[sid] = {"pid": proc.pid, "project": project, "pending": 0, "last": time.time()}
        threading.Thread(target=proc.wait, daemon=True).start()  # reap it when it exits
        self._save()
        self._follow(sid)

    def _follow(self, sid):
        """Watch the session's output for finished turns."""
        path = self.log_dir / f"{sid}.log"

        def run():
            pos = path.stat().st_size if path.exists() else 0
            buf = b""
            while True:
                with self.lock:
                    p = self.procs.get(sid)
                if not p:
                    return
                try:
                    with path.open("rb") as fh:
                        fh.seek(pos)
                        chunk = fh.read()
                except OSError:
                    chunk = b""
                pos += len(chunk)
                buf += chunk
                *lines, buf = buf.split(b"\n")
                for line in lines:
                    if b'"type":"result"' in line:
                        with self.lock:
                            p["pending"] = max(0, p["pending"] - 1)
                            p["last"] = time.time()
                        if self.on_answer:
                            try:
                                self.on_answer(sid, p["project"])
                            except Exception as exc:  # a failed notification must not break the chat
                                print("chat on_answer failed:", exc, flush=True)
                if not chunk:
                    if not _alive(p["pid"]):
                        with self.lock:
                            if self.procs.get(sid) is p:
                                del self.procs[sid]
                        self._save()
                        return
                    time.sleep(1)

        threading.Thread(target=run, daemon=True).start()

    def _reaper(self):
        while True:
            time.sleep(300)
            with self.lock:
                idle = [sid for sid, p in self.procs.items() if time.time() - p["last"] > self.idle]
            for sid in idle:
                self.stop(sid)


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def session_status(sid):
    """busy / idle of a running Claude session from its file in ~/.claude/sessions, or None."""
    for p in (Path.home() / ".claude" / "sessions").glob("*.json"):
        try:
            info = json.JSONDecoder().raw_decode(p.read_text())[0]
        except (OSError, ValueError):
            continue
        if info.get("sessionId") == sid and _alive(info.get("pid")):
            return info.get("status") or "idle"
    return None


def new_session_id() -> str:
    return str(uuid.uuid4())
