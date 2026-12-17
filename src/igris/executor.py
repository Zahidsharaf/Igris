"""
Executor: the only code that touches the operating system.

  * runs in a SEPARATE process, as the normal user (never elevated), with a scrubbed environment
  * is reached over a local pipe/socket protected by a random per-launch key (HMAC challenge, via
    multiprocessing.connection); messages are JSON, never pickle
  * RE-VALIDATES every request (schema + guards) so a bug or compromise in the core cannot skip a check
  * has no secrets and imports no network client
  * limitation (documented in THREAT_MODEL.md): the OS does not enforce "no network" for this process
"""
from __future__ import annotations

import base64
import json
import logging
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from multiprocessing.connection import Client, Listener, answer_challenge, deliver_challenge
from pathlib import Path

from .errors import ExecutorError, PolicyDenied, NotSupported
from .guards import Guard, GuardConfig, resolve_args
from .schema import ValidationError
from .tools.impl import IMPL, ExecContext, do_undo
from .tools.result import ExecResult
from .tools.specs import get_spec

log = logging.getLogger("igris.executor")


class _Worker:
    """One long-lived daemon thread. Windows COM objects (volume, brightness) must be created and used on a
    thread that called CoInitialize, so every tool runs on THIS thread, initialised once. It also means the
    computer only ever has one automated action in flight."""

    def __init__(self, init):
        self._q: "queue.Queue" = queue.Queue()
        self._init = init
        self.thread = threading.Thread(target=self._run, daemon=True, name="executor-worker")
        self.thread.start()

    def _run(self):
        try:
            self._init()
        except Exception:
            log.exception("worker thread initialisation failed")
        while True:
            job = self._q.get()
            if job is None:
                return
            fn, box, done = job
            try:
                box.append(fn())
            except BaseException as e:                                  # reported to the caller, never swallowed
                box.append(e)
            finally:
                done.set()

    def submit(self, fn, timeout: float):
        box: list = []
        done = threading.Event()
        self._q.put((fn, box, done))
        if not done.wait(timeout):
            return None, True                                           # timed out
        return box[0], False


class ExecutorCore:
    """Validates and runs one tool call. Used in-process by tests and inside the executor process."""

    def __init__(self, adapter, guard_cfg: GuardConfig, trash_dir: Path, clock=time.monotonic, sleep=time.sleep,
                 timeout_override: float | None = None):
        self.adapter, self.trash_dir = adapter, Path(trash_dir)
        self.clock, self.sleep = clock, sleep
        self.timeout_override = timeout_override                     # tests only
        self._call_lock = threading.Lock()
        self._worker = _Worker(self._thread_init)
        self.reconfigure(guard_cfg)

    def _thread_init(self):
        init = getattr(self.adapter, "thread_init", None)
        if init:
            init()

    def reconfigure(self, guard_cfg: GuardConfig):
        self.guard = Guard(guard_cfg)
        self.ctx = ExecContext(self.adapter, self.guard, self.trash_dir, self.clock, self.sleep)

    def call(self, tool: str, args: dict) -> dict:
        spec = get_spec(tool)
        if spec is None or spec.internal:
            return ExecResult.failed(f"Unknown executor tool '{tool}'.").to_dict()
        try:
            clean = spec.schema.validate(args)
            if spec.needs_injection and not self.guard.input_allowed():
                raise PolicyDenied("Keyboard/mouse control is switched off.")
            resolved = resolve_args(spec, clean, self.guard)
        except ValidationError as e:
            return ExecResult.failed("Invalid arguments: " + "; ".join(e.problems)).to_dict()
        except PolicyDenied as e:
            return ExecResult.failed(f"Blocked by the executor's own guard: {e.user_message}").to_dict()

        def run():
            try:
                res = IMPL[tool](self.ctx, clean, resolved)
                res.untrusted = res.untrusted or spec.untrusted_output
                return res
            except PolicyDenied as e:
                return ExecResult.failed(f"Blocked: {e.user_message}")
            except NotSupported as e:
                return ExecResult.failed(e.user_message)
            except Exception as e:                                  # never let a tool crash the executor
                log.exception("tool %s crashed", tool)
                return ExecResult.failed(f"{type(e).__name__}: {e}")

        with self._call_lock:
            limit = self.timeout_override or spec.timeout
            out, timed_out = self._worker.submit(run, limit)
            if timed_out:
                self._worker = _Worker(self._thread_init)           # the old thread is stuck in a tool: abandon it
                return ExecResult.failed(f"'{tool}' timed out after {limit:.0f}s; its state is unknown.",
                                         {"timeout": True}).to_dict()
        return (out if isinstance(out, ExecResult) else ExecResult.failed(f"{type(out).__name__}: {out}")).to_dict()

    def undo(self, token: dict) -> dict:
        with self._call_lock:
            out, timed_out = self._worker.submit(lambda: do_undo(self.ctx, token), 20)
            if timed_out:
                self._worker = _Worker(self._thread_init)
                return ExecResult.failed("The undo timed out; its state is unknown.").to_dict()
        return (out if isinstance(out, ExecResult) else ExecResult.failed(f"{type(out).__name__}: {out}")).to_dict()


