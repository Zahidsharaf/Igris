"""Voice input/output. Heavy dependencies are imported lazily so the rest of Igris never needs them."""
from __future__ import annotations

import importlib


def availability(app) -> dict:
    missing, devices = [], []
    for mod, pkg in (("numpy", "numpy"), ("sounddevice", "sounddevice"), ("faster_whisper", "faster-whisper"), ("pyttsx3", "pyttsx3")):
        try:
            importlib.import_module(mod)
        except Exception as e:                                # includes OSError when PortAudio is missing
            missing.append({"package": pkg, "why": f"{type(e).__name__}: {e}"})
    if not any(m["package"] == "sounddevice" for m in missing):
        try:
            import sounddevice as sd
            devices = [d["name"] for d in sd.query_devices() if d.get("max_input_channels", 0) > 0]
        except Exception as e:
            missing.append({"package": "audio devices", "why": str(e)})
    v = getattr(app, "voice", None)
    return {"available": not missing and bool(devices), "missing": missing, "devices": devices[:8],
            "enabled": bool(v and v.enabled), "wake_word": app.settings.wake_word,
            "install": "python -m pip install sounddevice faster-whisper pyttsx3" if missing else ""}
