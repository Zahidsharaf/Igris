"""
Energy-based voice-activity detector (numpy only; deterministic and testable).

 * the noise floor is learned ONLY from fully quiet stretches (never from speech), so a long monologue cannot
   raise the floor and cut itself off
 * speech onset needs `min_speech` loud frames inside a sliding window, not consecutive ones: real speech has
   short dips between syllables
 * steady loudness (a fan, a hum) is recognised by its flat energy profile, discarded, and the floor is raised
   so the room stops triggering; real speech always modulates far more than that
 * the utterance ends after `end_silence` consecutive quiet frames or at `max_utterance_s`
"""
from __future__ import annotations

from collections import deque

import numpy as np

STEADY_FRAMES = 50          # ~1.5 s of frames
STEADY_CV = 0.10            # coefficient of variation below this = steady noise, not speech


class EnergyVAD:
    def __init__(self, sample_rate: int = 16000, frame_ms: int = 30, min_speech_ms: int = 300, end_silence_ms: int = 700,
                 max_utterance_s: float = 15.0, pre_roll_ms: int = 300, abs_min: float = 0.012, factor: float = 3.5):
        self.sr, self.frame_len = sample_rate, int(sample_rate * frame_ms / 1000)
        self.min_speech = max(1, min_speech_ms // frame_ms)
        self.end_silence = max(1, end_silence_ms // frame_ms)
        self.max_frames = int(max_utterance_s * 1000 / frame_ms)
        self.pre_frames = max(1, pre_roll_ms // frame_ms)
        self.abs_min, self.factor = abs_min, factor
        self.noise = 0.004
        self._reset()

    def _reset(self):
        self.active, self.silence, self.buf = False, 0, []
        self.recent = deque(maxlen=self.min_speech * 2)
        self.pre = deque(maxlen=self.pre_frames + self.min_speech * 2)
        self.hist = deque(maxlen=STEADY_FRAMES)

    @staticmethod
    def rms(frame: np.ndarray) -> float:
        return float(np.sqrt(np.mean(np.square(frame, dtype=np.float32)))) if len(frame) else 0.0

    @property
    def threshold(self) -> float:
        return max(self.abs_min, self.noise * self.factor)

    def process(self, frame: np.ndarray) -> np.ndarray | None:
        """Feed one frame; returns a complete utterance (float32) when speech ends, else None."""
        e = self.rms(frame)
        loud = e > self.threshold
        if not self.active:
            self.recent.append(loud)
            self.pre.append(frame)
            if not loud and not any(self.recent):
                self.noise = 0.9 * self.noise + 0.1 * e                      # learn the room only while it is quiet
            if sum(self.recent) >= self.min_speech:
                self.active, self.silence, self.buf = True, 0, list(self.pre)
                self.hist.clear()
                self.pre.clear()
            return None
        self.buf.append(frame)
        self.hist.append(e)
        self.silence = 0 if loud else self.silence + 1
        if len(self.hist) == STEADY_FRAMES:
            mean = float(np.mean(self.hist))
            if mean > 0 and float(np.std(self.hist)) / mean < STEADY_CV:
                self.noise = max(self.noise, mean)                           # a steady hum is the room, not a person
                self._reset()
                return None
        if self.silence >= self.end_silence or len(self.buf) >= self.max_frames:
            keep = len(self.buf) - max(0, self.silence - 3)                  # trim most of the trailing silence
            audio = np.concatenate(self.buf[:keep]).astype(np.float32)
            self._reset()
            return audio
        return None
