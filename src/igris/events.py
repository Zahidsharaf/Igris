"""Thread-safe event bus with replay, used by the UI stream and by tests."""
from __future__ import annotations

import queue
import threading
import time
from collections import deque


class Subscription:
    def __init__(self, bus: "EventBus"):
        self._bus = bus
        self.q: "queue.Queue[dict]" = queue.Queue(maxsize=1000)
        self.closed = False

    def get(self, timeout: float = 15.0):
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self):
        self.closed = True
        self._bus.unsubscribe(self)


class EventBus:
    def __init__(self, history: int = 500):
        self._lock = threading.Lock()
        self._hist: deque = deque(maxlen=history)
        self._subs: list[Subscription] = []
        self._next = 1

    def publish(self, type: str, data: dict | None = None) -> dict:
        with self._lock:
            ev = {"id": self._next, "type": type, "ts": time.time(), "data": data or {}}
            self._next += 1
            self._hist.append(ev)
            subs = list(self._subs)
        for s in subs:
            try:
                s.q.put_nowait(ev)
            except queue.Full:       # a stuck subscriber must never block the core
                pass
        return ev

    def subscribe(self, since: int | None = None) -> Subscription:
        s = Subscription(self)
        with self._lock:
            if since is not None:
                for ev in self._hist:
                    if ev["id"] > since:
                        s.q.put_nowait(ev)
            self._subs.append(s)
        return s

    def unsubscribe(self, s: Subscription):
        with self._lock:
            if s in self._subs:
                self._subs.remove(s)

    def history(self, since: int = 0) -> list[dict]:
        with self._lock:
            return [e for e in self._hist if e["id"] > since]
