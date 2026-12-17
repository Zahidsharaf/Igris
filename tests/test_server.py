import http.client, json, os, socket, tempfile, threading, time, unittest
from pathlib import Path

from harness import seq, tc
from igris.app import App
from igris.server import IgrisServer
from test_llm import FakeAPI


def setUpModule():
    os.environ["no_proxy"] = os.environ["NO_PROXY"] = "127.0.0.1,localhost"


def wait_for(pred, timeout=5.0, step=0.03):
    end = time.time() + timeout
    while time.time() < end:
        v = pred()
        if v: return v
        time.sleep(step)
    return pred()


class SSE:
    def __init__(self, srv, since=0):
        self.events, self.closed = [], False
        self.conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=30)
        self.conn.request("GET", f"/api/events?since={since}", headers={"Authorization": f"Bearer {srv.token}"})
        self.sock = self.conn.sock                  # http.client detaches this after getresponse() for close-delimited bodies
        self.resp = self.conn.getresponse()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        ev = {}
        try:
            for raw in self.resp:
                line = raw.decode().rstrip("\n")
                if line.startswith(":") or line.startswith("retry"): continue
                if not line:
                    if ev: self.events.append(ev); ev = {}
                    continue
                k, _, v = line.partition(": ")
                ev[k] = json.loads(v) if k == "data" else v
        except Exception:
            pass

    def types(self): return [e.get("event") for e in self.events]
    def find(self, t): return [e["data"] for e in self.events if e.get("event") == t]
    def close(self):                       # close like a browser tab does: FIN on the real socket, not just the wrapper
        for fn in (lambda: self.sock.shutdown(socket.SHUT_RDWR), self.sock.close, self.resp.close, self.conn.close):
            try: fn()
            except Exception: pass


class Base(unittest.TestCase):
    script = None

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); root = Path(self.tmp.name)
        self.docs = root / "Documents"; self.docs.mkdir()
        self.app = App(root / "home", adapter_name="fake", inproc=True, allow_insecure_secrets=True,
                       scripted=self.script or seq())
        self.app.apply_permissions({"allowed_folders": [str(self.docs)]})
        self.app.start()
        self.srv = IgrisServer(self.app); self.srv.start()
        self.adapter = self.app.executor._core.adapter

    def tearDown(self):
        self.app.shutdown("test"); self.tmp.cleanup()

    def req(self, method, path, body=None, token="default", headers=None, host=None, raw=None, ctype="application/json"):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=10)
        h = dict(headers or {})
        if token == "default": token = self.srv.token
        if token: h["Authorization"] = f"Bearer {token}"
        if host: h["Host"] = host
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if data is not None: h["Content-Type"] = ctype
        c.request(method, path, body=data, headers=h)
        r = c.getresponse(); txt = r.read().decode()
        try: obj = json.loads(txt)
        except ValueError: obj = txt
        hdrs = {k.lower(): v for k, v in r.getheaders()}; c.close()
        return r.status, obj, hdrs

    def get(self, p, **k): return self.req("GET", p, **k)
    def post(self, p, b=None, **k): return self.req("POST", p, {} if b is None else b, **k)


