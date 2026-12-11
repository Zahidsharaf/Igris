"""
Doctor: real diagnostics. Every finding comes from something actually checked on this machine.
(The previous generation's Doctor page printed hard-coded "OK" lines; this one cannot.)
"""
from __future__ import annotations

import importlib
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

from .guards import is_within, system_protected_dirs
from .util import SECRET_PATTERNS

_TEXT_EXT = {".env", ".json", ".txt", ".py", ".md", ".ini", ".cfg", ".yaml", ".yml", ".toml", ".log", ".jsonl", ".js", ".html"}
_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "trash", "tests", "docs", "site-packages"}


def F(area, severity, title, detail="", fix=""):
    return {"area": area, "severity": severity, "title": title, "detail": detail, "fix": fix}


def scan_plaintext_secrets(roots: list[Path], max_files: int = 3000) -> list[dict]:
    """Looks for API-key-shaped text in files. Reports file + pattern NAME only, never the value."""
    hits, seen = [], 0
    for root in roots:
        root = Path(root)
        if not root.exists():
            continue
        for cur, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d.lower() not in _SKIP_DIRS]
            for name in files:
                p = Path(cur) / name
                if p.suffix.lower() not in _TEXT_EXT and not name.startswith(".env"):
                    continue
                if name.endswith(".example") or name == "audit.jsonl":
                    continue
                seen += 1
                if seen > max_files:
                    return hits
                try:
                    if p.stat().st_size > 1_000_000:
                        continue
                    text = p.read_text(encoding="utf-8", errors="ignore")
                except Exception:
                    continue
                found = [n for n, rx in SECRET_PATTERNS.items() if rx.search(text)]
                if found:
                    hits.append({"file": str(p), "patterns": found})
    return hits


def _c_env(app, out, live, scan_roots):
    ok = lambda area, title, detail="", fix="": out.append(F(area, "ok", title, detail, fix))
    v = sys.version_info
    if v < (3, 11):
        out.append(F("system", "error", f"Python {v.major}.{v.minor} is too old", fix="Install Python 3.11 or newer."))
    else:
        ok("system", f"Python {v.major}.{v.minor}.{v.micro} on {sys.platform}")
    for mod, why in (("psutil", "system statistics"), ("cryptography", "encrypted memory")):
        try:
            importlib.import_module(mod); ok("dependencies", f"{mod} is installed")
        except Exception as e:
            out.append(F("dependencies", "error", f"{mod} is missing or broken ({why})", f"{type(e).__name__}: {e}",
                         f"python -m pip install {mod}"))
    optional = [("keyring", "secure API-key storage", "warn"), ("sounddevice", "microphone input", "info"),
                ("faster_whisper", "speech recognition", "info"), ("pyttsx3", "speech output", "info")]
    if os.name == "nt":
        optional += [("pycaw", "volume and mute control", "warn"), ("comtypes", "volume control support", "warn"),
                     ("screen_brightness_control", "brightness control", "info"), ("mss", "screenshots", "info"),
                     ("pyautogui", "keyboard/mouse control (optional)", "info")]
    for mod, why, sev in optional:
        try:
            importlib.import_module(mod)
            ok("dependencies", f"{mod} is installed ({why})")
        except Exception as e:                       # ImportError, but also OSError (e.g. PortAudio missing)
            out.append(F("dependencies", sev, f"{mod} is not usable ({why} unavailable)", f"{type(e).__name__}: {e}",
                         f"python -m pip install {mod.replace('_', '-')}"))


def _c_storage(app, out, live, scan_roots):
    ok = lambda area, title, detail="", fix="": out.append(F(area, "ok", title, detail, fix))
    try:
        with tempfile.NamedTemporaryFile(dir=app.paths.data, delete=True):
            pass
        free = shutil.disk_usage(app.paths.data).free / 1e9
        ok("storage", f"Data folder is writable ({free:.0f} GB free)")
        if free < 1:
            out.append(F("storage", "warn", "Less than 1 GB free disk space"))
    except Exception as e:
        out.append(F("storage", "error", "Data folder is not writable", str(e)))
    if app.secrets.has_secure_backend:
        ok("secrets", "API keys are stored in the operating system's credential store")
    else:
        out.append(F("secrets", "warn", "No secure credential store available", "API keys cannot be saved safely.",
                     "python -m pip install keyring"))
    if app.keys_insecure:
        out.append(F("secrets", "warn", "Internal encryption keys are stored in a plain file",
                     "Memory encryption protects against copying the database alone, not against someone with this folder.",
                     "Install keyring so the keys move to Windows Credential Manager."))
    roots = scan_roots if scan_roots is not None else [app.paths.home]
    leaks = scan_plaintext_secrets(roots)
    others = [h for h in leaks if Path(h["file"]) != app.paths.keys_file]
    if others:
        for h in others[:5]:
            out.append(F("secrets", "error", "API-key-like text found in a file on disk",
                         f"{h['file']} ({', '.join(h['patterns'])})",
                         "Move the key into Models & Keys, revoke it if it was ever shared, then delete it from the file."))
    else:
        ok("secrets", f"No API-key-shaped text found in {len(roots)} scanned location(s)")


