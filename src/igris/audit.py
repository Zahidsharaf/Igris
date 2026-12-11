"""
Append-only, hash-chained audit log.

Each entry stores the hash of the previous entry. With a key available the hash is an HMAC, so an
attacker who can edit the file still cannot recompute a valid chain. A separate "head" anchor file
records the latest (seq, hash) so truncation of the tail is detected too.
The language model has no access to this module.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
from dataclasses import dataclass
from pathlib import Path

from .util import atomic_write, canonical_json, now_iso, redact

GENESIS = "0" * 64


@dataclass
class AuditReport:
    ok: bool
    entries: int
    bad_seq: int | None = None
    reason: str = ""
    anchor: str = "ok"          # ok | missing | truncated | mismatch

    def to_dict(self) -> dict:
        return {"ok": self.ok, "entries": self.entries, "bad_seq": self.bad_seq,
                "reason": self.reason, "anchor": self.anchor}


class AuditLog:
    def __init__(self, path: Path, key: bytes | None = None):
        self.path = Path(path)
        self.head_path = self.path.with_name(self.path.name + ".head")
        self._key = key
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._seq, self._last = self._load_tail()

    # ── internals ───────────────────────────────────────────────────────────
    def _digest(self, prev: str, body: dict) -> str:
        msg = (prev + canonical_json(body)).encode("utf-8")
        if self._key:
            return hmac.new(self._key, msg, hashlib.sha256).hexdigest()
        return hashlib.sha256(msg).hexdigest()

    def _load_tail(self) -> tuple[int, str]:
        if not self.path.exists() or self.path.stat().st_size == 0:
            return 0, GENESIS
        last = None
        with open(self.path, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    last = line
        try:
            e = json.loads(last)
            return int(e["seq"]), str(e["hash"])
        except Exception:
            return 0, GENESIS

    # ── public API ──────────────────────────────────────────────────────────
    def append(self, actor: str, event: str, data: dict | None = None) -> dict:
        with self._lock:
            body = {"seq": self._seq + 1, "ts": now_iso(), "prev": self._last,
                    "actor": actor, "event": event, "data": redact(data or {})}
            h = self._digest(self._last, body)
            entry = dict(body, hash=h)
            with open(self.path, "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            self._seq, self._last = body["seq"], h
            atomic_write(self.head_path, json.dumps({"seq": self._seq, "hash": h}))
            return entry

    def verify(self) -> AuditReport:
        count, prev = 0, GENESIS
        last_hash = GENESIS
        if self.path.exists():
            with open(self.path, "r", encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    try:
                        e = json.loads(line)
                        h = e.pop("hash")
                    except Exception:
                        return AuditReport(False, count, count + 1, "unparseable line")
                    if e.get("seq") != count + 1:
                        return AuditReport(False, count, count + 1, "sequence gap or reorder")
                    if e.get("prev") != prev:
                        return AuditReport(False, count, count + 1, "previous-hash link broken")
                    if not hmac.compare_digest(self._digest(prev, e), str(h)):
                        return AuditReport(False, count, count + 1, "entry content does not match its hash")
                    count += 1
                    prev = last_hash = h
        anchor = "ok"
        if self.head_path.exists():
            try:
                a = json.loads(self.head_path.read_text(encoding="utf-8"))
                if a["seq"] > count:
                    anchor = "truncated"
                elif a["seq"] == count and a["hash"] != last_hash:
                    anchor = "mismatch"
            except Exception:
                anchor = "mismatch"
        elif count > 0:
            anchor = "missing"
        ok = anchor in ("ok", "missing")
        reason = {"ok": "", "missing": "anchor file missing (cannot detect tail truncation)",
                  "truncated": "log is shorter than the anchor: entries were removed",
                  "mismatch": "last entry does not match the anchor"}[anchor]
        return AuditReport(ok, count, None if ok else count, reason, anchor)

    def tail(self, limit: int = 100, event: str | None = None) -> list[dict]:
        if not self.path.exists():
            return []
        rows: list[dict] = []
        with open(self.path, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    e = json.loads(line)
                except Exception:
                    continue
                if event and e.get("event") != event:
                    continue
                rows.append(e)
        return rows[-limit:]

    def reset(self) -> None:
        """User-initiated: start a new chain. The caller should append an explanatory first entry."""
        with self._lock:
            for f in (self.path, self.head_path):
                try:
                    f.unlink()
                except FileNotFoundError:
                    pass
            self._seq, self._last = 0, GENESIS

    @property
    def count(self) -> int:
        return self._seq
