"""Plain-language retelling of a project's latest update, written by a small model.

Raw signals (commit subjects, memory notes) are hard to read on a card, so each
time they change the panel asks `claude -p` for one or two plain sentences and
caches the answer by a hash of its input.
"""
import hashlib
import json
import queue
import subprocess
import threading
import time
from pathlib import Path

PROMPT = """Ты пишешь строку «Последнее обновление» для карточки проекта на личной панели владельца.
Проект: {title}.
Ниже — сырые записи о последнем обновлении ({date}): сообщения коммитов, заметки из памяти.

Перескажи по-русски одним-двумя короткими предложениями, что сделано и что это даёт проекту.
Пиши простыми словами, как человек человеку. Без хэшей, имён веток, путей к файлам, номеров PR,
префиксов вроде feat/fix и без жаргона. Ничего не выдумывай сверх записей. Только сам текст, без кавычек.

Записи:
{raw}
"""


class Summarizer:
    def __init__(self, data_dir: Path, model: str = "haiku", workers: int = 2):
        self.cache_file = data_dir / "summaries.json"
        self.work_dir = data_dir / "work"
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.model = model
        self.lock = threading.Lock()
        try:
            self.cache = json.loads(self.cache_file.read_text())
        except (OSError, ValueError):
            self.cache = {}
        self.pending = set()
        self.jobs = queue.Queue()
        for _ in range(workers):
            threading.Thread(target=self._worker, daemon=True).start()

    @staticmethod
    def signature(raw: str) -> str:
        return hashlib.sha1(raw.encode()).hexdigest()[:16]

    def get(self, pid: str, title: str, date: str, raw: str):
        """Return the cached retelling, or None while it is being written."""
        raw = raw.strip()[:4000]
        if not raw:
            return None
        sig = self.signature(raw)
        with self.lock:
            entry = self.cache.get(pid)
            if entry and entry.get("sig") == sig:
                return entry["text"]
            if (pid, sig) not in self.pending:
                self.pending.add((pid, sig))
                self.jobs.put((pid, sig, title, date, raw))
            return entry["text"] if entry else None  # the previous retelling until the new one is ready

    def _worker(self):
        while True:
            pid, sig, title, date, raw = self.jobs.get()
            text = self._ask(PROMPT.format(title=title, date=date, raw=raw))
            with self.lock:
                self.pending.discard((pid, sig))
                if text:
                    self.cache[pid] = {"sig": sig, "text": text, "at": time.time()}
                    tmp = self.cache_file.with_suffix(".tmp")
                    tmp.write_text(json.dumps(self.cache, ensure_ascii=False, indent=1))
                    tmp.replace(self.cache_file)

    def _ask(self, prompt: str):
        try:
            out = subprocess.run(
                ["claude", "-p", "--model", self.model, "--no-session-persistence", prompt],
                cwd=self.work_dir, capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.SubprocessError):
            return None
        text = out.stdout.strip().strip('"«»').strip()
        return text if out.returncode == 0 and text else None