def _c_audit_policy(app, out, live, scan_roots):
    ok = lambda area, title, detail="", fix="": out.append(F(area, "ok", title, detail, fix))
    rep = app.audit.verify()
    if rep.ok:
        ok("audit", f"Audit log verified: {rep.entries} entries, chain intact" + ("" if rep.anchor == "ok" else f" (anchor {rep.anchor})"))
    else:
        out.append(F("audit", "error", "Audit log FAILED verification", f"{rep.reason} (entry {rep.bad_seq}, anchor {rep.anchor})",
                     "Keep a copy of the files in the data folder; someone or something modified the log."))
    cfg, protected = app.policy.cfg, system_protected_dirs() + [str(app.paths.home)]
    if not cfg.allowed_folders:
        out.append(F("policy", "warn", "No folders are allowed", "File tools will refuse everything.", "Add folders in Permissions."))
    for f in cfg.allowed_folders:
        if not os.path.isdir(os.path.expanduser(f)):
            out.append(F("policy", "info", f"Allowed folder does not exist: {f}"))
        elif is_within(f, protected):
            out.append(F("policy", "error", f"Allowed folder is inside a protected location: {f}", fix="Remove it in Permissions."))
    ok("policy", f"{len(cfg.allowed_folders)} allowed folder(s), {len(cfg.apps)} app(s), {len(cfg.sites)} site(s)")
    out.append(F("policy", "warn" if cfg.input_injection else "ok",
                 "Keyboard/mouse control is ENABLED" if cfg.input_injection else "Keyboard/mouse control is off (recommended)",
                 "Typed text and clicks land in whatever window is active." if cfg.input_injection else ""))
    ok("policy", "Tier-4 (critical) actions are disabled in this version")
    if app.policy.panic:
        out.append(F("policy", "warn", "PANIC mode is on", "Only read-only actions are allowed.", "Clear it from the header."))


def _c_executor(app, out, live, scan_roots):
    ping = app.executor.ping()
    if ping.get("ok"):
        mode = "in-process (tests)" if app.executor.inproc else f"separate process, pid {ping.get('pid')}"
        out.append(F("executor", "ok", f"Executor responds ({ping.get('adapter')} adapter, {mode})"))
        if os.name == "nt" and ping.get("adapter") != "windows":
            out.append(F("executor", "error", "Not using the Windows adapter on Windows"))
        if app.executor.restarts:
            out.append(F("executor", "info", f"The executor was restarted {app.executor.restarts} time(s) this session"))
    else:
        out.append(F("executor", "error", "The executor is not responding", str(ping.get("error", ""))))


def _c_models(app, out, live, scan_roots):
    st = app.router.status()
    usable = [s for s in st if "skipped" not in s]
    if usable:
        out.append(F("models", "ok", "Model providers ready: " + ", ".join(f"{s['id']} ({s['model']})" for s in usable)))
    else:
        out.append(F("models", "warn", "No language model is configured",
                     "Typed commands that match the built-in command set still work; open-ended requests will not.",
                     "Open Models & Keys, save a key, and choose a model."))
    for s in st:
        if "skipped" in s:
            out.append(F("models", "info", f"{s['id']} is not active: {s['skipped']}"))
        elif s.get("breaker_open"):
            out.append(F("models", "warn", f"{s['id']} is temporarily disabled after errors ({s.get('last_error')})"))
    if live:
        for p in app.router.providers:
            c = p.check()
            if c.get("ok"):
                out.append(F("models", "ok", f"{p.id}: reachable, key accepted, model found ({c['latency_ms']} ms)"))
            else:
                out.append(F("models", "error", f"{p.id}: {c.get('message') or c.get('code')}", fix="Check Models & Keys."))


def _c_network(app, out, live, scan_roots):
    srv = getattr(app, "server", None)
    if srv:
        loop = srv.host in ("127.0.0.1", "::1")
        out.append(F("network", "ok" if loop else "error",
                     f"Server listens on {srv.host}:{srv.port} " + ("(this computer only)" if loop else "(EXPOSED to the network!)")))


def _c_audio(app, out, live, scan_roots):
    try:
        import sounddevice as sd
        ins = [d["name"] for d in sd.query_devices() if d.get("max_input_channels", 0) > 0]
        out.append(F("audio", "ok" if ins else "warn", f"{len(ins)} microphone input device(s) found" if ins else "No microphone found"))
    except Exception as e:
        out.append(F("audio", "info", "Audio not available", f"{type(e).__name__}: {e}"))


def run_doctor(app, live: bool = False, scan_roots: list[Path] | None = None) -> list[dict]:
    """Each section runs in isolation: a crash in one check becomes a finding, never a failed page."""
    out: list[dict] = []
    for fn in (_c_env, _c_storage, _c_audit_policy, _c_executor, _c_models, _c_network, _c_audio):
        try:
            fn(app, out, live, scan_roots)
        except Exception as e:
            out.append(F(fn.__name__[3:], "error", "This check crashed", f"{type(e).__name__}: {e}"))
    return out