class Security(Base):
    def test_requires_token(self):
        self.assertEqual(self.get("/api/state", token=None)[0], 401)
        self.assertEqual(self.get("/api/state", token="wrong")[0], 401)
        self.assertEqual(self.get("/api/state")[0], 200)

    def test_lockout_after_guessing(self):
        for _ in range(20): self.get("/api/state", token="guess")
        self.assertEqual(self.get("/api/state")[0], 429)              # even the right token is paused for a minute

    def test_dns_rebinding_host_header_rejected(self):
        for h in ("evil.example.com", f"evil.example.com:{self.srv.port}", "127.0.0.1:1"):
            self.assertEqual(self.get("/api/state", host=h)[0], 403, h)
        self.assertEqual(self.get("/api/state", host=f"localhost:{self.srv.port}")[0], 200)

    def test_missing_host_header_rejected(self):
        so = socket.create_connection(("127.0.0.1", self.srv.port), timeout=5)
        so.sendall(f"GET /api/state HTTP/1.1\r\nAuthorization: Bearer {self.srv.token}\r\nConnection: close\r\n\r\n".encode())
        data = so.recv(4096).decode(); so.close(); self.assertIn("403", data.split("\r\n")[0])

    def test_cross_site_origin_rejected_and_no_cors_headers(self):
        s, _, _ = self.post("/api/chat", {"text": "hi"}, headers={"Origin": "http://evil.example.com"}); self.assertEqual(s, 403)
        s, _, h = self.get("/api/state", headers={"Origin": f"http://127.0.0.1:{self.srv.port}"})
        self.assertEqual(s, 200); self.assertFalse([k for k in h if k.startswith("access-control")])
        self.assertEqual(self.req("OPTIONS", "/api/state")[0], 405)

    def test_json_content_type_required_blocks_html_form_csrf(self):
        s, _, _ = self.req("POST", "/api/panic", raw=b"on=true", ctype="application/x-www-form-urlencoded"); self.assertEqual(s, 415)
        s, _, _ = self.req("POST", "/api/panic", raw=b"on=true", ctype="text/plain"); self.assertEqual(s, 415)
        self.assertFalse(self.app.policy.panic)

    def test_security_headers(self):
        _, _, h = self.get("/api/state")
        self.assertIn("default-src 'none'", h["content-security-policy"]); self.assertEqual(h["x-content-type-options"], "nosniff")
        self.assertEqual(h["cache-control"], "no-store"); self.assertEqual(h["referrer-policy"], "no-referrer")
        self.assertNotIn("python", h.get("server", "").lower())

    def test_only_loopback_allowed(self):
        with self.assertRaises(ValueError): IgrisServer(self.app, host="0.0.0.0")
        with self.assertRaises(ValueError): IgrisServer(self.app, host="192.168.1.5")
        self.assertEqual(self.srv.host, "127.0.0.1"); self.assertEqual(self.srv.httpd.server_address[0], "127.0.0.1")

    def test_body_limits_and_bad_json(self):
        self.assertEqual(self.req("POST", "/api/chat", raw=b"x" * 300_000)[0], 413)
        self.assertEqual(self.req("POST", "/api/chat", raw=b"{nope")[0], 400)
        self.assertEqual(self.req("POST", "/api/chat", raw=b"[1,2]")[0], 400)
        self.assertEqual(self.post("/api/chat", {"text": "x" * 2001})[0], 400)
        self.assertEqual(self.post("/api/chat", {"text": 5})[0], 400)

    def test_no_file_serving_or_traversal(self):
        for p in ("/../../etc/passwd", "/..%2f..%2fetc/passwd", "/igris.audit", "/api", "/config.json", "/%2e%2e/x"):
            self.assertIn(self.get(p)[0], (401, 404), p)
        self.assertEqual(self.get("/nope.js", token=None)[0], 404)

    def test_errors_do_not_leak_internals(self):
        s, o, _ = self.get("/api/models/gemini")          # no key saved -> clean 403, no traceback
        self.assertEqual(s, 403); self.assertNotIn("Traceback", json.dumps(o))


class ChatFlow(Base):
    script = None

    def test_fast_path_over_http_with_live_events(self):
        sse = SSE(self.srv)
        try:
            s, o, _ = self.post("/api/chat", {"text": "set volume to 33"}); self.assertEqual((s, "turn_id" in o), (202, True))
            wait_for(lambda: "turn.finished" in sse.types())
            self.assertEqual(self.adapter.volume, 33)
            t = sse.types()
            for needed in ("chat.message", "turn.started", "action.proposed", "action.running", "action.result", "turn.finished"):
                self.assertIn(needed, t)
            self.assertLess(t.index("action.proposed"), t.index("action.result"))
            res = sse.find("action.result")[0]; self.assertEqual((res["status"], res["tool"]), ("verified", "set_volume"))
            st = self.get("/api/state")[1]; self.assertEqual([m["role"] for m in st["transcript"]], ["user", "assistant"])
            sse2 = SSE(self.srv, since=0); wait_for(lambda: len(sse2.events) >= len(sse.events)); sse2.close()      # replay works
            self.assertGreaterEqual(len(sse2.events), 6)
        finally: sse.close()

    def test_stats_are_real(self):
        s, o, _ = self.get("/api/stats?procs=1")
        self.assertEqual(s, 200); self.assertTrue(0 <= o["cpu"] <= 100); self.assertTrue(0 < o["mem"] <= 100)
        self.assertGreater(o["mem_total_gb"], 0); self.assertTrue(o["processes"])
        self.assertGreaterEqual(o["net_down_mbps"], 0)


