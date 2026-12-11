"""
Real system telemetry for the System page (psutil). Read-only, no side effects, so the core samples it
directly instead of going through the executor. Every number is measured; nothing is simulated.
"""
from __future__ import annotations

import threading
import time
from collections import deque


class Telemetry:
    def __init__(self, history: int = 90, clock=time.monotonic):
        self._clock, self._lock = clock, threading.Lock()
        self._last = None
        self.history = deque(maxlen=history)
        import psutil
        psutil.cpu_percent(interval=None)                        # prime the counter

    def sample(self) -> dict:
        import os
        import psutil
        now = self._clock()
        net = psutil.net_io_counters()
        with self._lock:
            down = up = 0.0
            if self._last:
                dt = max(0.05, now - self._last[0])
                down = max(0.0, (net.bytes_recv - self._last[2]) * 8 / 1e6 / dt)
                up = max(0.0, (net.bytes_sent - self._last[1]) * 8 / 1e6 / dt)
            self._last = (now, net.bytes_sent, net.bytes_recv)
            vm = psutil.virtual_memory()
            s = {"ts": time.time(), "cpu": psutil.cpu_percent(interval=None), "mem": vm.percent,
                 "mem_used_gb": round(vm.used / 1e9, 1), "mem_total_gb": round(vm.total / 1e9, 1),
                 "net_down_mbps": round(down, 2), "net_up_mbps": round(up, 2)}
            try:
                s["disk"] = psutil.disk_usage(os.path.abspath(os.sep)).percent
            except Exception:
                s["disk"] = None
            try:
                b = psutil.sensors_battery()
                s["battery"] = round(b.percent) if b else None
                s["plugged"] = bool(b.power_plugged) if b else None
            except Exception:
                s["battery"] = s["plugged"] = None
            self.history.append(s)
            return s

    def top_processes(self, limit: int = 8) -> list[dict]:
        import psutil
        rows = []
        for p in psutil.process_iter(["name", "memory_info"]):
            try:
                mi = p.info.get("memory_info")
                rows.append({"name": p.info.get("name") or "?", "mem_mb": round((mi.rss if mi else 0) / 1e6)})
            except Exception:
                continue
        rows.sort(key=lambda r: r["mem_mb"], reverse=True)
        return rows[:limit]
