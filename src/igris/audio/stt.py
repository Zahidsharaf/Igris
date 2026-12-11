"""
Speech-to-text with faster-whisper (local, CPU int8 by default).

!! UNVERIFIED on real hardware (written without a microphone or the model files).
Design choices that fix v1's failures:
  * audio is passed as a float32 numpy array: NO ffmpeg dependency for live speech
  * language is pinned (default English) so noise cannot be "transcribed" as Korean/Portuguese
  * segments with a high no-speech probability or very low confidence are dropped, then the text goes through
    textfilters.is_hallucination()
  * the model loads in the background; the UI never waits for it
"""
from __future__ import annotations

import logging
import threading

import numpy as np

from .textfilters import is_hallucination

log = logging.getLogger("igris.stt")


class WhisperSTT:
    def __init__(self, model: str = "base", language: str = "en", device: str = "cpu", compute_type: str = "int8"):
        self.model_name, self.language, self.device, self.compute_type = model, language, device, compute_type
        self._model = None
        self._lock = threading.Lock()
        self.ready = threading.Event()
        self.error: str | None = None

    def load(self):
        with self._lock:
            if self._model is not None:
                return
            try:
                from faster_whisper import WhisperModel
                self._model = WhisperModel(self.model_name, device=self.device, compute_type=self.compute_type)
                self.ready.set()
                log.info("speech model '%s' ready", self.model_name)
            except Exception as e:                         # missing package, no network for the first download, ...
                self.error = f"{type(e).__name__}: {e}"
                log.error("speech model failed to load: %s", self.error)
                raise

    def transcribe(self, audio: np.ndarray) -> str:
        """Returns the cleaned transcript, or '' if it looks like noise."""
        self.load()
        segments, _ = self._model.transcribe(
            audio.astype(np.float32), language=self.language, beam_size=1, vad_filter=False,
            condition_on_previous_text=False, no_speech_threshold=0.6, temperature=0.0)
        parts = []
        for s in segments:
            if s.no_speech_prob > 0.6 and s.avg_logprob < -1.0:
                continue
            if is_hallucination(s.text, avg_logprob=s.avg_logprob, no_speech_prob=s.no_speech_prob, language=self.language):
                continue
            parts.append(s.text.strip())
        text = " ".join(parts).strip()
        return "" if is_hallucination(text, language=self.language) else text
