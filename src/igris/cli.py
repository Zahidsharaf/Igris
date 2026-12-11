"""Command-line entry point. One way to start: `python -m igris` (or the `igris` command)."""
from __future__ import annotations

import argparse
import faulthandler
import getpass
import logging
import os
import signal
import sys
import tempfile
import threading
import time
import webbrowser
from pathlib import Path

from . import __version__
from .util import setup_logging

log = logging.getLogger("igris")


def acquire_lock(path: Path):
    """Single-instance lock. Returns an open handle that must stay open for the process lifetime."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.seek(0)
        pid = fh.read().strip()
        fh.close()
        raise SystemExit(f"Igris is already running (pid {pid or '?'}). Close it first or use the existing window.")
    fh.seek(0)
    fh.truncate()
    fh.write(str(os.getpid()))
    fh.flush()
    return fh


def install_crash_handlers(logs: Path):
    """Why did it close? Always leave evidence: Python tracebacks AND native crashes."""
    logs.mkdir(parents=True, exist_ok=True)
    fh = open(logs / "crash.log", "a", buffering=1)
    fh.write(f"\n--- start {time.strftime('%Y-%m-%d %H:%M:%S')} pid {os.getpid()} ---\n")
    faulthandler.enable(fh, all_threads=True)

    def hook(exc_type, exc, tb):
        log.critical("Unhandled exception", exc_info=(exc_type, exc, tb))

    sys.excepthook = hook
    threading.excepthook = lambda a: log.critical("Unhandled exception in thread %s", a.thread.name if a.thread else "?",
                                                  exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    return fh


def _build_app(args, **kw):
    from .app import App
    return App(args.home, adapter_name=getattr(args, "adapter", None), **kw)


def cmd_run(args) -> int:
    from .app import App
    from .config import get_paths
    from .server import IgrisServer

    demo = getattr(args, "demo", False)
    app = App(args.home, demo=True) if demo else App(args.home, adapter_name=args.adapter,
                                                     load_env_file=Path(args.env) if args.env else None)
    paths = app.paths
    lock = acquire_lock(paths.lock)
    crash = install_crash_handlers(paths.logs)
    setup_logging(app.paths.logs, app.settings.log_level)
    app.start()
    srv = IgrisServer(app, port=args.port if args.port is not None else app.settings.port)
    srv.start()
    hotkey = None
    if not args.no_hotkey:
        from .hotkey import PanicHotkey
        hotkey = PanicHotkey(lambda: app.agent.set_panic(True))
        if hotkey.start():
            print("Panic hotkey active: Ctrl+Alt+Shift+Esc stops everything.")
        elif hotkey.supported:
            print(f"Panic hotkey NOT active ({hotkey.error}). The PANIC button in the window still works.")
    stop = threading.Event()
    reason = ["requested"]

    def on_signal(signum, frame):
        reason[0] = f"signal {signum}"
        stop.set()

    for sig in (signal.SIGINT, getattr(signal, "SIGTERM", None), getattr(signal, "SIGBREAK", None)):
        if sig is not None:
            try:
                signal.signal(sig, on_signal)
            except (ValueError, OSError):
                pass
    print(f"\nIGRIS {__version__} is running. Open this address. It works ONCE (the link is spent when it loads):\n")
    print(f"    {srv.url_for(900)}\n")
    if demo:
        print("*** DEMO MODE: a scripted stand-in replaces the AI and a fake adapter replaces your operating system. ***")
        print("*** Nothing here controls your computer. Files used are in a temporary folder that is deleted on exit. ***")
    print(f"Executor adapter: {app.adapter_name}   |   Data folder: {app.paths.home}")
    print("Press Enter here for a fresh link, Ctrl+C to quit.\n")
    if sys.stdin and sys.stdin.isatty():
        def fresh_links():
            for _ in sys.stdin:
                print(f"    {srv.url_for(300)}\n")
        threading.Thread(target=fresh_links, daemon=True, name="stdin-links").start()
    try:
        if args.window:
            try:
                import webview
                webview.create_window("IGRIS", srv.url_for(60), width=1240, height=820, background_color="#05090f")
                webview.start()                                  # blocks until the window is closed
                reason[0] = "window closed"
                stop.set()
            except ImportError:
                print("pywebview is not installed (python -m pip install pywebview); opening the browser instead.")
                webbrowser.open(srv.url_for(60))
        elif not args.no_browser and app.settings.open_browser:
            webbrowser.open(srv.url_for(60))
        while not stop.wait(0.5):
            pass
    finally:
        if hotkey:
            hotkey.stop()
        app.shutdown(reason[0])
        crash.write(f"--- clean shutdown ({reason[0]}) ---\n")
        crash.close()
        lock.close()
    return 0


def cmd_doctor(args) -> int:
    from .doctor import run_doctor
    app = _build_app(args, allow_insecure_secrets=False)
    app.start()
    try:
        findings = run_doctor(app, live=args.live, scan_roots=[app.paths.home, Path.cwd()])
    finally:
        app.shutdown("doctor")
    tag = {"ok": "[ OK ]", "info": "[INFO]", "warn": "[WARN]", "error": "[FAIL]"}
    for f in findings:
        print(f"{tag[f['severity']]} {f['area']:<12} {f['title']}")
        if f["detail"] and f["severity"] != "ok":
            print(f"       {f['detail']}")
        if f["fix"] and f["severity"] in ("warn", "error"):
            print(f"       fix: {f['fix']}")
    errs = sum(1 for f in findings if f["severity"] == "error")
    print(f"\n{len(findings)} checks, {errs} error(s), {sum(1 for f in findings if f['severity'] == 'warn')} warning(s)")
    return 1 if errs else 0


def cmd_selftest(args) -> int:
    """Exercises the OS adapter against the real system with read-back, restoring whatever it changes."""
    from .adapters import get_adapter
    a = get_adapter(args.adapter)
    print(f"Adapter under test: {a.name}\n")
    results = []

    def check(name, fn):
        try:
            res = fn()
            ok, note = (res if isinstance(res, tuple) else (bool(res), ""))
            results.append((name, "PASS" if ok else "FAIL", note))
        except Exception as e:
            kind = "UNSUPPORTED" if type(e).__name__ == "NotSupported" else "FAIL"
            results.append((name, kind, f"{type(e).__name__}: {e}"))

    def stats():
        s = a.stats(); return ("cpu_percent" in s and "mem_percent" in s, f"cpu={s['cpu_percent']}% mem={s['mem_percent']}%")

    def net():
        x, y = a.net_counters(), a.net_counters(); return (y[0] >= x[0] and y[1] >= x[1], "")

    def procs():
        p = a.processes(3); return (len(p) > 0, ", ".join(r["name"] for r in p))

    def volume():
        v = a.get_volume(); t = v + 1 if v < 100 else v - 1
        a.set_volume(t); got = a.get_volume(); a.set_volume(v)
        return (abs(got - t) <= 2 and abs(a.get_volume() - v) <= 2, f"was {v}, set {t}, read {got}, restored {a.get_volume()}")

    def mute():
        m = a.get_mute(); a.set_mute(not m); got = a.get_mute(); a.set_mute(m)
        return (got == (not m) and a.get_mute() == m, f"was {m}, toggled to {got}, restored {a.get_mute()}")

    def brightness():
        b = a.get_brightness()
        if b is None:
            return (True, "this display cannot report brightness (the assistant will say 'unverified')")
        t = b + 1 if b < 100 else b - 1
        a.set_brightness(t); got = a.get_brightness(); a.set_brightness(b)
        return (abs(got - t) <= 3, f"was {b}, set {t}, read {got}")

    def clipboard():
        prev = a.clipboard_get()
        try:
            a.clipboard_set("igris-selftest"); got = a.clipboard_get()
        finally:
            a.clipboard_set(prev)
        return (got == "igris-selftest" and a.clipboard_get() == prev, "")

    def shot():
        p = os.path.join(tempfile.gettempdir(), "igris-selftest.png")
        ok = a.screenshot(p) and os.path.getsize(p) > 0
        size = os.path.getsize(p) if os.path.exists(p) else 0
        if os.path.exists(p):
            os.unlink(p)
        return (ok, f"{size} bytes")

    def launch_close():
        a.launch("notepad.exe"); time.sleep(3)
        up = a.process_running("notepad.exe")
        a.close_app_polite("notepad.exe"); time.sleep(2)
        return (up, f"running after launch: {up}; running after polite close: {a.process_running('notepad.exe')}")

    for name, fn in (("system stats (psutil)", stats), ("network counters", net), ("process list", procs),
                     ("volume read/write/restore", volume), ("mute read/write/restore", mute),
                     ("brightness", brightness), ("clipboard read/write/restore", clipboard), ("screenshot", shot)):
        check(name, fn)
    if args.interactive:
        check("launch + polite close (Notepad)", launch_close)
    for name in ("open_url / open_folder", "lock / sleep / shutdown", "keyboard & mouse", "media keys"):
        results.append((name, "SKIPPED", "has visible or disruptive effects; test by hand (docs/MANUAL_TESTS.md)"))
    w = max(len(r[0]) for r in results)
    for name, status, note in results:
        print(f"  {status:<11} {name:<{w}}  {note}")
    bad = [r for r in results if r[1] == "FAIL"]
    print(f"\n{len(bad)} failure(s). Copy everything above into your bug report." if bad else "\nNo failures.")
    return 1 if bad else 0


def cmd_set_key(args) -> int:
    app = _build_app(args, allow_insecure_secrets=args.insecure)
    try:
        key = getpass.getpass(f"API key for '{args.provider}' (input hidden): ").strip()
        print(f"Saved in: {app.set_key(args.provider, key)}")
        return 0
    except Exception as e:
        print(f"Could not save the key: {e}")
        return 1
    finally:
        app.shutdown("set-key")


def cmd_models(args) -> int:
    app = _build_app(args)
    try:
        r = app.list_models(args.provider)
        print("\n".join(r["models"]))
        print(f"\nSuggested (small, fast, stable): {r['suggested']}")
        return 0
    except Exception as e:
        print(f"Could not list models: {getattr(e, 'user_message', None) or e}")
        return 1
    finally:
        app.shutdown("models")


def cmd_audit(args) -> int:
    app = _build_app(args)
    rep = app.audit.verify()
    app.shutdown("audit")
    print(("OK" if rep.ok else "FAILED"), rep.to_dict())
    return 0 if rep.ok else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="igris", description="IGRIS - permissioned voice/text assistant")
    p.add_argument("--home", help="data folder (default: %%APPDATA%%\\Igris or ~/.config/igris)")
    p.add_argument("--adapter", choices=["windows", "dev", "fake"], help="OS adapter (default: windows on Windows)")
    sub = p.add_subparsers(dest="cmd")
    r = sub.add_parser("run", help="start the assistant (default)")
    r.add_argument("--port", type=int, default=None)
    r.add_argument("--no-browser", action="store_true")
    r.add_argument("--window", action="store_true", help="use a native window (needs pywebview)")
    r.add_argument("--no-hotkey", action="store_true", help="do not register the global panic hotkey")
    r.add_argument("--env", help="development only: load a .env file")
    sub.add_parser("demo", help="try the interface safely: simulated actions, no real AI, nothing touched")
    d = sub.add_parser("doctor", help="run diagnostics"); d.add_argument("--live", action="store_true", help="also test providers over the network")
    s = sub.add_parser("selftest", help="verify the OS adapter on this machine"); s.add_argument("--interactive", action="store_true")
    k = sub.add_parser("set-key", help="store an API key securely"); k.add_argument("provider"); k.add_argument("--insecure", action="store_true", help="allow a plain file if no keyring (not recommended)")
    m = sub.add_parser("models", help="list models for a provider"); m.add_argument("provider")
    sub.add_parser("audit-verify", help="verify the audit log chain")
    sub.add_parser("version")
    args = p.parse_args(argv)
    if args.cmd in (None, "run", "demo"):
        args.demo = args.cmd == "demo"
        for k_, v_ in dict(port=None, no_browser=False, window=False, env=None, no_hotkey=args.demo).items():
            if not hasattr(args, k_):
                setattr(args, k_, v_)
        return cmd_run(args)
    if args.cmd == "version":
        print(__version__); return 0
    return {"doctor": cmd_doctor, "selftest": cmd_selftest, "set-key": cmd_set_key, "models": cmd_models,
            "audit-verify": cmd_audit}[args.cmd](args)