class ApprovalFlow(Base):
    def setUp(self):
        self.f = None
        super().setUp()
        self.f = self.docs / "doomed.txt"; self.f.write_text("bye")
        self.app.router.providers[0].script = seq(tc("delete_path", {"path": str(self.f)}), "ok")

    def test_approve_over_http_then_undo(self):
        sse = SSE(self.srv)
        try:
            self.post("/api/chat", {"text": "get rid of doomed.txt"})
            need = wait_for(lambda: sse.find("action.needs_approval"))
            self.assertTrue(need); aid = need[0]["id"]; self.assertEqual((need[0]["tier"], need[0]["min_source"]), (3, "ui"))
            self.assertTrue(self.f.exists()); self.assertEqual(self.get("/api/state")[1]["pending"][0]["id"], aid)
            self.assertEqual(self.post(f"/api/actions/{aid}/approve")[0], 200)
            wait_for(lambda: "turn.finished" in sse.types()); self.assertFalse(self.f.exists())
            self.assertEqual(self.post(f"/api/actions/{aid}/approve")[0], 404)       # cannot approve twice
            self.assertEqual(self.post(f"/api/actions/{aid}/undo")[1]["ok"], True); self.assertEqual(self.f.read_text(), "bye")
        finally: sse.close()

    def test_deny_over_http(self):
        sse = SSE(self.srv)
        try:
            self.post("/api/chat", {"text": "get rid of doomed.txt"})
            aid = wait_for(lambda: sse.find("action.needs_approval"))[0]["id"]
            self.post(f"/api/actions/{aid}/deny"); wait_for(lambda: "turn.finished" in sse.types())
            self.assertTrue(self.f.exists()); self.assertEqual(sse.find("action.result")[-1]["status"], "declined")
        finally: sse.close()

    def test_panic_over_http_cancels_pending(self):
        sse = SSE(self.srv)
        try:
            self.post("/api/chat", {"text": "get rid of doomed.txt"}); wait_for(lambda: sse.find("action.needs_approval"))
            self.assertEqual(self.post("/api/panic", {"on": True})[1]["panic"], True)
            wait_for(lambda: "turn.finished" in sse.types()); self.assertTrue(self.f.exists()); self.assertEqual(self.get("/api/state")[1]["pending"], [])
            self.assertEqual(self.post("/api/panic", {"on": "yes"})[0], 400)
        finally: sse.close()


