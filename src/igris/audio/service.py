"""
Voice service: the ONE owner of the microphone.

v1 opened the microphone from two threads at once (wake-word loop + button). Here exactly one capture stream
exists; the wake-word path and any future push-to-talk path read the same frames.

Flow: frames -> EnergyVAD -> utterance -> (muted while we speak) -> STT -> hallucination filter ->
      wake word ("arise ...") -> agent turn with source="voice".
Safety: voice turns can never approve a T3 action (enforced by the approval broker, not by this file).
"""
from __future__ import annotations

import logging
import queue
import threading
import time

import numpy as np

from ..events import EventBus
from .textfilters import find_wake_word, is_hallucination
from .vad import EnergyVAD

log = logging.getLogger("igris.voice")
AWAKE_SECONDS = 8.0           # after a bare "arise", the next utterance is treated as the command


class VoiceService:
    def __init__(self, agent, bus: EventBus, stt, tts, wake_word: str = "arise", language: str = "en",
                 frame_source=None, clock=time.monotonic):
        self.agent, self.bus, self.stt, self.tts = agent, bus, stt, tts
        self.wake, self.language, self._clock = wake_word.lower(), language, clock
        self.vad = EnergyVAD()
        self._frames: queue.Queue = queue.Queue(maxsize=400)
        self._source = frame_source
        self._awake_until = 0.0
        self._turns: set = set()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._stream = None
        self.heard: list[str] = []
        self.enabled = False

    # ── lifecycle ───────────────────────────────────────────────────────────
    def start(self):
        if self.enabled:
            return                                                  # idempotent: never a second capture stream
        self._stop.clear()
        try:
            if self._source is None and self._stream is None:
                self._open_stream()
        except Exception as e:                                      # no PortAudio, no microphone, device busy...
            self.enabled = False
            self._stream = None
            msg = f"Could not open the microphone: {e}"
            self.bus.publish("error", {"code": "mic_unavailable", "message": msg})
            raise RuntimeError(msg) from e
        self.enabled = True
        threading.Thread(target=self._warm, daemon=True, name="stt-load").start()
        for fn, name in ((self._work, "voice-work"), (self._speak_replies, "voice-replies")):
            t = threading.Thread(target=fn, daemon=True, name=name)
            t.start()
            self._threads.append(t)
        self._state()

    def stop(self):
        self.enabled = False
        self._stop.set()
        if self._stream is not None:
            try:
                self._stream.stop(); self._stream.close()
            except Exception:
                pass
            self._stream = None
        if hasattr(self.tts, "stop"):
            self.tts.stop()
        self._state()

    def _warm(self):
        try:
            self.stt.load()
        except Exception as e:
            self.bus.publish("error", {"code": "stt_unavailable", "message": f"Speech recognition could not start: {e}"})
            self.stop()

    def _open_stream(self):
        import sounddevice as sd
        def cb(indata, frames, t, status):                         # runs on the audio thread: do the minimum
            try:
                self._frames.put_nowait(indata[:, 0].copy())
            except queue.Full:
                pass
        self._stream = sd.InputStream(samplerate=16000, channels=1, dtype="float32", blocksize=self.vad.frame_len, callback=cb)
        self._stream.start()

    def _state(self):
        self.bus.publish("voice.state", {"enabled": self.enabled, "awake": self._clock() < self._awake_until})

    # ── processing (pure given a frame; unit-tested with synthetic audio) ────────
    def feed(self, frame: np.ndarray):
        self._frames.put(frame)

    def process_frame(self, frame: np.ndarray) -> str | None:
        if getattr(self.tts, "speaking", None) is not None and self.tts.speaking.is_set():
            self.vad._reset()                                      # do not listen to ourselves
            return None
        utt = self.vad.process(frame)
        return self.handle_utterance(utt) if utt is not None else None

    def handle_utterance(self, audio: np.ndarray) -> str | None:
        try:
            text = self.stt.transcribe(audio)
        except Exception as e:
            log.error("transcription failed: %s", e)
            return None
        if not text or is_hallucination(text, language=self.language):
            return None
        self.heard.append(text)
        self.bus.publish("voice.heard", {"text": text})
        found, command = find_wake_word(text, self.wake)
        awake = self._clock() < self._awake_until
        if found and not command:
            self._awake_until = self._clock() + AWAKE_SECONDS
            self._state()
            return None
        if found or awake:
            self._awake_until = 0.0
            cmd = command if found else text
            if cmd.strip():
                tid = self.agent.submit(cmd, source="voice")
                self._turns.add(tid)
                self._state()
                return cmd
        return None                                                # speech without the wake word is ignored

    def _work(self):
        while not self._stop.is_set():
            try:
                frame = self._frames.get(timeout=0.3)
            except queue.Empty:
                continue
            try:
                self.process_frame(frame)
            except Exception:
                log.exception("voice frame failed")

    def _speak_replies(self):
        sub = self.bus.subscribe()
        try:
            while not self._stop.is_set():
                ev = sub.get(0.5)
                if ev and ev["type"] == "chat.message" and ev["data"].get("role") == "assistant" \
                        and ev["data"].get("turn_id") in self._turns:
                    self._turns.discard(ev["data"]["turn_id"])
                    self.tts.speak(ev["data"]["text"])               # the code-generated result, not the model's claim
        finally:
            sub.close()
