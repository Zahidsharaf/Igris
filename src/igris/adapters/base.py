"""
OS adapter interface. All platform-specific behaviour lives behind this class so the safety logic can be
tested with a fake. Cross-platform pieces (statistics, process list, network counters) use psutil here.
"""
from __future__ import annotations

import time

from ..errors import NotSupported


class Adapter:
    name = "base"

    def thread_init(self) -> None:
        """Called once on the executor's worker thread before any tool runs (Windows: CoInitialize)."""

    # ── cross-platform, psutil-backed ───────────────────────────────────────
    def stats(self) -> dict:
        import os
        import psutil
        out = {"cpu_percent": psutil.cpu_percent(interval=0.3), "cpu_count": psutil.cpu_count(),
               "mem_percent": psutil.virtual_memory().percent,
               "mem_used_gb": round(psutil.virtual_memory().used / 1e9, 2),
               "mem_total_gb": round(psutil.virtual_memory().total / 1e9, 2),
               "uptime_hours": round((time.time() - psutil.boot_time()) / 3600, 1)}
        try:
            du = psutil.disk_usage(os.path.abspath(os.sep))
            out.update(disk_percent=du.percent, disk_free_gb=round(du.free / 1e9, 1))
        except Exception:
            pass
        try:
            b = psutil.sensors_battery()
            if b is not None:
                out.update(battery_percent=round(b.percent), battery_plugged=bool(b.power_plugged))
        except Exception:
            pass
        return out

    def net_counters(self) -> tuple[int, int]:
        import psutil
        c = psutil.net_io_counters()
        return c.bytes_sent, c.bytes_recv

    def processes(self, limit: int = 10, sort: str = "memory") -> list[dict]:
        import psutil
        rows = []
        for p in psutil.process_iter(["pid", "name", "memory_info", "cpu_percent"]):
            try:
                mi = p.info.get("memory_info")
                rows.append({"pid": p.info["pid"], "name": p.info.get("name") or "?",
                             "mem_mb": round((mi.rss if mi else 0) / 1e6, 1),
                             "cpu": p.info.get("cpu_percent") or 0.0})
            except Exception:
                continue
        rows.sort(key=lambda r: r["cpu"] if sort == "cpu" else r["mem_mb"], reverse=True)
        return rows[:limit]

    def process_running(self, name: str) -> bool:
        import psutil
        n = name.lower()
        n2 = n if n.endswith(".exe") else n + ".exe"
        for p in psutil.process_iter(["name"]):
            try:
                pn = (p.info.get("name") or "").lower()
                if pn in (n, n2):
                    return True
            except Exception:
                continue
        return False

    def kill_process(self, name: str) -> int:
        import psutil
        n = name.lower()
        n2 = n if n.endswith(".exe") else n + ".exe"
        killed = 0
        for p in psutil.process_iter(["name"]):
            try:
                if (p.info.get("name") or "").lower() in (n, n2):
                    p.kill()
                    killed += 1
            except Exception:
                continue
        return killed

    # ── platform-specific: override in subclasses ───────────────────────────
    def _ns(self, what: str):
        raise NotSupported(f"{what} is not supported by the '{self.name}' adapter on this system.")

    def get_volume(self) -> int: self._ns("Reading volume")
    def set_volume(self, level: int) -> None: self._ns("Setting volume")
    def get_mute(self) -> bool: self._ns("Reading mute state")
    def set_mute(self, muted: bool) -> None: self._ns("Setting mute")
    def get_brightness(self): return None
    def set_brightness(self, level: int) -> None: self._ns("Setting brightness")
    def launch(self, exe: str) -> None: self._ns("Launching applications")
    def open_url(self, url: str) -> bool: self._ns("Opening URLs")
    def open_folder(self, path: str) -> None: self._ns("Opening folders")
    def close_app_polite(self, exe: str) -> bool: self._ns("Closing applications")
    def clipboard_get(self) -> str: self._ns("Clipboard access")
    def clipboard_set(self, text: str) -> None: self._ns("Clipboard access")
    def screenshot(self, path: str) -> bool: self._ns("Screenshots")
    def lock(self) -> None: self._ns("Locking the screen")
    def sleep(self) -> None: self._ns("Sleep")
    def shutdown(self, delay: int, restart: bool = False) -> None: self._ns("Shutdown")
    def abort_shutdown(self) -> bool: self._ns("Cancelling shutdown")
    def media_key(self, action: str) -> None: self._ns("Media keys")
    def type_text(self, text: str) -> None: self._ns("Keyboard control")
    def press_keys(self, keys: list) -> None: self._ns("Keyboard control")
    def click(self, x: int, y: int, button: str = "left") -> None: self._ns("Mouse control")
