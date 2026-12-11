"""Pure text logic for the voice path (fully unit-tested): hallucination filtering and wake-word handling."""
from __future__ import annotations

import difflib
import re

# Phrases speech models invent from silence / room noise. v1 turned noise into Korean, Portuguese and
# "Why'd you need a mother?"; these filters exist so that can never reach the command pipeline.
HALLUCINATIONS = {
    "thanks for watching", "thank you for watching", "thank you", "thanks", "bye", "bye bye", "you", "so", "okay", "oh",
    "subscribe", "please subscribe", "like and subscribe", "see you next time", "see you in the next video",
    "subtitles by the amara.org community", "music", "applause", "silence", "the end", "mbc", "hmm", "uh", "um",
}
_BRACKETS = re.compile(r"[\[\(\*♪].*?[\]\)\*♪]")


def normalize(text: str) -> str:
    t = _BRACKETS.sub(" ", text.lower())
    return re.sub(r"[^\w\s']", " ", t).strip()


def is_hallucination(text: str, *, avg_logprob: float | None = None, no_speech_prob: float | None = None,
                     language: str = "en") -> bool:
    t = normalize(text)
    if len(t) < 2 or t in HALLUCINATIONS:
        return True
    letters = [c for c in text if c.isalpha()]
    if letters and language == "en":
        if any(ord(c) > 0x024F for c in letters):           # English pinned, yet Hangul/Arabic/CJK/Cyrillic appeared:
            return True                                    # that is the model inventing text from noise (seen in v1)
    words = t.split()
    if len(words) >= 5 and len(set(words)) <= max(1, len(words) // 4):
        return True                                        # "I I I I I I" loops
    if no_speech_prob is not None and avg_logprob is not None and no_speech_prob > 0.6 and avg_logprob < -1.0:
        return True
    if avg_logprob is not None and avg_logprob < -1.6:
        return True
    return False


_VARIANTS = ("arise", "a rise", "arize", "arice", "uh rise")


def find_wake_word(text: str, wake: str = "arise") -> tuple[bool, str]:
    """Returns (heard, command_after_wake_word). Matches only at the START of the utterance."""
    t = normalize(text)
    if not t:
        return False, ""
    words = t.split()
    cands = [(wake,)] + [tuple(v.split()) for v in _VARIANTS] if wake == "arise" else [(wake,)]
    for variant in cands:
        n = len(variant)
        head = " ".join(words[:n])
        if head == " ".join(variant):
            return True, " ".join(words[n:])
    first = words[0]
    # len>=5 keeps ordinary words such as "rise" (ratio 0.89 to "arise") from waking the assistant
    if len(first) >= 5 and difflib.SequenceMatcher(None, first, wake).ratio() >= 0.8:     # "arized", "arises"
        return True, " ".join(words[1:])
    return False, ""