class Permissions(Base):
    def test_validation(self):
        root = Path(self.tmp.name); ok = root / "ok"; ok.mkdir()
        bad = [{"allowed_folders": [str(root / "missing")]}, {"allowed_folders": ["/"]}, {"allowed_folders": [str(Path.home())]},
               {"allowed_folders": [str(self.app.paths.home)]}, {"allowed_folders": [str(self.app.paths.data)]},
               {"allowed_folders": [str(root)]},                                    # contains Igris' own folder
               {"allowed_folders": ["relative/path"]}, {"allowed_folders": [""]},
               {"apps": {"x": "C:\\Windows\\System32\\cmd.exe"}}, {"apps": {"x": "../evil.exe"}}, {"apps": {"X Y!": "a.exe"}},
               {"sites": {"x": "http://example.com"}}, {"sites": {"x": "https://127.0.0.1"}}, {"allowed_domains": ["not a domain"]},
               {"disabled_tools": ["nope"]}, {"tier_overrides": {"set_volume": 9}}, {"input_injection": "yes"}, {"bogus": 1},
               {"confirm_ttl": True}]
        for b in bad:
            s, o, _ = self.req("PUT", "/api/permissions", b); self.assertEqual(s, 400, b); self.assertIn("error", o)
        self.assertEqual(self.req("PUT", "/api/permissions", {"allowed_folders": [str(self.docs), str(ok)]})[0], 200)

    def test_changes_reach_the_executor_and_policy_and_are_audited(self):
        new = Path(self.tmp.name) / "newdir"; new.mkdir(); (new / "x.txt").write_text("hello")
        self.app.router = self.app.router
        r = self.app.executor.call("read_file", {"path": str(new / "x.txt")}); self.assertFalse(r.ok)
        self.assertEqual(self.req("PUT", "/api/permissions", {"allowed_folders": [str(self.docs), str(new)]})[0], 200)
        r = self.app.executor.call("read_file", {"path": str(new / "x.txt")}); self.assertTrue(r.ok)
        self.assertEqual(self.app.policy.cfg.allowed_folders[-1], os.path.realpath(new))
        self.assertTrue([e for e in self.app.audit.tail(20) if e["event"] == "permissions.changed"])
        self.assertTrue(json.loads(self.app.paths.policy.read_text())["allowed_folders"])         # persisted

    def test_input_injection_toggle_changes_what_the_model_sees(self):
        names = lambda: [t["name"] for t in self.app.agent._visible_tools()]
        self.assertNotIn("click", names())
        self.req("PUT", "/api/permissions", {"input_injection": True}); self.assertIn("click", names())
        self.req("PUT", "/api/permissions", {"input_injection": False, "disabled_tools": ["set_volume"]})
        self.assertNotIn("click", names()); self.assertNotIn("set_volume", names())
        rows = {t["name"]: t for t in self.get("/api/permissions")[1]["tools"]}; self.assertFalse(rows["set_volume"]["enabled"])


class KeysAndModels(Base):
    KEY = "AIza" + "Q" * 35

    def test_keys_are_write_only(self):
        s, o, _ = self.req("PUT", "/api/keys/gemini", {"key": self.KEY}); self.assertEqual((s, o["saved"]), (200, True))
        everything = json.dumps([self.get(p)[1] for p in ("/api/keys", "/api/state", "/api/permissions", "/api/doctor", "/api/audit?limit=500")])
        self.assertNotIn(self.KEY, everything); self.assertNotIn("QQQQQQQQ", everything)
        self.assertTrue(self.get("/api/keys")[1]["keys"]["gemini"]["saved"])
        self.assertNotIn("QQQQQQQQ", self.app.paths.audit.read_text())
        self.assertEqual(self.req("DELETE", "/api/keys/gemini")[0], 200); self.assertFalse(self.get("/api/keys")[1]["keys"]["gemini"]["saved"])

    def test_placeholders_and_unknown_providers_rejected(self):
        for k in ("your_key_here", "PASTE_YOUR_KEY_HERE", "", "   "):
            self.assertEqual(self.req("PUT", "/api/keys/gemini", {"key": k})[0], 400, k)
        self.assertEqual(self.req("PUT", "/api/keys/nope", {"key": "real-key-1234567890"})[0], 400)

    def test_model_selection_rules(self):
        for m in ("PASTE_MODEL_NAME_FROM_PROVIDER_DOCS", "", "bad name!", "x" * 101):
            self.assertEqual(self.req("PUT", "/api/providers/gemini", {"model": m})[0], 400, m)
        self.assertEqual(self.req("PUT", "/api/providers/gemini", {"model": "gemini-3.5-flash-lite"})[0], 200)
        self.assertEqual(self.req("PUT", "/api/providers/gemini", {"base_url": "http://evil.example.com/v1"})[0], 400)
        self.assertEqual(self.req("PUT", "/api/providers/ollama", {"base_url": "http://localhost:11434/v1"})[0], 200)
        self.assertEqual(self.req("PUT", "/api/provider-order", {"order": ["ghost"]})[0], 400)

    def test_live_model_list_filters_and_suggests(self):
        api = FakeAPI()
        try:
            self.app._scripted = None
            self.req("PUT", "/api/providers/openai", {"base_url": api.url}); self.req("PUT", "/api/keys/openai", {"key": "sk-real-looking-key-123456789"})
            api.queue(200, {"data": [{"id": "gpt-4o-mini"}, {"id": "text-embedding-3"}, {"id": "gpt-5-pro"}]})
            s, o, _ = self.get("/api/models/openai"); self.assertEqual(s, 200)
            self.assertEqual(o["models"], ["gpt-4o-mini", "gpt-5-pro"]); self.assertEqual(o["suggested"], "gpt-4o-mini")
            self.assertEqual(api.requests[0]["headers"]["authorization"], "Bearer sk-real-looking-key-123456789")
            api.queue(401, "no"); s, o, _ = self.post("/api/providers/openai/test"); self.assertEqual(o["code"], "auth_rejected")
        finally: api.close()


