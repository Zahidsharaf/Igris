"""In-memory adapter for tests and demos. Keeps real state so read-back verification is exercised."""
from __future__ import annotations

import os
import time

from .base import Adapter


class FakeAdapter(Adapter):
    name = "fake"

    def __init__(self):
        self.volume, self.muted, self.brightness = 40, False, 60
        self.running: set[str] = set()
        self.clip = ""
        self.calls: list[tuple] = []
        self.lie_volume = False                 # simulate a driver that ignores set_volume
        self.launch_starts_process = True
        self.pending_shutdown = None
        self.delay = float(os.environ.get("FAKE_ADAPTER_DELAY", "0") or 0)
        self.counters = [0, 0]
        self.typed: list[str] = []
        self.threads: list[int] = []
        self.thread_inits = 0

    def thread_init(self):
        self.thread_inits += 1

    def _rec(self, *a):
        import threading
        self.threads.append(threading.get_ident())
        self.calls.append(a)
        if self.delay:
            time.sleep(self.delay)

    def get_volume(self): return self.volume
    def set_volume(self, level):
        self._rec("set_volume", level)
        if not self.lie_volume:
            self.volume = level
    def get_mute(self): return self.muted
    def set_mute(self, muted): self._rec("set_mute", muted); self.muted = muted
    def get_brightness(self): return self.brightness
    def set_brightness(self, level): self._rec("set_brightness", level); self.brightness = level

    def launch(self, exe):
        self._rec("launch", exe)
        if self.launch_starts_process:
            self.running.add(exe.lower())

    def process_running(self, name):
        n = name.lower()
        return n in self.running or (n + ".exe") in self.running

    def open_url(self, url): self._rec("open_url", url); return True
    def open_folder(self, path): self._rec("open_folder", path)

    def close_app_polite(self, exe):
        self._rec("close_app", exe)
        self.running.discard(exe.lower())
        return True

    def kill_process(self, name):
        self._rec("kill", name)
        n = name.lower()
        hit = {r for r in self.running if r in (n, n + ".exe")}
        self.running -= hit
        return len(hit)

    def clipboard_get(self): return self.clip
    def clipboard_set(self, text): self._rec("clip_set"); self.clip = text

    def screenshot(self, path):
        self._rec("screenshot", path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\nFAKE")
        return True

    def lock(self): self._rec("lock")
    def sleep(self): self._rec("sleep")

    def shutdown(self, delay, restart=False):
        self._rec("shutdown", delay, restart)
        self.pending_shutdown = (delay, restart)

    def abort_shutdown(self):
        self._rec("abort_shutdown")
        had = self.pending_shutdown is not None
        self.pending_shutdown = None
        return had

    def media_key(self, action): self._rec("media", action)
    def type_text(self, text): self._rec("type", text); self.typed.append(text)
    def press_keys(self, keys): self._rec("keys", tuple(keys))
    def click(self, x, y, button="left"): self._rec("click", x, y, button)

    def net_counters(self):
        self.counters[0] += 125_000      # 1 Mbit sent per sample
        self.counters[1] += 1_250_000    # 10 Mbit received per sample
        return tuple(self.counters)
