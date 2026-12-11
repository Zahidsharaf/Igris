"""
Deterministic fast path for simple, unambiguous commands. No language model, no network, no cost, and it
keeps working when every provider is down. Anything it does not recognise goes to the model.
It only PROPOSES tool calls; the policy engine still decides.
"""
from __future__ import annotations

import os
import re
from typing import Callable

Call = tuple  # (tool_name, args)

_ONES = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                    "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * (i + 2) for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}
_W = (r"(?:" + "|".join(sorted(_ONES, key=len, reverse=True)) + r"|(?:" + "|".join(_TENS) + r")(?:[ -](?:one|two|three|four|five|six|seven|eight|nine))?"
      r"|(?:one |a )?hundred)")
_NUM = r"(\d{1,3}(?:\.\d+)?|" + _W + r")"
_UNITS = {"s": 1 / 60, "m": 1, "h": 60}


def to_num(s: str) -> float:
    """'30' -> 30.0, 'thirty five' -> 35.0, 'a hundred' -> 100.0 (digits or words, 0-100)."""
    t = s.strip().lower()
    if re.fullmatch(r"\d+(?:\.\d+)?", t):
        return float(t)
    if t in ("hundred", "a hundred", "one hundred"):
        return 100.0
    return float(sum(_TENS.get(w, _ONES.get(w, 0)) for w in re.split(r"[ -]", t)))


def normalize(text: str) -> str:
    t = text.strip().lower().replace("“", "").replace("”", "").replace('"', "")
    t = re.sub(r"^(hey |ok |okay )?(igris|arise)[,:]?\s+", "", t)
    t = re.sub(r"^(please |kindly )", "", t)
    t = re.sub(r"^(can|could|would|will) you( please)? ", "", t)
    t = re.sub(r"^(i want you to|i('d| would) like you to|i need you to) ", "", t)
    t = t.rstrip(" .!?,")
    t = re.sub(r"\s+(please|now|for me)$", "", t)
    return t.rstrip(" .!?,")


def _minutes(n, unit: str) -> float:
    return max(0.1, float(n) * _UNITS[unit[0]])