class MemoryApi(Base):
    def test_crud_and_refusals(self):
        s, o, _ = self.post("/api/memory", {"text": "my tea is jasmine", "category": "preference", "pinned": True}); self.assertEqual(s, 201)
        mid = o["id"]; items = self.get("/api/memory")[1]["items"]; self.assertEqual((items[0]["text"], items[0]["pinned"]), ("my tea is jasmine", True))
        self.assertEqual(self.req("PATCH", f"/api/memory/{mid}", {"text": "my tea is oolong"})[0], 200)
        self.assertEqual(self.post("/api/memory", {"text": "my password is hunter2"})[0], 422)
        self.assertEqual(self.post("/api/memory", {"text": "card 4111 1111 1111 1111"})[0], 422)
        self.assertEqual(self.get("/api/memory/export")[1]["items"][0]["text"], "my tea is oolong")
        self.assertEqual(self.req("DELETE", f"/api/memory/{mid}")[0], 200); self.assertEqual(self.req("DELETE", f"/api/memory/{mid}")[0], 404)
        self.assertNotIn("oolong", self.app.paths.audit.read_text())              # memory text never enters the audit log


class DoctorApi(Base):
    def test_real_findings_and_secret_scan_never_prints_values(self):
        leak = self.app.paths.home / "notes.txt"; leak.write_text("my key sk-ant-api03-" + "Z" * 40)
        f = self.get("/api/doctor")[1]["findings"]; blob = json.dumps(f)
        self.assertEqual({x["area"] for x in f} >= {"system", "dependencies", "storage", "secrets", "audit", "policy", "executor", "models", "network"}, True)
        hit = [x for x in f if x["severity"] == "error" and "API-key-like" in x["title"]]
        self.assertTrue(hit); self.assertIn("notes.txt", hit[0]["detail"]); self.assertNotIn("ZZZZZZ", blob)
        leak.unlink()
        self.assertFalse([x for x in self.get("/api/doctor")[1]["findings"] if "API-key-like" in x["title"]])

    def test_detects_audit_tampering(self):
        self.post("/api/chat", {"text": "set volume to 20"}); wait_for(lambda: self.app.audit.count > 4)
        lines = self.app.paths.audit.read_text().splitlines(); e = json.loads(lines[2]); e["actor"] = "mallory"; lines[2] = json.dumps(e)
        self.app.paths.audit.write_text("\n".join(lines) + "\n")
        bad = [x for x in self.get("/api/doctor")[1]["findings"] if x["area"] == "audit"]; self.assertEqual(bad[0]["severity"], "error")
        self.assertFalse(self.post("/api/audit/verify")[1]["ok"])

    def test_reports_listening_address_and_executor(self):
        f = self.get("/api/doctor")[1]["findings"]
        self.assertTrue([x for x in f if x["area"] == "network" and x["severity"] == "ok" and "this computer only" in x["title"]])
        self.assertTrue([x for x in f if x["area"] == "executor" and x["severity"] == "ok"])


