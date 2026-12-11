"""
Token usage per provider per day, and the daily budget check.

Prices differ per model and change, so budgets are in TOKENS (which Igris can measure) rather than money
(which it cannot know). Local providers (Ollama on localhost) are never metered.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path


class UsageTracker:
    def __init__(self, db_path: Path, clock=time.time):
        self._clock, self._lock = clock, threading.RLock()
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(db_path), check_same_thread=False)
        self._db.execute("""CREATE TABLE IF NOT EXISTS usage(
            day TEXT NOT NULL, provider TEXT NOT NULL, calls INTEGER NOT NULL DEFAULT 0,
            tin INTEGER NOT NULL DEFAULT 0, tout INTEGER NOT NULL DEFAULT 0, errors INTEGER NOT NULL DEFAULT 0,
            metered INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(day, provider))""")
        try:
            self._db.execute("ALTER TABLE usage ADD COLUMN metered INTEGER NOT NULL DEFAULT 1")   # databases from before
        except sqlite3.OperationalError:
            pass
        self._db.commit()

    def day(self) -> str:
        return time.strftime("%Y-%m-%d", time.localtime(self._clock()))

    def _bump(self, provider: str, calls=0, tin=0, tout=0, errors=0, metered=None):
        with self._lock:
            self._db.execute("INSERT OR IGNORE INTO usage(day, provider) VALUES (?, ?)", (self.day(), provider))
            self._db.execute("UPDATE usage SET calls=calls+?, tin=tin+?, tout=tout+?, errors=errors+? WHERE day=? AND provider=?",
                             (calls, tin, tout, errors, self.day(), provider))
            if metered is not None:
                self._db.execute("UPDATE usage SET metered=? WHERE day=? AND provider=?", (int(metered), self.day(), provider))
            self._db.commit()

    def record(self, provider: str, tin: int, tout: int, metered: bool = True):
        self._bump(provider, calls=1, tin=max(0, int(tin or 0)), tout=max(0, int(tout or 0)), metered=metered)

    def error(self, provider: str):
        self._bump(provider, errors=1)

    def today(self) -> dict:
        with self._lock:
            rows = self._db.execute("SELECT provider, calls, tin, tout, errors FROM usage WHERE day=?", (self.day(),)).fetchall()
        return {p: {"calls": c, "tokens_in": i, "tokens_out": o, "tokens": i + o, "errors": e} for p, c, i, o, e in rows}

    def tokens_today(self, only: set | None = None, metered_only: bool = False) -> int:
        """Total tokens today. metered_only counts REMOTE providers (what a daily budget is about), no matter
        which providers are in the chain right now."""
        with self._lock:
            rows = self._db.execute("SELECT provider, tin+tout, metered FROM usage WHERE day=?", (self.day(),)).fetchall()
        return sum(t for p, t, m in rows if (only is None or p in only) and (m or not metered_only))

    def history(self, days: int = 14) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT day, SUM(calls), SUM(tin+tout), SUM(errors) FROM usage GROUP BY day "
                                    "ORDER BY day DESC LIMIT ?", (days,)).fetchall()
        return [{"day": d, "calls": c, "tokens": t, "errors": e} for d, c, t, e in rows]

    def wipe(self):
        with self._lock:
            self._db.execute("DELETE FROM usage")
            self._db.commit()

    def close(self):
        with self._lock:
            self._db.close()
