"""Talk to Claude from a project card.

The panel shows any session's transcript and sends messages two ways:
- a session running in a Terminal tab gets the text typed into that tab;
- any other session (or a new one for the project) runs headless with
  `claude -p --resume`, writing to the same transcript the panel reads.
"""
import json
import subprocess
import threading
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
    """Headless turns, one at a time per session."""

    def __init__(self, home: Path, log_dir: Path):
        self.home = home
        self.log_dir = log_dir
        self.procs = {}
        self.pending = {}  # sid -> messages typed while Claude was still answering
        self.lock = threading.Lock()

    def busy(self, sid: str) -> bool:
        with self.lock:
            proc = self.procs.get(sid)
            return bool(proc and proc.poll() is None)

    def queued(self, sid: str) -> int:
        with self.lock:
            return len(self.pending.get(sid, []))

    def send(self, sid: str, text: str, new: bool, system_prompt: str = "", name: str = "", on_done=None):
        """Start a turn, or queue the message when Claude is still answering: it goes out
        as the next turn of the same session as soon as the current one ends."""
        with self.lock:
            proc = self.procs.get(sid)
            if proc and proc.poll() is None:
                self.pending.setdefault(sid, []).append((text, on_done))
                return "queued"
        return self._start(sid, text, new, system_prompt, name, on_done)

    def _start(self, sid, text, new, system_prompt="", name="", on_done=None):
        cmd = ["claude", "-p", text, "--permission-mode", "auto", "--output-format", "stream-json", "--verbose"]
        if new:
            cmd += ["--session-id", sid]
            if name:
                cmd += ["-n", name]
            if system_prompt:
                cmd += ["--append-system-prompt", system_prompt]
        else:
            cmd += ["--resume", sid]
        self.log_dir.mkdir(parents=True, exist_ok=True)
        log = (self.log_dir / f"{sid}.log").open("ab")
        proc = subprocess.Popen(cmd, cwd=self.home, stdout=log, stderr=log, stdin=subprocess.DEVNULL)
        with self.lock:
            self.procs[sid] = proc

        def wait():
            proc.wait()
            log.close()
            if on_done:
                try:
                    on_done()
                except Exception as exc:  # a failed notification must not break the chat
                    print("chat on_done failed:", exc, flush=True)
            with self.lock:
                queue = self.pending.pop(sid, [])
            if queue:
                text = "\n\n".join(t for t, _ in queue)
                self._start(sid, text, False, on_done=queue[-1][1])

        threading.Thread(target=wait, daemon=True).start()
        return True


def new_session_id() -> str:
    return str(uuid.uuid4())
