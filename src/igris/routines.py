"""User-editable routines ("modes"). Each step is an ordinary tool call and goes through the policy engine."""
from __future__ import annotations

import json
import logging
from pathlib import Path

from .tools.specs import TOOLS
from .util import atomic_write

log = logging.getLogger("igris.routines")

DEFAULT_ROUTINES = {
    "night":   {"description": "Dim the screen and lower the volume", "steps": [
        {"tool": "set_brightness", "args": {"level": 25}}, {"tool": "set_volume", "args": {"level": 15}}]},
    "work":    {"description": "Editor and browser, moderate volume", "steps": [
        {"tool": "set_volume", "args": {"level": 30}}, {"tool": "open_app", "args": {"name": "vscode"}},
        {"tool": "open_app", "args": {"name": "chrome"}}]},
    "study":   {"description": "Quiet, with Wikipedia open", "steps": [
        {"tool": "set_volume", "args": {"level": 15}}, {"tool": "open_site", "args": {"name": "wikipedia"}}]},
    "gaming":  {"description": "Loud and bright, Steam open", "steps": [
        {"tool": "set_volume", "args": {"level": 70}}, {"tool": "set_brightness", "args": {"level": 90}},
        {"tool": "open_app", "args": {"name": "steam"}}]},
    "present": {"description": "Bright screen, moderate volume", "steps": [
        {"tool": "set_brightness", "args": {"level": 100}}, {"tool": "set_volume", "args": {"level": 50}}]},
    "stream":  {"description": "Music app open, moderate volume", "steps": [
        {"tool": "set_volume", "args": {"level": 40}}, {"tool": "open_app", "args": {"name": "spotify"}}]},
    "end_day": {"description": "Quiet the machine and lock it", "steps": [
        {"tool": "set_volume", "args": {"level": 20}}, {"tool": "lock_screen", "args": {}}]},
}


def valid_routine(r) -> str | None:
    if not isinstance(r, dict) or not isinstance(r.get("steps"), list) or not 1 <= len(r["steps"]) <= 20:
        return "a routine needs 1-20 steps"
    for i, s in enumerate(r["steps"]):
        if not isinstance(s, dict) or s.get("tool") not in TOOLS or not isinstance(s.get("args", {}), dict):
            return f"step {i + 1}: unknown tool or bad arguments"
    return None


class RoutineStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        if not self.path.exists():
            self.save(DEFAULT_ROUTINES)

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception as e:
            log.error("routines unreadable (%s); using defaults", e)
            return dict(DEFAULT_ROUTINES)
        return {k: v for k, v in data.items() if isinstance(k, str) and valid_routine(v) is None}

    def save(self, routines: dict):
        atomic_write(self.path, json.dumps(routines, indent=2), 0o600)

    def get(self, name: str) -> dict | None:
        return self.load().get(name)