class RoutinesAndReminders(Base):
    def test_dry_run_and_real_run(self):
        s, o, _ = self.post("/api/routines/night/run", {"dry_run": True}); self.assertEqual(s, 200)
        self.assertEqual([x["decision"] for x in o["steps"]], ["allow", "allow"]); self.assertEqual(self.adapter.brightness, 60)
        self.assertEqual(self.post("/api/routines/night/run", {})[0], 202)
        # Brightness is applied first. Wait for both steps, or the volume assert races the second one.
        wait_for(lambda: (self.adapter.brightness, self.adapter.volume) == (25, 15))
        self.assertEqual((self.adapter.brightness, self.adapter.volume), (25, 15))
        self.assertEqual(self.post("/api/routines/ghost/run", {})[0], 404)
        bad = {"routines": {"x": {"steps": [{"tool": "format_disk"}]}}}; self.assertEqual(self.req("PUT", "/api/routines", bad)[0], 400)

    def test_reminders_api(self):
        self.post("/api/chat", {"text": "remind me to stretch in 10 minutes"}); wait_for(lambda: self.app.reminders.pending())
        rid = self.get("/api/reminders")[1]["reminders"][0]["id"]
        self.assertEqual(self.req("DELETE", f"/api/reminders/{rid}")[0], 200); self.assertEqual(self.req("DELETE", f"/api/reminders/{rid}")[0], 404)


if __name__ == "__main__":
    unittest.main()


class HttpRobustness(Base):
    def raw(self, data: bytes, wait=1.0, srv=None):
        s = socket.create_connection(("127.0.0.1", (srv or self.srv).port), timeout=5); s.sendall(data); time.sleep(wait)
        try: out = s.recv(4096)
        except Exception: out = b"<closed>"
        s.close(); return out

    def test_negative_and_garbage_content_length_do_not_hang(self):
        for cl in ("-5", "abc"):
            t0 = time.time()
            out = self.raw(f"POST /api/chat HTTP/1.1\r\nHost: 127.0.0.1:{self.srv.port}\r\nAuthorization: Bearer {self.srv.token}\r\nContent-Type: application/json\r\nContent-Length: {cl}\r\n\r\n".encode(), wait=0.3)
            self.assertIn(b"400", out.split(b"\r\n")[0]); self.assertLess(time.time() - t0, 3)

    def test_stalled_client_is_dropped(self):
        srv = IgrisServer(self.app, request_timeout=1.0); srv.start()
        try:
            out = self.raw(f"GET /api/state HTTP/1.1\r\nHost: 127.0.0.1:{srv.port}\r\n".encode(), wait=2.5, srv=srv)   # never finishes the request
            self.assertIn(out, (b"", b"<closed>"))
        finally: srv.stop()

    def test_sse_connections_are_capped_and_freed(self):
        srv = IgrisServer(self.app, max_sse=2); srv.start()
        try:
            a, b = SSE(srv), SSE(srv); time.sleep(0.3)
            c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5); c.request("GET", "/api/events", headers={"Authorization": f"Bearer {srv.token}"})
            self.assertEqual(c.getresponse().status, 429); c.close()
            a.close(); time.sleep(1.6)
            d = SSE(srv); time.sleep(0.3); self.assertEqual(d.resp.status, 200); d.close(); b.close()
        finally: srv.stop()


class VoiceApi(Base):
    def test_status_and_clean_failure_without_audio_stack(self):
        s, o, _ = self.get("/api/voice"); self.assertEqual(s, 200)
        self.assertIn("available", o); self.assertEqual(o["wake_word"], "arise")
        if not o["available"]:
            s, o2, _ = self.post("/api/voice", {"enabled": True}); self.assertEqual(s, 400); self.assertIn("pip install", o2["error"])
        self.assertEqual(self.post("/api/voice", {"enabled": "yes"})[0], 400)