# ── server side (runs in the executor process) ───────────────────────────────────
def _handshake(conn, authkey: bytes, timeout: float) -> bool:
    """HMAC challenge in both directions, with a deadline: a rogue connection that never answers must
    not be able to stall the executor."""
    ok: list = []

    def run():
        try:
            deliver_challenge(conn, authkey)
            answer_challenge(conn, authkey)
            ok.append(True)
        except Exception:
            pass

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive() or not ok:
        try:
            conn.close()
        except Exception:
            pass
        return False
    return True


def serve(address, family: str, authkey: bytes, core: ExecutorCore, parent_pid: int | None = None,
          handshake_timeout: float = 5.0):
    listener = Listener(address, family)                    # raw accept; authentication is done by _handshake
    if parent_pid:
        def watch():
            import psutil
            while True:
                time.sleep(2)
                if not psutil.pid_exists(parent_pid):
                    os._exit(0)                                     # never outlive the core
        threading.Thread(target=watch, daemon=True).start()
    try:
        _accept_loop(listener, authkey, core, handshake_timeout)
    finally:
        listener.close()


def _accept_loop(listener, authkey: bytes, core: ExecutorCore, handshake_timeout: float):
    while True:
        try:
            conn = listener.accept()
        except Exception as e:
            log.warning("accept failed: %s", type(e).__name__)
            continue
        if not _handshake(conn, authkey, handshake_timeout):
            log.warning("rejected a connection (bad key or no answer)")
            continue
        try:
            while True:
                msg = json.loads(conn.recv_bytes().decode("utf-8"))
                op = msg.get("op")
                if op == "call":
                    resp = core.call(msg.get("tool", ""), msg.get("args") or {})
                elif op == "undo":
                    resp = core.undo(msg.get("token") or {})
                elif op == "reconfigure":
                    core.reconfigure(GuardConfig.from_dict(msg.get("guard") or {}))
                    resp = ExecResult.verified("reconfigured").to_dict()
                elif op == "ping":
                    resp = {"ok": True, "adapter": core.adapter.name, "pid": os.getpid()}
                elif op == "shutdown":
                    conn.send_bytes(b'{"ok":true}')
                    return
                else:
                    resp = ExecResult.failed("Unknown op").to_dict()
                conn.send_bytes(json.dumps(resp, default=str).encode("utf-8"))
        except (EOFError, ConnectionError, OSError):
            continue
        finally:
            try:
                conn.close()
            except Exception:
                pass


def main():
    """Entry point: python -m igris.executor  (config arrives on stdin, never on the command line)."""
    cfg = json.loads(sys.stdin.readline())
    from .adapters import get_adapter
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [executor] %(message)s")
    core = ExecutorCore(get_adapter(cfg["adapter"]), GuardConfig.from_dict(cfg["guard"]), Path(cfg["trash"]))
    serve(cfg["address"], cfg["family"], base64.b64decode(cfg["authkey"]), core, cfg.get("parent_pid"))


# ── client side (runs in the core) ───────────────────────────────────────────────
_SECRET_ENV = re.compile(r"(?i)(key|token|secret|passw|credential|auth|cookie)|^IGRIS_")


def _client_with_timeout(address, family, authkey: bytes, timeout: float):
    """Connect and finish the HMAC handshake, but give up if it stalls.

    On Windows, multiprocessing's pipe client can sit forever inside the handshake when it
    connects before the listener calls ConnectNamedPipe. A bounded attempt lets startup retry.
    """
    box: dict = {}

    def run():
        try:
            box["conn"] = Client(address, family, authkey=authkey)
        except Exception as e:
            box["err"] = e

    t = threading.Thread(target=run, daemon=True, name="executor-connect")
    t.start()
    t.join(timeout)
    if "conn" in box:
        return box["conn"]
    if t.is_alive():
        raise TimeoutError("timed out connecting to the executor")
    if "err" in box:
        raise box["err"]
    raise TimeoutError("timed out connecting to the executor")