class IntentRouter:
    def __init__(self, apps: Callable[[], dict], sites: Callable[[], dict], folders: Callable[[], list]):
        self._apps, self._sites, self._folders = apps, sites, folders

    def match(self, text: str) -> list[Call] | None:
        t = normalize(text)
        if not t or len(t) > 300:
            return None
        for rx, fn in self._rules():
            m = rx.fullmatch(t)
            if m:
                r = fn(m)
                if r:
                    return r
        return None

    # ── rules ──────────────────────────────────────────────────────────────
    def _rules(self):
        R = lambda p: re.compile(p)
        return [
            (R(r"(?:what(?:'s| is) )?(?:the )?(?:current )?(?:time|date)(?: now| is it)?|what time is it|what day is it"),
             lambda m: [("get_time", {})]),
            (R(r"(?:system )?(?:stats|status)|how(?:'s| is) (?:the |my )?(?:computer|pc|system)(?: doing)?|"
               r"(?:cpu|ram|memory|disk)(?: usage| space)?|battery(?: level| status| percentage)?|how much battery(?: is left| do i have)?"),
             lambda m: [("system_stats", {})]),
            (R(r"(?:network|internet|net|wi-?fi) (?:speed|usage|traffic)|(?:how fast is|check) (?:my |the )?(?:internet|network)|bandwidth(?: usage)?"),
             lambda m: [("network_speed", {})]),
            (R(r"(?:list |show )?(?:running |top )?processes|what(?:'s| is) (?:running|using (?:my )?(?:cpu|memory|ram))"),
             lambda m: [("list_processes", {})]),
            (R(rf"(?:set )?(?:the )?(?:volume|sound)(?: to)? {_NUM} ?(?:%|percent)?"),
             lambda m: [("set_volume", {"level": int(to_num(m.group(1)))})] if to_num(m.group(1)) <= 100 else None),
            (R(rf"(?:turn |bring )?(?:the )?(?:volume|sound) (up|down)(?: by {_NUM})?"),
             lambda m: [("adjust_volume", {"delta": (1 if m.group(1) == "up" else -1) * int(to_num(m.group(2) or "10"))})]
             if to_num(m.group(2) or "10") <= 50 else None),
            (R(r"louder|turn it up"), lambda m: [("adjust_volume", {"delta": 10})]),
            (R(r"quieter|softer|turn it down"), lambda m: [("adjust_volume", {"delta": -10})]),
            (R(r"(un)?mute(?: the)?(?: sound| audio| volume| speakers)?|silence"),
             lambda m: [("set_mute", {"muted": m.group(1) is None})]),
            (R(rf"(?:set )?(?:the )?(?:screen )?brightness(?: to)? {_NUM} ?(?:%|percent)?"),
             lambda m: [("set_brightness", {"level": int(to_num(m.group(1)))})] if to_num(m.group(1)) <= 100 else None),
            (R(r"(?:open|launch|start|run) (?:the |my )?(.+)"), self._open),
            (R(r"(?:close|quit|exit) (?:the |my )?(.+?)(?: app| application| window)?"), self._close),
            (R(r"lock(?: the| my)?(?: screen| computer| pc)?|lock it"), lambda m: [("lock_screen", {})]),
            (R(r"(?:go to )?sleep|put (?:the |my )?(?:pc|computer|laptop) to sleep"), lambda m: [("sleep_pc", {})]),
            (R(r"(?:take (?:a )?)?(?:screenshot|screen ?shot|screen capture)"), lambda m: [("take_screenshot", {})]),
            (R(r"(?:what(?:'s| is) )?(?:on |in )?(?:my |the )?clipboard|read (?:my |the )?clipboard"),
             lambda m: [("clipboard_get", {})]),
            (R(r"cancel (?:the |my )?(?:shut ?down|restart|reboot)"), lambda m: [("cancel_shutdown", {})]),
            (R(r"shut ?down(?: (?:the |my )?(?:pc|computer|laptop))?"), lambda m: [("shutdown", {})]),
            (R(r"(?:restart|reboot)(?: (?:the |my )?(?:pc|computer|laptop))?"), lambda m: [("restart", {})]),
            (R(r"(?:play|pause|resume)(?: (?:the |my )?(?:music|media|song|video))?"), lambda m: [("media_control", {"action": "play_pause"})]),
            (R(r"(?:next|skip)(?: (?:song|track))?"), lambda m: [("media_control", {"action": "next"})]),
            (R(r"(?:previous|last) (?:song|track)|go back a (?:song|track)"), lambda m: [("media_control", {"action": "previous"})]),
            (R(rf"remind me (?:to |about |that )?(.+?),? (?:in|after) {_NUM} ?(seconds?|secs?|minutes?|mins?|hours?|hrs?)"),
             lambda m: [("set_reminder", {"text": m.group(1), "in_minutes": _minutes(to_num(m.group(2)), m.group(3))})]),
            (R(rf"(?:in|after) {_NUM} ?(seconds?|secs?|minutes?|mins?|hours?|hrs?),? remind me (?:to |about |that )?(.+)"),
             lambda m: [("set_reminder", {"text": m.group(3), "in_minutes": _minutes(to_num(m.group(1)), m.group(2))})]),
            (R(rf"(?:set |start )?(?:a )?timer(?: for)? {_NUM} ?(seconds?|secs?|minutes?|mins?|hours?|hrs?)"),
             lambda m: [("set_reminder", {"text": "Your timer has finished", "in_minutes": _minutes(to_num(m.group(1)), m.group(2))})]),
            (R(rf"(?:set |start )?(?:a )?{_NUM}[ -]?(seconds?|secs?|minutes?|mins?|hours?|hrs?)[ -]?timer"),
             lambda m: [("set_reminder", {"text": "Your timer has finished", "in_minutes": _minutes(to_num(m.group(1)), m.group(2))})]),
            (R(r"(?:list |show )?(?:my )?reminders"), lambda m: [("list_reminders", {})]),
            (R(r"remember (?:that )?(.+)"), lambda m: [("remember", {"text": m.group(1)})]),
            (R(r"forget (?:about |that )?(.+)"), lambda m: [("forget", {"query": m.group(1)})]),
            (R(r"what do you (?:remember|know) about (.+)|do you remember (.+)"),
             lambda m: [("recall", {"query": m.group(1) or m.group(2)})]),
            (R(r"(?:find|search for|look for|locate) (?:the |my )?(?:files?|documents?) (?:named |called |matching |with )?(.+)"),
             lambda m: [("search_files", {"query": m.group(1)})]),
        ]

    def _strip(self, s: str) -> str:
        s = s.strip()
        return re.sub(r"\s+(app|application|website|site|folder|program)$", "", s)

    def _open(self, m) -> list[Call] | None:
        raw = m.group(1).strip()
        if raw.startswith("https://") and " " not in raw:
            return [("open_url", {"url": raw})]
        name = self._strip(raw)
        if name in {k.lower() for k in self._apps()}:
            return [("open_app", {"name": name})]
        if name in {k.lower() for k in self._sites()}:
            return [("open_site", {"name": name})]
        for f in self._folders():
            if os.path.basename(f.rstrip("/\\")).lower() == name:
                return [("open_folder", {"path": f})]
        return None

    def _close(self, m) -> list[Call] | None:
        name = self._strip(m.group(1))
        if name in {k.lower() for k in self._apps()}:
            return [("polite_close_app", {"name": name})]
        return None
