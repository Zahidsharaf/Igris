"""
Tool declarations: name, schema, risk tier, flags. Used by the policy engine, the LLM layer (as the
function-calling schema) and the executor. Implementations live in tools/impl.py (executor side only).

Tiers:  T0 read-only | T1 reversible tweak | T2 recoverable change | T3 destructive / external effect
        T4 critical (never enabled in this version)
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ..schema import Schema, Str, Int, Num, Bool, Enum, ListOf


class _Safe(dict):
    def __missing__(self, k):
        return "?"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    tier: int
    schema: Schema
    fmt: str = ""                       # human-readable summary template, e.g. "Set volume to {level}%"
    untrusted_output: bool = False      # output may carry attacker-controlled text -> taints the turn
    undoable: bool = False
    needs_injection: bool = False       # keyboard / mouse control: off unless explicitly enabled
    internal: bool = False              # runs inside the core (memory, reminders), not in the executor
    timeout: float = 15.0

    def describe(self, args: dict) -> str:
        try:
            return (self.fmt or self.name).format_map(_Safe(args or {}))
        except Exception:
            return self.name

    def llm_tool(self) -> dict:
        return {"name": self.name, "description": f"[T{self.tier}] {self.description}",
                "parameters": self.schema.json_schema()}


def _t(name, description, tier, fields=None, **kw) -> ToolSpec:
    return ToolSpec(name, description, tier, Schema(fields or {}), **kw)


_LEVEL = lambda d: Int(d, min=0, max=100)

_SPECS = [
    # ── T0: read-only ──────────────────────────────────────────────────────────
    _t("get_time", "Current local date and time.", 0, fmt="Read the time", internal=True),
    _t("system_stats", "CPU, memory, disk, battery and uptime.", 0, fmt="Read system stats"),
    _t("network_speed", "Measure current network download/upload speed over a few seconds.", 0,
       {"seconds": Int("Sampling time in seconds", required=False, default=1, min=1, max=5)},
       fmt="Measure network speed", timeout=12),
    _t("list_processes", "Top running processes.", 0,
       {"limit": Int("How many", required=False, default=10, min=1, max=30),
        "sort": Enum(["cpu", "memory"], "Sort order", required=False, default="memory")},
       fmt="List top {limit} processes", untrusted_output=True, timeout=10),
    _t("search_files", "Find files by name inside the allowed folders.", 0,
       {"query": Str("Part of the file name", max_len=100),
        "folder": Str("Folder to search (default: all allowed folders)", required=False, argkind="path")},
       fmt="Search files for '{query}'", untrusted_output=True, timeout=12),
    _t("list_folder", "List the entries of an allowed folder.", 0,
       {"path": Str("Folder path", argkind="path")}, fmt="List folder {path}", untrusted_output=True),
    _t("read_file", "Read a text file from an allowed folder.", 0,
       {"path": Str("File path", argkind="read_path"),
        "max_chars": Int("Maximum characters", required=False, default=4000, min=100, max=20000)},
       fmt="Read file {path}", untrusted_output=True),
    _t("clipboard_get", "Read the clipboard text (it may hold passwords, so this asks first).", 2,
       fmt="Read the clipboard (it may contain private data)", untrusted_output=True),
    _t("recall", "Search the user's stored memory.", 0,
       {"query": Str("What to look for", max_len=200)}, fmt="Search memory for '{query}'", internal=True),
    _t("list_reminders", "List pending reminders.", 0, fmt="List reminders", internal=True),

    # ── T1: reversible tweaks ───────────────────────────────────────────────────
    _t("set_volume", "Set the master volume (0-100).", 1, {"level": _LEVEL("Volume percent")},
       fmt="Set volume to {level}%", undoable=True),
    _t("adjust_volume", "Raise or lower the volume by a delta (-50..50).", 1,
       {"delta": Int("Change in percent", min=-50, max=50)}, fmt="Change volume by {delta}%", undoable=True),
    _t("set_mute", "Mute or unmute the speakers.", 1, {"muted": Bool("true to mute, false to unmute")},
       fmt="Set mute = {muted}", undoable=True),
    _t("set_brightness", "Set screen brightness (0-100).", 1, {"level": _LEVEL("Brightness percent")},
       fmt="Set brightness to {level}%", undoable=True),
    _t("open_app", "Open an allowlisted application by its name.", 1,
       {"name": Str("Application name, e.g. chrome", max_len=60, argkind="app")}, fmt="Open app {name}"),
    _t("open_site", "Open an allowlisted website by name (e.g. youtube).", 1,
       {"name": Str("Site name", max_len=40, argkind="site")}, fmt="Open site {name}"),
    _t("open_url", "Open an https:// address in the default browser.", 1,
       {"url": Str("Full https URL", max_len=2000, argkind="url")}, fmt="Open {url}"),
    _t("open_folder", "Open an allowed folder in Explorer.", 1,
       {"path": Str("Folder path", argkind="path")}, fmt="Open folder {path}"),
    _t("media_control", "Media key: play/pause, next, previous, stop.", 1,
       {"action": Enum(["play_pause", "next", "previous", "stop"], "Key")}, fmt="Media: {action}"),
    _t("lock_screen", "Lock the workstation.", 1, fmt="Lock the screen"),
    _t("cancel_shutdown", "Cancel a pending shutdown or restart.", 1, fmt="Cancel pending shutdown"),
    _t("set_reminder", "Set a reminder that fires after N minutes.", 1,
       {"text": Str("What to remind", max_len=200), "in_minutes": Num("Minutes from now", min=0.1, max=1440)},
       fmt="Remind in {in_minutes} min: {text}", internal=True, undoable=True),
    _t("cancel_reminder", "Cancel a reminder by id.", 1, {"id": Str("Reminder id", max_len=40)},
       fmt="Cancel reminder {id}", internal=True),

    # ── T2: recoverable changes ──────────────────────────────────────────────────
    _t("create_folder", "Create a folder inside an allowed folder.", 2,
       {"path": Str("New folder path", argkind="path_new")}, fmt="Create folder {path}", undoable=True),
    _t("create_file", "Create a new text file (never overwrites).", 2,
       {"path": Str("New file path", argkind="path_new"),
        "content": Str("Text content", required=False, default="", max_len=20000)},
       fmt="Create file {path}", undoable=True),
    _t("move_path", "Move a file or folder inside the allowed folders.", 2,
       {"source": Str("Existing path", argkind="path"), "dest": Str("New path", argkind="path_new")},
       fmt="Move {source} -> {dest}", undoable=True),
    _t("rename_path", "Rename a file or folder (same location).", 2,
       {"path": Str("Existing path", argkind="path"), "new_name": Str("New name only", max_len=120)},
       fmt="Rename {path} to {new_name}", undoable=True),
    _t("polite_close_app", "Ask an allowlisted application to close (it may prompt to save).", 2,
       {"name": Str("Application name", max_len=60, argkind="app")}, fmt="Close app {name}"),
    _t("set_clipboard", "Replace the clipboard text.", 2, {"text": Str("Text", max_len=5000)},
       fmt="Set the clipboard", undoable=True),
    _t("take_screenshot", "Save a screenshot into the Pictures/Igris folder.", 2, fmt="Take a screenshot",
       undoable=True),
    _t("sleep_pc", "Put the computer to sleep.", 2, fmt="Put the PC to sleep"),
    _t("remember", "Store a fact the USER explicitly asked to remember.", 2,
       {"text": Str("The fact, in the user's words", max_len=500),
        "category": Enum(["profile", "preference", "note", "task"], "Category", required=False, default="note")},
       fmt="Remember: {text}", internal=True, undoable=True),

    # ── T3: destructive or external effect ───────────────────────────────────────
    _t("delete_path", "Move a file or folder to the Igris trash (restorable).", 3,
       {"path": Str("Path to delete", argkind="path")}, fmt="DELETE (to trash): {path}", undoable=True),
    _t("shutdown", "Shut the computer down after a countdown.", 3,
       {"delay_seconds": Int("Countdown seconds", required=False, default=30, min=15, max=300)},
       fmt="SHUT DOWN in {delay_seconds}s", undoable=True),
    _t("restart", "Restart the computer after a countdown.", 3,
       {"delay_seconds": Int("Countdown seconds", required=False, default=30, min=15, max=300)},
       fmt="RESTART in {delay_seconds}s", undoable=True),
    _t("kill_process", "Force-terminate a running process by name.", 3,
       {"name": Str("Process name", max_len=64, argkind="process")}, fmt="FORCE-KILL process {name}"),
    _t("run_script", "Run an allowlisted Python script.", 3,
       {"path": Str("Script path", argkind="script")}, fmt="RUN script {path}", timeout=60,
       untrusted_output=True),
    _t("forget", "Permanently delete stored memories matching a query.", 3,
       {"query": Str("What to forget", max_len=200)}, fmt="FORGET memories matching '{query}'", internal=True),
    _t("empty_trash", "Permanently delete everything in the Igris trash.", 3, fmt="EMPTY the trash (permanent)"),
    _t("type_text", "Type text into the focused window (keyboard control).", 3,
       {"text": Str("Text to type", max_len=300)}, fmt="TYPE into the active window: {text}",
       needs_injection=True),
    _t("press_keys", "Press a key combination (keyboard control).", 3,
       {"keys": ListOf(Str(max_len=20), "Keys, e.g. ['ctrl','c']", max_items=4)},
       fmt="PRESS keys {keys}", needs_injection=True),
    _t("click", "Click at screen coordinates (mouse control).", 3,
       {"x": Int("X", min=0, max=20000), "y": Int("Y", min=0, max=20000),
        "button": Enum(["left", "right", "middle"], "Button", required=False, default="left")},
       fmt="CLICK {button} at ({x},{y})", needs_injection=True),
]

TOOLS: dict[str, ToolSpec] = {s.name: s for s in _SPECS}


def get_spec(name: str) -> Optional[ToolSpec]:
    return TOOLS.get(name)


def llm_tools(exclude: set[str] | None = None) -> list[dict]:
    ex = exclude or set()
    return [s.llm_tool() for s in TOOLS.values() if s.name not in ex]
