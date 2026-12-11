"""
Local HTTP + Server-Sent-Events server for the UI. Standard library only.

Hardening:
  * binds to 127.0.0.1 only (a non-loopback host is refused)
  * every /api call needs the random per-launch bearer token (constant-time compare, lockout on guessing)
  * Host and Origin headers are verified (blocks DNS-rebinding and cross-site requests)
  * state-changing requests must be application/json (cross-site HTML forms cannot send that)
  * no CORS headers are ever sent; strict CSP; no inline scripts or styles; static files come from a fixed
    in-memory table (no path traversal is possible because no path is ever opened)
  * request bodies are size-limited, errors never leak stack traces
"""
from __future__ import annotations

import json
import logging
import re
import secrets as _rand
import select
import socket
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__
from .doctor import run_doctor
from .errors import IgrisError, PolicyDenied, SecretStoreUnavailable
from .memory import MemoryRejected
from .tools.specs import TOOLS

log = logging.getLogger("igris.server")
MAX_BODY = 256 * 1024
UI_DIR = Path(__file__).parent / "ui"
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), payment=(), usb=(), serial=(), clipboard-read=()"
_CTYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
           ".svg": "image/svg+xml"}


def load_static() -> dict:
    """Flat table of UI files found in ui/ at startup: {"/name.js": (bytes, content-type)}. Requests are only ever
    answered from this table, so no request path is ever used to open a file (no traversal is possible)."""
    table = {}
    for f in sorted(UI_DIR.iterdir()):
        if f.is_file() and f.suffix in _CTYPES and re.fullmatch(r"[A-Za-z0-9_.\-]+", f.name):
            table["/" + f.name] = (f.read_bytes(), _CTYPES[f.suffix])
    if "/index.html" in table:
        table["/"] = table["/index.html"]
    return table


def _peer_closed(conn) -> bool:
    """True if the browser went away. An SSE client never sends anything after its request, so a readable
    socket means EOF or a reset; checking this every loop frees the stream slot within a second."""
    try:
        readable, _, _ = select.select([conn], [], [], 0)
        if readable:
            return conn.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True
    return False


class HttpError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