class LaunchCodes(Base):
    def post_code(self, code, token=None):
        return self.req("POST", "/api/session", {"code": code}, token=token)

    def test_url_carries_a_one_time_code_never_the_token(self):
        url = self.srv.url_for(60); self.assertIn("#code=", url); self.assertNotIn(self.srv.token, url); self.assertNotIn("token=", url)

    def test_code_is_single_use(self):
        code = self.srv.new_code()
        s, o, _ = self.post_code(code); self.assertEqual((s, o["token"]), (200, self.srv.token))
        self.assertEqual(self.post_code(code)[0], 401)                              # already spent: replaying the link fails

    def test_expired_and_forged_codes_are_rejected(self):
        code = self.srv.new_code(); self.srv._codes[code] = time.time() - 1
        self.assertEqual(self.post_code(code)[0], 401)
        for bad in ("", "x" * 5, None, 123, "../../etc/passwd"): self.assertEqual(self.post_code(bad)[0], 401, repr(bad))

    def test_guessing_codes_triggers_the_lockout(self):
        for _ in range(20): self.post_code("guess-" + os.urandom(4).hex())
        self.assertEqual(self.post_code(self.srv.new_code())[0], 429)
        self.assertEqual(self.get("/api/state")[0], 429)

    def test_session_endpoint_still_obeys_host_and_origin_rules(self):
        code = self.srv.new_code()
        self.assertEqual(self.req("POST", "/api/session", {"code": code}, host="evil.example.com")[0], 403)
        self.assertEqual(self.req("POST", "/api/session", {"code": code}, headers={"Origin": "http://evil.example.com"})[0], 403)
        self.assertEqual(self.post_code(code)[0], 200)                              # the blocked attempts did not spend it

    def test_permissions_policy_header_denies_camera_and_mic(self):
        h = self.get("/api/state")[2]["permissions-policy"]
        for feat in ("camera=()", "microphone=()", "geolocation=()"): self.assertIn(feat, h)

    def test_every_ui_module_is_served_from_the_flat_table_only(self):
        for name in os.listdir(os.path.join(os.path.dirname(__file__), "..", "src", "igris", "ui")):
            if name.endswith((".js", ".css", ".html", ".svg")):
                s, body, h = self.get("/" + name, token=None); self.assertEqual(s, 200, name)
                if name.endswith(".js"): self.assertIn("javascript", h["content-type"])
        for bad in ("/ui/app.js", "/../app.js", "/%2e%2e/app.js", "/sub/app.js"): self.assertEqual(self.get(bad, token=None)[0], 404, bad)


class SensitiveFiles(Base):
    NAMES = [".env", ".env.production", "prod.env", "server.pem", "id_rsa", "id_ed25519.pub", "passwords.kdbx", "my_passwords.txt",
             "credentials.json", "secrets.yaml", "wallet.dat", "key.pfx", "client.ovpn", "API.KEY"]

    def test_secret_style_files_cannot_be_read_even_inside_allowed_folders(self):
        for n in self.NAMES:
            (self.docs / n).write_text("TOPSECRET"); r = self.app.executor.call("read_file", {"path": str(self.docs / n)})
            self.assertFalse(r.ok, n); self.assertIn("secrets or credentials", r.spoken); self.assertNotIn("TOPSECRET", json.dumps(r.to_dict()))
        (self.docs / "notes.txt").write_text("fine"); self.assertTrue(self.app.executor.call("read_file", {"path": str(self.docs / "notes.txt")}).ok)

    def test_listing_still_works_and_policy_denies_before_execution(self):
        from igris.policy import TurnContext
        from igris.tools.specs import get_spec
        (self.docs / ".env").write_text("x")
        self.assertIn(".env", self.app.executor.call("list_folder", {"path": str(self.docs)}).data["entries"])
        d = self.app.policy.decide(get_spec("read_file"), {"path": str(self.docs / ".env"), "max_chars": 100}, TurnContext())
        self.assertEqual(d.kind, "deny")

    def test_list_is_editable_and_validated_over_http(self):
        (self.docs / "diary.txt").write_text("dear diary")
        self.assertEqual(self.req("PUT", "/api/permissions", {"sensitive_globs": ["*.kdbx", "diary*"]})[0], 200)
        self.assertFalse(self.app.executor.call("read_file", {"path": str(self.docs / "diary.txt")}).ok)
        for bad in (["../x"], ["a/b"], [""], "notalist", ["x" * 61], [5]):
            self.assertEqual(self.req("PUT", "/api/permissions", {"sensitive_globs": bad})[0], 400, bad)
