"""
Windows adapter.

!! UNVERIFIED on real hardware: this file was written without access to a Windows machine.
!! Run `python -m igris selftest` on your PC. It exercises every method with read-back and restores
!! the previous state, and prints PASS/FAIL per method.
"""
from __future__ import annotations

import os
import subprocess
import time
import webbrowser

from .base import Adapter

_VK = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1, "stop": 0xB2}
CREATE_NO_WINDOW = 0x08000000


class WindowsAdapter(Adapter):
    name = "windows"

    def thread_init(self) -> None:
        """pycaw / WMI use COM, which must be initialised on the thread that uses it (the executor's one worker)."""
        try:
            import comtypes
            comtypes.CoInitialize()
        except Exception:
            pass

    # ── audio (pycaw; works with old and new pycaw versions) ─────────────────
    def _endpoint(self):
        from ctypes import POINTER, cast
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        speakers = AudioUtilities.GetSpeakers()
        if hasattr(speakers, "EndpointVolume"):                     # newer pycaw returns a wrapper
            return speakers.EndpointVolume
        iface = speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        return cast(iface, POINTER(IAudioEndpointVolume))

    def get_volume(self) -> int:
        return round(self._endpoint().GetMasterVolumeLevelScalar() * 100)

    def set_volume(self, level: int) -> None:
        self._endpoint().SetMasterVolumeLevelScalar(max(0, min(100, level)) / 100.0, None)

    def get_mute(self) -> bool:
        return bool(self._endpoint().GetMute())

    def set_mute(self, muted: bool) -> None:
        self._endpoint().SetMute(1 if muted else 0, None)

    # ── display ─────────────────────────────────────────────────────────────
    def get_brightness(self):
        try:
            import screen_brightness_control as sbc
            v = sbc.get_brightness()
            return int(v[0] if isinstance(v, list) else v)
        except Exception:
            return None

    def set_brightness(self, level: int) -> None:
        import screen_brightness_control as sbc
        sbc.set_brightness(max(0, min(100, level)))

    # ── launching ───────────────────────────────────────────────────────────
    def launch(self, exe: str) -> None:
        try:
            os.startfile(exe)                                        # honours App Paths registrations
        except OSError:
            subprocess.Popen([exe], shell=False, creationflags=CREATE_NO_WINDOW)

    def open_url(self, url: str) -> bool:
        return bool(webbrowser.open(url))

    def open_folder(self, path: str) -> None:
        os.startfile(path)

    def close_app_polite(self, exe: str) -> bool:
        r = subprocess.run(["taskkill", "/IM", os.path.basename(exe)], capture_output=True,
                           creationflags=CREATE_NO_WINDOW)
        return r.returncode == 0

    # ── clipboard (ctypes; 64-bit safe signatures) ───────────────────────────
    def _clip_api(self):
        import ctypes
        from ctypes import wintypes
        u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
        u32.OpenClipboard.argtypes = [wintypes.HWND]
        u32.GetClipboardData.argtypes = [wintypes.UINT]
        u32.GetClipboardData.restype = wintypes.HANDLE
        u32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        u32.SetClipboardData.restype = wintypes.HANDLE
        k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        k32.GlobalAlloc.restype = wintypes.HGLOBAL
        k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        k32.GlobalLock.restype = ctypes.c_void_p
        k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        return ctypes, u32, k32

    def _open_clipboard(self, u32):
        for _ in range(10):
            if u32.OpenClipboard(None):
                return
            time.sleep(0.05)
        raise RuntimeError("Could not open the clipboard (another app is holding it).")

    def clipboard_get(self) -> str:
        ctypes, u32, k32 = self._clip_api()
        self._open_clipboard(u32)
        try:
            h = u32.GetClipboardData(13)                              # CF_UNICODETEXT
            if not h:
                return ""
            p = k32.GlobalLock(h)
            try:
                return ctypes.wstring_at(p) if p else ""
            finally:
                k32.GlobalUnlock(h)
        finally:
            u32.CloseClipboard()

    def clipboard_set(self, text: str) -> None:
        ctypes, u32, k32 = self._clip_api()
        data = (text + "\0").encode("utf-16-le")
        self._open_clipboard(u32)
        try:
            u32.EmptyClipboard()
            h = k32.GlobalAlloc(0x0002, len(data))                    # GMEM_MOVEABLE
            p = k32.GlobalLock(h)
            ctypes.memmove(p, data, len(data))
            k32.GlobalUnlock(h)
            if not u32.SetClipboardData(13, h):
                raise RuntimeError("SetClipboardData failed")
        finally:
            u32.CloseClipboard()

    # ── screen / power ──────────────────────────────────────────────────────
    def screenshot(self, path: str) -> bool:
        try:
            import mss
            with mss.mss() as s:
                s.shot(output=path)
            return os.path.exists(path)
        except ImportError:
            from PIL import ImageGrab
            ImageGrab.grab(all_screens=True).save(path)
            return os.path.exists(path)

    def lock(self) -> None:
        import ctypes
        ctypes.windll.user32.LockWorkStation()

    def sleep(self) -> None:
        import ctypes
        import threading
        # SetSuspendState does not return until the PC wakes up again, so never call it on the worker thread.
        threading.Thread(target=lambda: ctypes.windll.powrprof.SetSuspendState(0, 0, 0), daemon=True, name="suspend").start()

    def shutdown(self, delay: int, restart: bool = False) -> None:
        subprocess.run(["shutdown", "/r" if restart else "/s", "/t", str(int(delay))],
                       check=True, creationflags=CREATE_NO_WINDOW)

    def abort_shutdown(self) -> bool:
        return subprocess.run(["shutdown", "/a"], capture_output=True,
                              creationflags=CREATE_NO_WINDOW).returncode == 0

    # ── input ───────────────────────────────────────────────────────────────
    def media_key(self, action: str) -> None:
        import ctypes
        vk = _VK[action]
        ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
        ctypes.windll.user32.keybd_event(vk, 0, 2, 0)

    def _gui(self):
        import pyautogui
        pyautogui.FAILSAFE = True                                      # mouse to a corner aborts
        return pyautogui

    def type_text(self, text: str) -> None:
        time.sleep(0.3)
        self._gui().write(text, interval=0.02)

    def press_keys(self, keys: list) -> None:
        self._gui().hotkey(*keys)

    def click(self, x: int, y: int, button: str = "left") -> None:
        self._gui().click(x, y, button=button)