class IgrisServer:
    def __init__(self, app, host: str = "127.0.0.1", port: int = 0, token: str | None = None,
                 request_timeout: float = 30.0, max_sse: int = 8):
        if host not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError("Igris only listens on the loopback interface.")
        self.app = app
        self.token = token or _rand.token_urlsafe(32)
        self.host = "127.0.0.1" if host == "localhost" else host
        self._fails: deque = deque()
        self._lock_until = 0.0
        self._codes: dict[str, float] = {}               # one-time launch codes -> expiry (the token is never put in a URL)
        self._code_lock = threading.Lock()
        self._stop = threading.Event()
        self.max_sse, self._sse_n, self._sse_lock = max_sse, 0, threading.Lock()
        self._static = load_static()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = request_timeout                              # a client that stalls mid-request is dropped
            server_version = "Igris"
            sys_version = ""

            def log_message(self, fmt, *a):                       # never log paths/queries/headers (tokens)
                pass

            def do_GET(self): outer._handle(self, "GET")
            def do_POST(self): outer._handle(self, "POST")
            def do_PUT(self): outer._handle(self, "PUT")
            def do_PATCH(self): outer._handle(self, "PATCH")
            def do_DELETE(self): outer._handle(self, "DELETE")
            def do_OPTIONS(self): outer._send(self, 405, {"error": "No CORS: same-origin only."})

        self.httpd = ThreadingHTTPServer((self.host, port), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self._thread: threading.Thread | None = None
        self.routes = self._build_routes()
        app.server = self

    # ── lifecycle ───────────────────────────────────────────────────────────
    def new_code(self, ttl: float = 300.0) -> str:
        code = _rand.token_urlsafe(16)
        with self._code_lock:
            now = time.time()
            self._codes = {c: e for c, e in self._codes.items() if e > now}
            self._codes[code] = now + ttl
        return code

    def redeem(self, code: str) -> str | None:
        """Single use: a launch code is spent the moment it is redeemed, whether or not anyone is watching."""
        with self._code_lock:
            exp = self._codes.pop(code, None) if isinstance(code, str) else None
        return self.token if exp and exp > time.time() else None

    def url_for(self, ttl: float = 300.0) -> str:
        """Address to open. It carries a ONE-TIME code (spent on first load), never the session token itself."""
        return f"http://127.0.0.1:{self.port}/#code={self.new_code(ttl)}"

    @property
    def url(self) -> str:
        return self.url_for(300.0)

    def start(self):
        self._thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.2},
                                        daemon=True, name="http")
        self._thread.start()

    def stop(self):
        self._stop.set()
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass

    # ── plumbing ────────────────────────────────────────────────────────────
    def _allowed_hosts(self) -> set:
        return {f"127.0.0.1:{self.port}", f"localhost:{self.port}", f"[::1]:{self.port}"}

    def _send(self, h, status: int, obj=None, *, raw: bytes | None = None, ctype="application/json", extra=None):
        body = raw if raw is not None else json.dumps(obj, default=str, ensure_ascii=False).encode("utf-8")
        h.send_response(status)
        h.send_header("Content-Type", ctype)
        h.send_header("Content-Length", str(len(body)))
        h.send_header("Content-Security-Policy", CSP)
        h.send_header("X-Content-Type-Options", "nosniff")
        h.send_header("Referrer-Policy", "no-referrer")
        h.send_header("Permissions-Policy", PERMISSIONS_POLICY)
        h.send_header("Cross-Origin-Opener-Policy", "same-origin")
        h.send_header("Cross-Origin-Resource-Policy", "same-origin")
        h.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            h.send_header(k, v)
        h.end_headers()
        h.wfile.write(body)

    def _note_failure(self):
        now = time.time()
        self._fails.append(now)
        while self._fails and now - self._fails[0] > 60:
            self._fails.popleft()
        if len(self._fails) >= 20:
            self._lock_until = now + 60
            self._fails.clear()

    def _auth_ok(self, h) -> bool:
        if time.time() < self._lock_until:
            raise HttpError(429, "Too many failed attempts. Wait a minute.")
        given = h.headers.get("Authorization", "")
        ok = given.startswith("Bearer ") and _rand.compare_digest(given[7:].encode(), self.token.encode())
        if not ok:
            self._note_failure()
        return ok

    def _read_json(self, h) -> dict:
        try:
            n = int(h.headers.get("Content-Length") or 0)
        except ValueError:
            raise HttpError(400, "Bad Content-Length.")
        if n < 0:
            raise HttpError(400, "Bad Content-Length.")
        if n > MAX_BODY:
            raise HttpError(413, "Request too large.")
        if n == 0:
            return {}
        if not (h.headers.get("Content-Type", "").split(";")[0].strip().lower() == "application/json"):
            raise HttpError(415, "Content-Type must be application/json.")
        try:
            data = json.loads(h.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise HttpError(400, "Invalid JSON.")
        if not isinstance(data, dict):
            raise HttpError(400, "Expected a JSON object.")
        return data

    def _handle(self, h, method: str):
        try:
            if h.headers.get("Host", "") not in self._allowed_hosts():
                return self._send(h, 403, {"error": "Bad Host header."})
            origin = h.headers.get("Origin")
            if origin and origin not in {f"http://{x}" for x in self._allowed_hosts()}:
                return self._send(h, 403, {"error": "Cross-origin requests are not allowed."})
            parsed = urlparse(h.path)
            path, query = parsed.path, {k: v[-1] for k, v in parse_qs(parsed.query).items()}
            if method == "GET" and path in self._static:
                raw, ctype = self._static[path]
                return self._send(h, 200, raw=raw, ctype=ctype)
            if not path.startswith("/api/"):
                return self._send(h, 404, {"error": "Not found."})
            if method == "POST" and path == "/api/session":            # trades a one-time launch code for the session token
                if time.time() < self._lock_until:
                    raise HttpError(429, "Too many failed attempts. Wait a minute.")
                tok = self.redeem(self._read_json(h).get("code"))
                if tok is None:
                    self._note_failure()
                    return self._send(h, 401, {"error": "This launch link was already used or has expired."})
                return self._send(h, 200, {"token": tok})
            if not self._auth_ok(h):
                return self._send(h, 401, {"error": "Missing or wrong token."})
            if method == "GET" and path == "/api/events":
                return self._sse(h, query)
            for m, rx, fn in self.routes:
                if m == method:
                    mt = rx.fullmatch(path)
                    if mt:
                        body = self._read_json(h) if method in ("POST", "PUT", "PATCH", "DELETE") else {}
                        status, obj = fn(mt, query, body)
                        return self._send(h, status, obj)
            self._send(h, 404, {"error": "Not found."})
        except HttpError as e:
            self._send(h, e.status, {"error": e.message})
        except PolicyDenied as e:
            self._send(h, 403, {"error": e.user_message})
        except MemoryRejected as e:
            self._send(h, 422, {"error": e.user_message})
        except ValueError as e:
            self._send(h, 400, {"error": str(e)})
        except SecretStoreUnavailable as e:
            self._send(h, 409, {"error": str(e) or e.user_message, "code": e.code})
        except IgrisError as e:
            self._send(h, 502, {"error": e.user_message, "code": e.code})
        except (BrokenPipeError, ConnectionError):
            pass
        except Exception:
            log.exception("request failed")
            try:
                self._send(h, 500, {"error": "Internal error (see the log)."})
            except Exception:
                pass

    def _sse(self, h, query):
        since = int(query["since"]) if query.get("since", "").isdigit() else None
        with self._sse_lock:
            if self._sse_n >= self.max_sse:
                return self._send(h, 429, {"error": "Too many open event streams."})
            self._sse_n += 1
        sub = self.app.bus.subscribe(since)
        try:
            h.connection.settimeout(None)                          # long-lived stream: only writes happen here
            h.send_response(200)
            for k, v in (("Content-Type", "text/event-stream"), ("Cache-Control", "no-store"), ("Connection", "keep-alive"),
                         ("Content-Security-Policy", CSP), ("X-Content-Type-Options", "nosniff")):
                h.send_header(k, v)
            h.end_headers()
            h.wfile.write(b"retry: 2000\n\n")
            h.wfile.flush()
            last_ping = time.time()
            while not self._stop.is_set():
                ev = sub.get(1.0)
                if _peer_closed(h.connection):
                    break
                if ev is None:
                    if time.time() - last_ping >= 15:
                        h.wfile.write(b": ping\n\n"); h.wfile.flush(); last_ping = time.time()
                    continue
                payload = json.dumps(ev["data"], default=str, ensure_ascii=False)
                h.wfile.write(f"id: {ev['id']}\nevent: {ev['type']}\ndata: {payload}\n\n".encode("utf-8"))
                h.wfile.flush()
        except (BrokenPipeError, ConnectionError, OSError):
            pass
        finally:
            sub.close()
            with self._sse_lock:
                self._sse_n -= 1
            h.close_connection = True

    # ── routes ──────────────────────────────────────────────────────────────
    def _build_routes(self):
        a = self.app
        R = []
        def route(method, pattern):
            def deco(fn):
                R.append((method, re.compile(pattern), fn)); return fn
            return deco

        def tool_rows():
            cfg = a.policy.cfg
            return [{"name": s.name, "tier": max(s.tier, int(cfg.tier_overrides.get(s.name, 0))), "base_tier": s.tier,
                     "description": s.description, "internal": s.internal, "undoable": s.undoable,
                     "needs_injection": s.needs_injection, "untrusted_output": s.untrusted_output,
                     "enabled": s.name not in cfg.disabled_tools and not (s.needs_injection and not cfg.input_injection)}
                    for s in TOOLS.values()]

        @route("GET", r"/api/state")
        def state(m, q, b):
            return 200, {"version": __version__, "panic": a.policy.panic, "busy": a.agent.busy, "adapter": a.adapter_name,
                         "providers": a.router.status(), "pending": a.broker.pending(),
                         "transcript": list(a.agent.transcript)[-100:], "keys": a.key_status(),
                         "settings": {"wake_word": a.settings.wake_word, "persona": a.settings.persona,
                                      "voice_enabled": a.settings.voice_enabled,
                                      "provider_order": a.settings.provider_order,
                                      "providers": [{"id": p.id, "kind": p.kind, "base_url": p.base_url, "model": p.model,
                                                     "needs_key": p.needs_key} for p in a.settings.providers]},
                         "counts": {"memory": a.memory.count(), "reminders": len(a.reminders.pending()), "audit": a.audit.count},
                         "tools": tool_rows(), "policy": a.policy.cfg.to_dict(), "routines": list(a.routines.load()),
                         "last_event_id": (a.bus.history()[-1]["id"] if a.bus.history() else 0),
                         "secure_secrets": a.secrets.has_secure_backend, "demo": a.demo, "theme": a.settings.theme,
                         "usage": {"tokens_today": a.usage.tokens_today(metered_only=True), "limit": a.settings.daily_token_limit,
                                   "by_provider": a.usage.today()}}

        @route("POST", r"/api/chat")
        def chat(m, q, b):
            text = b.get("text")
            if not isinstance(text, str) or not text.strip():
                raise HttpError(400, "text is required.")
            if len(text) > 2000:
                raise HttpError(400, "That message is longer than 2000 characters.")
            return 202, {"turn_id": a.agent.submit(text, "ui")}

        @route("POST", r"/api/actions/([A-Za-z0-9]+)/(approve|deny)")
        def resolve(m, q, b):
            try:
                a.broker.resolve(m.group(1), m.group(2) == "approve", "ui", bool(b.get("remember")))
            except PolicyDenied as e:
                raise HttpError(404, e.user_message)
            return 200, {"ok": True}

        @route("POST", r"/api/actions/([A-Za-z0-9]+)/undo")
        def undo(m, q, b):
            return 200, a.agent.undo(m.group(1))

        @route("POST", r"/api/panic")
        def panic(m, q, b):
            if not isinstance(b.get("on"), bool):
                raise HttpError(400, "on must be true or false.")
            a.agent.set_panic(b["on"])
            return 200, {"panic": a.policy.panic}

        @route("GET", r"/api/stats")
        def stats(m, q, b):
            s = a.telemetry.sample()
            if q.get("procs") == "1":
                s["processes"] = a.telemetry.top_processes()
            return 200, s

        @route("GET", r"/api/audit")
        def audit(m, q, b):
            lim = min(500, int(q["limit"])) if q.get("limit", "").isdigit() else 100
            return 200, {"entries": a.audit.tail(lim, q.get("event")), "count": a.audit.count}

        @route("POST", r"/api/audit/verify")
        def audit_verify(m, q, b):
            return 200, a.audit.verify().to_dict()

        @route("GET", r"/api/doctor")
        def doctor(m, q, b):
            return 200, {"findings": run_doctor(a, live=q.get("live") == "1")}

        @route("GET", r"/api/permissions")
        def perms(m, q, b):
            return 200, {"policy": a.policy.cfg.to_dict(), "tools": tool_rows()}

        @route("PUT", r"/api/permissions")
        def perms_put(m, q, b):
            return 200, {"policy": a.apply_permissions(b).to_dict(), "tools": tool_rows()}

        @route("GET", r"/api/memory")
        def mem_list(m, q, b):
            return 200, {"items": a.memory.list(), "count": a.memory.count()}

        @route("GET", r"/api/memory/export")
        def mem_export(m, q, b):
            a.audit.append("user", "memory.export", {"count": a.memory.count()})
            return 200, {"items": a.memory.export()}

        @route("POST", r"/api/memory")
        def mem_add(m, q, b):
            r = a.memory.add(str(b.get("text", "")), str(b.get("category", "note")), "user_ui", pinned=bool(b.get("pinned")))
            a.audit.append("user", "memory.added", {"id": r["id"]})
            return 201, r

        @route("PATCH", r"/api/memory/(m[0-9a-f]+)")
        def mem_patch(m, q, b):
            ok = a.memory.update(m.group(1), b.get("text"), b.get("pinned"), b.get("category"))
            if not ok:
                raise HttpError(404, "No such memory.")
            a.audit.append("user", "memory.updated", {"id": m.group(1)})
            return 200, {"ok": True}

        @route("DELETE", r"/api/memory/(m[0-9a-f]+)")
        def mem_del(m, q, b):
            if not a.memory.delete(m.group(1)):
                raise HttpError(404, "No such memory.")
            a.audit.append("user", "memory.deleted", {"id": m.group(1)})
            return 200, {"ok": True}

        @route("GET", r"/api/keys")
        def keys(m, q, b):
            return 200, {"keys": a.key_status(), "secure": a.secrets.has_secure_backend, "backends": a.secrets.describe()}

        @route("PUT", r"/api/keys/([a-z0-9_\-]+)")
        def key_put(m, q, b):
            key = b.get("key")
            if not isinstance(key, str) or not key.strip():
                raise HttpError(400, "key is required.")
            backend = a.set_key(m.group(1), key)             # the value is never returned or logged
            return 200, {"saved": True, "backend": backend}

        @route("DELETE", r"/api/keys/([a-z0-9_\-]+)")
        def key_del(m, q, b):
            a.delete_key(m.group(1)); return 200, {"deleted": True}

        @route("GET", r"/api/models/([a-z0-9_\-]+)")
        def models(m, q, b):
            return 200, a.list_models(m.group(1))

        @route("PUT", r"/api/providers/([a-z0-9_\-]+)")
        def provider_put(m, q, b):
            a.set_provider(m.group(1), b.get("model"), b.get("base_url")); return 200, {"ok": True}

        @route("PUT", r"/api/provider-order")
        def order_put(m, q, b):
            a.set_provider_order(b.get("order")); return 200, {"ok": True}

        @route("POST", r"/api/providers/([a-z0-9_\-]+)/test")
        def provider_test(m, q, b):
            return 200, a.provider_instance(m.group(1)).check()

        @route("GET", r"/api/routines")
        def routines(m, q, b):
            return 200, {"routines": a.routines.load()}

        @route("PUT", r"/api/routines")
        def routines_put(m, q, b):
            a.save_routines(b.get("routines", {})); return 200, {"ok": True}

        @route("POST", r"/api/routines/([A-Za-z0-9_\- ]+)/run")
        def routine_run(m, q, b):
            name, dry = m.group(1), bool(b.get("dry_run"))
            if dry:
                return 200, a.agent.run_routine(name, True)
            if name not in a.routines.load():
                raise HttpError(404, "No such routine.")
            threading.Thread(target=a.agent.run_routine, args=(name, False), daemon=True, name="routine").start()
            return 202, {"started": name}

        @route("GET", r"/api/reminders")
        def reminders(m, q, b):
            return 200, {"reminders": a.reminders.pending()}

        @route("DELETE", r"/api/reminders/(r[0-9a-f]+)")
        def reminder_del(m, q, b):
            if not a.reminders.cancel(m.group(1)):
                raise HttpError(404, "No such pending reminder.")
            return 200, {"ok": True}

        @route("GET", r"/api/voice")
        def voice(m, q, b):
            try:
                from .audio import availability
                return 200, availability(a)
            except Exception as e:
                return 200, {"available": False, "reason": f"Voice module not loaded: {type(e).__name__}"}

        @route("GET", r"/api/settings")
        def settings_get(m, q, b):
            return 200, {"settings": a.settings_view()}

        @route("PUT", r"/api/settings")
        def settings_put(m, q, b):
            return 200, {"settings": a.apply_settings(b)}

        @route("GET", r"/api/usage")
        def usage_get(m, q, b):
            return 200, {"today": a.usage.today(), "tokens_today": a.usage.tokens_today(metered_only=True), "tokens_today_all": a.usage.tokens_today(),
                         "limit": a.settings.daily_token_limit,
                         "history": a.usage.history(14)}

        @route("GET", r"/api/data")
        def data_get(m, q, b):
            return 200, a.data_summary()

        @route("POST", r"/api/data/wipe")
        def data_wipe(m, q, b):
            return 200, a.wipe(b.get("what"), b.get("confirm", ""))

        @route("GET", r"/api/audit/export")
        def audit_export(m, q, b):
            a.audit.append("user", "audit.export", {"entries": a.audit.count})
            return 200, {"entries": a.audit.tail(10**6)}

        @route("POST", r"/api/voice")
        def voice_set(m, q, b):
            if not isinstance(b.get("enabled"), bool):
                raise HttpError(400, "enabled must be true or false.")
            return 200, a.set_voice(b["enabled"])

        return R
