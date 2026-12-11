"""
Text-to-speech through Windows' built-in voices (pyttsx3 / SAPI5), on one dedicated thread.

!! UNVERIFIED on real hardware. SAPI/COM objects must live on the thread that created them, so all
speaking happens on a single worker; callers just queue text.
"""
from __future__ import annotations

import logging
import queue
import re
import threading

log = logging.getLogger("igris.tts")


def speakable(text: str, limit: int = 400) -> str:
    """Text for the speaker is not the text on screen: no URLs, paths or markup read aloud."""
    t = re.sub(r"https?://\S+", "a link", text)
    t = re.sub(r"[A-Za-z]:\\[^\s]+|/[\w./\-]{12,}", "a path", t)
    t = re.sub(r"[`*_#<>|]", " ", t)
    return re.sub(r"\s+", " ", t).strip()[:limit]


class SapiTTS:
    def __init__(self):
        self._q: queue.Queue = queue.Queue()
        self.speaking = threading.Event()
        self._engine = None
        self._thread = threading.Thread(target=self._run, daemon=True, name="tts")
        self._thread.start()

    def _run(self):
        try:
            import pyttsx3
            self._engine = pyttsx3.init()
        except Exception as e:
            log.error("TTS unavailable: %s", e)
            return
        while True:
            text = self._q.get()
            if text is None:
                return
            try:
                self.speaking.set()
                self._engine.say(text)
                self._engine.runAndWait()
            except Exception as e:
                log.error("TTS failed: %s", e)
            finally:
                self.speaking.clear()

    def speak(self, text: str):
        t = speakable(text)
        if t:
            self._q.put(t)

    def stop(self):
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        try:
            if self._engine:
                self._engine.stop()
        except Exception:
            pass

    def close(self):
        self.stop()
        self._q.put(None)
