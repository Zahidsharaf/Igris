"""
Tool implementations. These run ONLY inside the executor process.
Every state-changing tool reads the state back afterwards and reports verified / unverified / failed.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from ..errors import NotSupported, PolicyDenied
from ..guards import Guard, check_path_syntax, is_within, resolved_path
from ..util import new_id, now_iso, truncate
from .result import ExecResult

R = ExecResult
SKIP_DIRS = {"node_modules", "__pycache__", ".git", "appdata", "$recycle.bin", "system volume information"}
_SECRET_ENV = re.compile(r"(?i)(key|token|secret|passw|credential|auth|cookie)|^IGRIS_")


class ExecContext:
    def __init__(self, adapter, guard: Guard, trash_dir: Path, clock=time.monotonic, sleep=time.sleep):
        self.adapter, self.guard, self.trash_dir = adapter, guard, Path(trash_dir)
        self.clock, self.sleep = clock, sleep
        self.trash_dir.mkdir(parents=True, exist_ok=True)

    def wait_until(self, pred, timeout=4.0, step=0.25) -> bool:
        end = self.clock() + timeout
        while True:
            if pred():
                return True
            if self.clock() >= end:
                return False
            self.sleep(step)


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


# ── T0 ──────────────────────────────────────────────────────────────────────────
def t_system_stats(c, a, r):
    s = c.adapter.stats()
    parts = [f"CPU {round(s['cpu_percent'])} percent", f"memory {round(s['mem_percent'])} percent"]
    if "disk_percent" in s:
        parts.append(f"disk {round(s['disk_percent'])} percent used")
    if "battery_percent" in s:
        parts.append(f"battery {s['battery_percent']} percent, " + ("charging" if s.get("battery_plugged") else "on battery"))
    text = "; ".join(parts)
    return R.verified(text[0].upper() + text[1:] + ".", s)


def t_network_speed(c, a, r):
    secs = a.get("seconds", 1)
    s0, r0 = c.adapter.net_counters()
    t0 = c.clock()
    c.sleep(secs)
    s1, r1 = c.adapter.net_counters()
    dt = max(0.05, c.clock() - t0)
    down, up = (r1 - r0) * 8 / 1e6 / dt, (s1 - s0) * 8 / 1e6 / dt
    return R.verified(f"Current traffic: download {down:.1f} megabits per second, upload {up:.1f}. "
                      "That is what this computer is using right now, not the maximum speed of the line.",
                      {"down_mbps": round(down, 2), "up_mbps": round(up, 2), "sampled_seconds": round(dt, 2)})


def t_list_processes(c, a, r):
    rows = c.adapter.processes(a.get("limit", 10), a.get("sort", "memory"))
    names = ", ".join(x["name"] for x in rows[:5])
    return R.verified(f"Top processes by {a.get('sort', 'memory')}: {names}.", {"processes": rows}, untrusted=True)


def t_search_files(c, a, r):
    roots = [r["folder"]] if r.get("folder") else list(c.guard.cfg.allowed_folders)
    allowed = list(c.guard.cfg.allowed_folders)
    q, hits, deadline = a["query"].lower(), [], c.clock() + 8
    timed_out = False
    for root in roots:
        if not os.path.isdir(root):
            continue
        for cur, dirs, files in os.walk(root):
            keep = []
            for d in dirs:
                full = os.path.join(cur, d)
                if d.lower() in SKIP_DIRS or d.startswith("."):
                    continue
                if not is_within(full, allowed):          # junction/symlink pointing outside: do not follow
                    continue
                keep.append(d)
            dirs[:] = keep
            for f in files:
                if q in f.lower():
                    hits.append(os.path.join(cur, f))
                    if len(hits) >= 20:
                        break
            if len(hits) >= 20:
                break
            if c.clock() > deadline:
                timed_out = True
                break
        if len(hits) >= 20 or timed_out:
            break
    if not hits:
        return R.verified(f"No files matching '{a['query']}' in the allowed folders."
                          + (" The search timed out." if timed_out else ""), {"files": [], "timed_out": timed_out}, untrusted=True)
    names = ", ".join(os.path.basename(h) for h in hits[:3])
    return R.verified(f"Found {len(hits)} file{'s' if len(hits) != 1 else ''}: {names}"
                      + (" and more." if len(hits) > 3 else "."), {"files": hits, "timed_out": timed_out}, untrusted=True)


def t_list_folder(c, a, r):
    p = r["path"]
    if not os.path.isdir(p):
        return R.failed("That is not a folder.")
    entries = []
    with os.scandir(p) as it:
        for e in sorted(it, key=lambda e: (not e.is_dir(), e.name.lower())):
            entries.append(e.name + ("/" if e.is_dir() else ""))
            if len(entries) >= 100:
                break
    return R.verified(f"{len(entries)} entries in {os.path.basename(p) or p}.", {"entries": entries}, untrusted=True)


def t_read_file(c, a, r):
    p = r["path"]
    if not os.path.isfile(p):
        return R.failed("That file does not exist.")
    if os.path.getsize(p) > 5_000_000:
        return R.failed("That file is larger than 5 MB.")
    with open(p, "rb") as f:
        head = f.read(2048)
        if b"\x00" in head:
            return R.failed("That looks like a binary file; I only read text files.")
        f.seek(0)
        text = f.read(a.get("max_chars", 4000) * 4).decode("utf-8", errors="replace")
    text = text[: a.get("max_chars", 4000)]
    return R.verified(f"Read {len(text)} characters from {os.path.basename(p)}.", {"text": text, "path": p}, untrusted=True)


def t_clipboard_get(c, a, r):
    t = c.adapter.clipboard_get() or ""
    return R.verified(f"The clipboard holds {len(t)} characters.", {"text": t[:4000], "length": len(t)}, untrusted=True)


# ── T1 ──────────────────────────────────────────────────────────────────────────
def _set_vol(c, level, label):
    prev = c.adapter.get_volume()
    c.adapter.set_volume(level)
    got = c.adapter.get_volume()
    if abs(got - level) <= 2:
        return R.verified(f"{label} {got} percent.", {"volume": got, "previous": prev}, {"op": "set_volume", "level": prev})
    return R.failed(f"I asked for {level} percent but the system reports {got} percent.", {"volume": got})


def t_set_volume(c, a, r):
    return _set_vol(c, a["level"], "Volume set to")


def t_adjust_volume(c, a, r):
    cur = c.adapter.get_volume()
    return _set_vol(c, _clamp(cur + a["delta"], 0, 100), "Volume is now")


def t_set_mute(c, a, r):
    prev = c.adapter.get_mute()
    c.adapter.set_mute(a["muted"])
    got = c.adapter.get_mute()
    if got == a["muted"]:
        return R.verified("Muted." if got else "Unmuted.", {"muted": got}, {"op": "set_mute", "muted": prev})
    return R.failed("The mute state did not change.", {"muted": got})


def t_set_brightness(c, a, r):
    prev = c.adapter.get_brightness()
    c.adapter.set_brightness(a["level"])
    got = c.adapter.get_brightness()
    undo = {"op": "set_brightness", "level": prev} if prev is not None else None
    if got is None:
        return R.unverified(f"Asked for brightness {a['level']} percent; this display cannot report it back.", undo=undo)
    if abs(got - a["level"]) <= 3:
        return R.verified(f"Brightness set to {got} percent.", {"brightness": got}, undo)
    return R.failed(f"I asked for {a['level']} percent but the display reports {got} percent.")


def t_open_app(c, a, r):
    exe = r["name"]
    c.adapter.launch(exe)
    if c.wait_until(lambda: c.adapter.process_running(exe), 4.0):
        return R.verified(f"Opened {a['name']}.", {"exe": exe})
    return R.unverified(f"I launched {a['name']} but could not confirm its process started.", {"exe": exe})


def t_open_site(c, a, r):
    ok = c.adapter.open_url(r["name"])
    return (R.unverified(f"I asked the browser to open {a['name']}. I cannot confirm the page loaded.", {"url": r["name"]})
            if ok else R.failed("The browser did not accept the request."))


def t_open_url(c, a, r):
    ok = c.adapter.open_url(r["url"])
    host = re.sub(r"^https://", "", r["url"]).split("/")[0]
    return (R.unverified(f"I asked the browser to open {host}. I cannot confirm the page loaded.", {"url": r["url"]})
            if ok else R.failed("The browser did not accept the request."))


def t_open_folder(c, a, r):
    if not os.path.isdir(r["path"]):
        return R.failed("That folder does not exist.")
    c.adapter.open_folder(r["path"])
    return R.unverified(f"I asked Explorer to open {os.path.basename(r['path']) or r['path']}.", {"path": r["path"]})


def t_media_control(c, a, r):
    c.adapter.media_key(a["action"])
    return R.unverified(f"Sent the {a['action'].replace('_', ' ')} media key. I cannot see whether a player responded.")


def t_lock_screen(c, a, r):
    c.adapter.lock()
    return R.unverified("Lock requested.")


def t_cancel_shutdown(c, a, r):
    if c.adapter.abort_shutdown():
        return R.verified("The pending shutdown was cancelled.")
    return R.failed("No shutdown was pending.")


# ── T2 ──────────────────────────────────────────────────────────────────────────
def t_create_folder(c, a, r):
    p = r["path"]
    if os.path.exists(p):
        return R.failed("That already exists.")
    os.makedirs(p)
    return (R.verified(f"Created the folder {os.path.basename(p)}.", {"path": p}, {"op": "rmdir", "path": p})
            if os.path.isdir(p) else R.failed("The folder was not created."))


def t_create_file(c, a, r):
    p = r["path"]
    if os.path.exists(p):
        return R.failed("That file already exists; I never overwrite files.")
    with open(p, "x", encoding="utf-8", newline="") as f:
        f.write(a.get("content", ""))
    if os.path.isfile(p):
        return R.verified(f"Created {os.path.basename(p)}.", {"path": p, "bytes": os.path.getsize(p)}, {"op": "trash", "path": p})
    return R.failed("The file was not created.")


def _is_root(c, p):
    return not is_within(p, c.guard.cfg.allowed_folders, allow_equal=False)


def t_move_path(c, a, r):
    src, dst = r["source"], r["dest"]
    if not os.path.exists(src):
        return R.failed("The source does not exist.")
    if _is_root(c, src):
        return R.failed("I will not move an allowed root folder.")
    if os.path.exists(dst):
        return R.failed("The destination already exists.")
    shutil.move(src, dst)
    if os.path.exists(dst) and not os.path.exists(src):
        return R.verified(f"Moved {os.path.basename(src)}.", {"to": dst}, {"op": "move", "src": dst, "dst": src})
    return R.failed("The move could not be confirmed.")


def t_rename_path(c, a, r):
    src = r["path"]
    name = a["new_name"]
    check_path_syntax(name)
    if re.search(r"[\\/]", name) or name in (".", ".."):
        return R.failed("The new name must be a plain name, not a path.")
    if not os.path.exists(src):
        return R.failed("That does not exist.")
    if _is_root(c, src):
        return R.failed("I will not rename an allowed root folder.")
    dst = c.guard.new_path(os.path.join(os.path.dirname(src), name))
    if os.path.exists(dst):
        return R.failed("Something with that name already exists.")
    os.rename(src, dst)
    if os.path.exists(dst) and not os.path.exists(src):
        return R.verified(f"Renamed to {name}.", {"to": dst}, {"op": "move", "src": dst, "dst": src})
    return R.failed("The rename could not be confirmed.")


def t_polite_close_app(c, a, r):
    exe = r["name"]
    stem = os.path.basename(exe)
    if not c.adapter.process_running(stem):
        return R.failed(f"{a['name']} is not running.")
    c.adapter.close_app_polite(exe)
    if c.wait_until(lambda: not c.adapter.process_running(stem), 3.0):
        return R.verified(f"{a['name']} closed.")
    return R.unverified(f"I asked {a['name']} to close but it is still running (it may be asking to save).")


def t_set_clipboard(c, a, r):
    prev = c.adapter.clipboard_get() or ""
    c.adapter.clipboard_set(a["text"])
    if c.adapter.clipboard_get() == a["text"]:
        return R.verified("Clipboard updated.", undo={"op": "set_clipboard", "text": prev[:5000]})
    return R.failed("The clipboard did not take the new text.")


def t_take_screenshot(c, a, r):
    allowed = c.guard.cfg.allowed_folders
    base = next((f for f in allowed if os.path.basename(f.rstrip("/\\")).lower() == "pictures"),
                allowed[0] if allowed else None)
    if not base:
        return R.failed("No allowed folder to save screenshots in.")
    target = c.guard.new_path(os.path.join(base, "Igris", f"igris-{datetime.now():%Y%m%d-%H%M%S}.png"))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    c.adapter.screenshot(target)
    if os.path.isfile(target) and os.path.getsize(target) > 0:
        return R.verified("Screenshot saved in Pictures, Igris folder.", {"path": target}, {"op": "trash", "path": target})
    return R.failed("The screenshot file was not created.")


def t_sleep_pc(c, a, r):
    c.adapter.sleep()
    return R.unverified("Sleep requested.")


# ── T3 ──────────────────────────────────────────────────────────────────────────
def _to_trash(c, p):
    tid = new_id("t")
    d = c.trash_dir / tid
    d.mkdir(parents=True)
    stored = d / (os.path.basename(p.rstrip("/\\")) or "item")
    shutil.move(p, str(stored))
    (d / "manifest.json").write_text(json.dumps({"id": tid, "orig": p, "stored": str(stored), "ts": now_iso()}),
                                     encoding="utf-8")
    return tid, stored


def t_delete_path(c, a, r):
    p = r["path"]
    if not os.path.exists(p):
        return R.failed("That does not exist.")
    if _is_root(c, p):
        return R.failed("I will not delete an allowed root folder.")
    tid, stored = _to_trash(c, p)
    if not os.path.exists(p) and os.path.exists(stored):
        return R.verified(f"Moved {os.path.basename(p)} to the Igris trash. You can undo this.",
                          {"trash_id": tid}, {"op": "restore", "id": tid})
    return R.failed("The item could not be moved to the trash.")


def t_empty_trash(c, a, r):
    n = 0
    for d in c.trash_dir.iterdir():
        shutil.rmtree(d, ignore_errors=True) if d.is_dir() else d.unlink(missing_ok=True)
        n += 1
    return R.verified(f"Emptied the trash ({n} item{'s' if n != 1 else ''} permanently deleted).", {"items": n})


def t_shutdown(c, a, r):
    d = a.get("delay_seconds", 30)
    c.adapter.shutdown(d, restart=False)
    return R.unverified(f"Shutdown in {d} seconds. Say cancel shutdown to stop it.", {"delay": d}, {"op": "abort_shutdown"})


def t_restart(c, a, r):
    d = a.get("delay_seconds", 30)
    c.adapter.shutdown(d, restart=True)
    return R.unverified(f"Restart in {d} seconds. Say cancel shutdown to stop it.", {"delay": d}, {"op": "abort_shutdown"})


def t_kill_process(c, a, r):
    name = r["name"]
    n = c.adapter.kill_process(name)
    if n == 0:
        return R.failed(f"No running process named {name}.")
    if c.wait_until(lambda: not c.adapter.process_running(name), 3.0):
        return R.verified(f"Terminated {n} {name} process{'es' if n != 1 else ''}.", {"killed": n})
    return R.failed(f"I sent the kill signal to {name} but it is still running.")


def t_run_script(c, a, r):
    p = r["path"]
    if not os.path.isfile(p):
        return R.failed("That script does not exist.")
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
    try:
        res = subprocess.run([sys.executable, "-I", p], cwd=os.path.dirname(p), env=env, capture_output=True,
                             text=True, errors="replace", timeout=30, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return R.failed("The script ran longer than 30 seconds and was stopped.")
    out = truncate((res.stdout or "") + (res.stderr or ""), 2000)
    if res.returncode == 0:
        return R.verified("The script finished successfully.", {"output": out, "exit_code": 0}, untrusted=True)
    return R.failed(f"The script exited with code {res.returncode}.", {"output": out, "exit_code": res.returncode})


def _need_input(c):
    if not c.guard.input_allowed():
        raise PolicyDenied("Keyboard/mouse control is switched off.")


def t_type_text(c, a, r):
    _need_input(c)
    c.adapter.type_text(a["text"])
    return R.unverified(f"Typed {len(a['text'])} characters into the active window. I cannot see where they landed.")


def t_press_keys(c, a, r):
    _need_input(c)
    keys = c.guard.hotkey(a["keys"])
    c.adapter.press_keys(keys)
    return R.unverified(f"Pressed {'+'.join(keys)}.")


def t_click(c, a, r):
    _need_input(c)
    c.adapter.click(a["x"], a["y"], a.get("button", "left"))
    return R.unverified(f"Clicked at {a['x']}, {a['y']}.")


IMPL = {n[2:]: f for n, f in list(globals().items()) if n.startswith("t_")}


# ── Undo ────────────────────────────────────────────────────────────────────────
def do_undo(c: ExecContext, tok: dict) -> ExecResult:
    op = (tok or {}).get("op")
    g = c.guard
    try:
        if op == "set_volume":
            c.adapter.set_volume(int(tok["level"]))
            return R.verified(f"Volume restored to {tok['level']} percent.")
        if op == "set_mute":
            c.adapter.set_mute(bool(tok["muted"]))
            return R.verified("Mute state restored.")
        if op == "set_brightness":
            c.adapter.set_brightness(int(tok["level"]))
            return R.verified("Brightness restored.")
        if op == "set_clipboard":
            c.adapter.clipboard_set(str(tok.get("text", "")))
            return R.verified("Clipboard restored.")
        if op == "abort_shutdown":
            return R.verified("Shutdown cancelled.") if c.adapter.abort_shutdown() else R.failed("No shutdown was pending.")
        if op == "rmdir":
            p = g.path(tok["path"], allow_equal=False)
            os.rmdir(p)
            return R.verified("Folder removed.")
        if op == "trash":
            p = g.path(tok["path"], allow_equal=False)
            _to_trash(c, p)
            return R.verified("Moved to the Igris trash.")
        if op == "move":
            src, dst = g.path(tok["src"], allow_equal=False), g.new_path(tok["dst"])
            if os.path.exists(dst):
                return R.failed("Cannot undo: something already exists at the original location.")
            shutil.move(src, dst)
            return R.verified("Moved back.")
        if op == "restore":
            tid = str(tok["id"])
            if not re.fullmatch(r"t[0-9a-f]{12}", tid):
                return R.failed("Invalid trash id.")
            man = json.loads((c.trash_dir / tid / "manifest.json").read_text(encoding="utf-8"))
            dst = g.new_path(man["orig"])
            if os.path.exists(dst):
                return R.failed("Cannot restore: something already exists at the original location.")
            shutil.move(man["stored"], dst)
            shutil.rmtree(c.trash_dir / tid, ignore_errors=True)
            return R.verified(f"Restored {os.path.basename(dst)}.")
    except PolicyDenied as e:
        return R.failed(f"Undo blocked: {e.user_message}")
    except Exception as e:
        return R.failed(f"Undo failed: {e}")
    return R.failed("Unknown undo operation.")