class ExecutorClient:
    def __init__(self, adapter_name: str, guard_cfg: GuardConfig, trash_dir: Path, *, inproc: bool = False,
                 log_file: Path | None = None, startup_timeout: float = 15.0):
        self.adapter_name, self.guard_cfg, self.trash_dir = adapter_name, guard_cfg, Path(trash_dir)
        self.inproc, self.log_file, self.startup_timeout = inproc, log_file, startup_timeout
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._conn = None
        self._core: ExecutorCore | None = None
        self._tmp: str | None = None
        self._errf = None
        self.restarts = 0

    # lifecycle
    def start(self):
        with self._lock:
            self._start_locked()

    def _start_locked(self):
        if self.inproc:
            from .adapters import get_adapter
            self._core = ExecutorCore(get_adapter(self.adapter_name), self.guard_cfg, self.trash_dir)
            return
        authkey = os.urandom(32)
        if os.name == "nt":
            address, family = r"\\.\pipe\igris-" + os.urandom(8).hex(), "AF_PIPE"
        else:
            self._tmp = tempfile.mkdtemp(prefix="igris-")
            os.chmod(self._tmp, 0o700)
            address, family = os.path.join(self._tmp, "x.sock"), "AF_UNIX"
        env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
        env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
        env["PYTHONIOENCODING"] = "utf-8"
        self._close_errf()
        self._errf = open(self.log_file, "ab") if self.log_file else None
        err = self._errf or subprocess.DEVNULL
        flags = 0x08000000 if os.name == "nt" else 0                 # CREATE_NO_WINDOW
        self._proc = subprocess.Popen(
            [sys.executable, "-m", "igris.executor"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err,
            env=env, creationflags=flags)
        payload = {"adapter": self.adapter_name, "guard": self.guard_cfg.to_dict(), "trash": str(self.trash_dir),
                   "address": address, "family": family, "authkey": base64.b64encode(authkey).decode(),
                   "parent_pid": os.getpid()}
        self._proc.stdin.write((json.dumps(payload) + "\n").encode())
        self._proc.stdin.flush()
        self._proc.stdin.close()
        deadline = time.time() + self.startup_timeout
        last = None
        while time.time() < deadline:
            if self._proc.poll() is not None:
                raise ExecutorError(f"Executor exited during startup (code {self._proc.returncode}).")
            try:
                remaining = deadline - time.time()
                self._conn = _client_with_timeout(address, family, authkey, min(2.0, max(0.2, remaining)))
                return
            except Exception as e:
                last = e
                time.sleep(0.1)
        self._kill_locked()
        raise ExecutorError(f"Executor did not start in time: {last}")

    def _close_errf(self):
        if self._errf:
            try:
                self._errf.close()
            except Exception:
                pass
            self._errf = None

    def _kill_locked(self):
        if self._conn:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None
        if self._proc:
            if self._proc.poll() is None:
                self._proc.kill()
            try:
                self._proc.wait(timeout=5)                           # reap it: no zombies, no ResourceWarning
            except Exception:
                pass
        self._proc = None
        self._close_errf()

    def stop(self):
        with self._lock:
            if self._conn:
                try:
                    self._conn.send_bytes(b'{"op":"shutdown"}')
                    if self._proc:
                        self._proc.wait(timeout=2)                   # polite exit first
                except Exception:
                    pass
            self._kill_locked()
            if self._tmp:
                import shutil
                shutil.rmtree(self._tmp, ignore_errors=True)
                self._tmp = None

    # requests
    def _rpc(self, msg: dict, timeout: float) -> dict:
        with self._lock:
            if self.inproc:
                if self._core is None:
                    self._start_locked()
                op = msg["op"]
                if op == "call":
                    return self._core.call(msg["tool"], msg.get("args") or {})
                if op == "undo":
                    return self._core.undo(msg.get("token") or {})
                if op == "reconfigure":
                    self._core.reconfigure(GuardConfig.from_dict(msg["guard"]))
                    return ExecResult.verified("reconfigured").to_dict()
                return {"ok": True, "adapter": self._core.adapter.name, "pid": os.getpid()}
            try:
                if self._conn is None or (self._proc and self._proc.poll() is not None):
                    self._kill_locked()
                    self._start_locked()
                    self.restarts += 1
                self._conn.send_bytes(json.dumps(msg).encode("utf-8"))
                if not self._conn.poll(timeout):
                    self._kill_locked()                                # hung executor: restart on next call
                    return ExecResult.failed("The executor did not answer in time; the action's state is unknown.",
                                             {"timeout": True}).to_dict()
                return json.loads(self._conn.recv_bytes().decode("utf-8"))
            except (EOFError, ConnectionError, OSError, BrokenPipeError):
                self._kill_locked()                                    # NEVER auto-retry: it may have executed
                return ExecResult.failed("Lost contact with the executor; the action's state is unknown.",
                                         {"connection_lost": True}).to_dict()

    def call(self, tool: str, args: dict, timeout: float | None = None) -> ExecResult:
        spec = get_spec(tool)
        t = timeout if timeout is not None else (spec.timeout if spec else 15.0) + 5
        return ExecResult.from_dict(self._rpc({"op": "call", "tool": tool, "args": args}, t))

    def undo(self, token: dict) -> ExecResult:
        return ExecResult.from_dict(self._rpc({"op": "undo", "token": token}, 20))

    def reconfigure(self, guard_cfg: GuardConfig):
        self.guard_cfg = guard_cfg
        return self._rpc({"op": "reconfigure", "guard": guard_cfg.to_dict()}, 10)

    def ping(self) -> dict:
        try:
            return self._rpc({"op": "ping"}, 5)
        except Exception as e:
            return {"ok": False, "error": str(e)}


if __name__ == "__main__":
    main()
