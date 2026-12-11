"""Persistent reminders. A ticking thread fires events; the agent/voice layer decides how to present them."""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

from .events import EventBus
from .util import new_id

MAX_PENDING = 50


class Reminders:
    def __init__(self, db_path: Path, bus: EventBus, clock=time.time):
        self.bus, self._clock = bus, clock
        self._lock = threading.RLock()
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(db_path), check_same_thread=False)
        self._db.execute("""CREATE TABLE IF NOT EXISTS reminders(
            id TEXT PRIMARY KEY, text TEXT NOT NULL, due REAL NOT NULL, created REAL NOT NULL,
            fired INTEGER NOT NULL DEFAULT 0, cancelled INTEGER NOT NULL DEFAULT 0)""")
        self._db.commit()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def add(self, text: str, in_minutes: float) -> dict:
        with self._lock:
            if len(self.pending()) >= MAX_PENDING:
                raise ValueError(f"You already have {MAX_PENDING} pending reminders.")
            rid, now = new_id("r"), self._clock()
            self._db.execute("INSERT INTO reminders(id,text,due,created) VALUES (?,?,?,?)",
                             (rid, text[:200], now + in_minutes * 60, now))
            self._db.commit()
            return {"id": rid, "text": text[:200], "due": now + in_minutes * 60}

    def cancel(self, rid: str) -> bool:
        with self._lock:
            cur = self._db.execute("UPDATE reminders SET cancelled=1 WHERE id=? AND fired=0 AND cancelled=0", (rid,))
            self._db.commit()
            return cur.rowcount > 0

    def pending(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT id,text,due FROM reminders WHERE fired=0 AND cancelled=0 ORDER BY due").fetchall()
        return [{"id": r[0], "text": r[1], "due": r[2]} for r in rows]

    def wipe(self) -> int:
        with self._lock:
            n = self._db.execute("SELECT COUNT(*) FROM reminders").fetchone()[0]
            self._db.execute("DELETE FROM reminders")
            self._db.commit()
            return n

    def tick(self) -> list[dict]:
        now, fired = self._clock(), []
        with self._lock:
            rows = self._db.execute("SELECT id,text FROM reminders WHERE fired=0 AND cancelled=0 AND due<=?", (now,)).fetchall()
            for rid, text in rows:
                self._db.execute("UPDATE reminders SET fired=1 WHERE id=?", (rid,))
                fired.append({"id": rid, "text": text})
            self._db.commit()
        for f in fired:
            self.bus.publish("reminder.fired", f)
        return fired

    def start(self):
        if self._thread:
            return
        def loop():
            while not self._stop.wait(1.0):
                try:
                    self.tick()
                except Exception:
                    pass
        self._thread = threading.Thread(target=loop, daemon=True, name="reminders")
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(2)
        with self._lock:
            self._db.close()
