"""
Global panic hotkey: Ctrl+Alt+Shift+Esc stops everything, even when the Igris window is not focused.

!! UNVERIFIED on real Windows (written without access to one). It uses the documented RegisterHotKey /
!! GetMessageW message loop. A failure here can never affect the rest of Igris: it runs on its own thread and
!! every error is caught and logged. On other platforms it reports "unsupported" and does nothing.
"""
from __future__ import annotations

import logging
import os
import threading

log = logging.getLogger("igris.hotkey")

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x0001, 0x0002, 0x0004, 0x4000
VK_ESCAPE, WM_HOTKEY, WM_QUIT = 0x1B, 0x0312, 0x0012


class PanicHotkey:
    def __init__(self, on_panic):
        self.on_panic = on_panic
        self.registered = threading.Event()
        self.error: str | None = None
        self._tid: int | None = None
        self._thread: threading.Thread | None = None

    @property
    def supported(self) -> bool:
        return os.name == "nt"

    def start(self) -> bool:
        if not self.supported:
            self.error = "global hotkeys are only implemented for Windows"
            return False
        self._thread = threading.Thread(target=self._loop, daemon=True, name="panic-hotkey")
        self._thread.start()
        self.registered.wait(2.0)
        return self.registered.is_set()

    def _loop(self):
        try:
            import ctypes
            from ctypes import wintypes
            u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
            self._tid = k32.GetCurrentThreadId()
            if not u32.RegisterHotKey(None, 1, MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT, VK_ESCAPE):
                self.error = "another program already uses Ctrl+Alt+Shift+Esc"
                log.warning("panic hotkey not registered: %s", self.error)
                return
            self.registered.set()
            msg = wintypes.MSG()
            while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    try:
                        self.on_panic()
                    except Exception:
                        log.exception("panic callback failed")
            u32.UnregisterHotKey(None, 1)
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            log.error("panic hotkey failed: %s", self.error)

    def stop(self):
        if self.supported and self._tid:
            try:
                import ctypes
                ctypes.windll.user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            except Exception:
                pass
