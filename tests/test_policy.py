import os, sys, tempfile, threading, time, unittest
from pathlib import Path

from igris.config import PolicyConfig
from igris.errors import PolicyDenied
from igris.guards import (Guard, GuardConfig, check_path_syntax, is_within, resolve_args)
from igris.tools.specs import TOOLS, get_spec, llm_tools
from igris.policy import PolicyEngine, TurnContext
from igris.confirm import ApprovalBroker
from igris.events import EventBus


class PathSyntaxTests(unittest.TestCase):
    BAD = ["", "  ", "..\\x", "C:\\a\\..\\b", "a/../b", "\\\\server\\share\\x", "\\\\?\\C:\\x", "//./pipe/x",
           "C:\\x:stream", "C:\\dir\\CON", "dir/nul.txt", "COM1", "name.", "dir /file.txt", "dir./file.txt", "a*b", "a?b", "a|b", "a<b",
           "x\x00y", "x" * 1001, "C:\\Users\\a\\AUX.log"]
    GOOD = ["C:\\Users\\Zahid Sharaf\\Documents\\report (1).pdf", "C:/Users/a/Documents/a&b [final].txt",
            "/home/u/docs/file.txt", "relative/dir/file.txt", "C:\\Users\\a\\.config\\x.txt"]

    def test_bad(self):
        for p in self.BAD:
            with self.assertRaises(PolicyDenied, msg=repr(p)):
                check_path_syntax(p)

    def test_good(self):
        for p in self.GOOD:
            self.assertEqual(check_path_syntax(p), p.strip())


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        r = Path(self.t.name)
        self.docs = r / "Documents"; self.docs2 = r / "Documents2"; self.outside = r / "outside"
        self.scripts = r / "scripts"; self.secret = r / "Documents" / "igris_home"
        for d in (self.docs, self.docs2, self.outside, self.scripts, self.secret):
            d.mkdir(parents=True)
        (self.docs / "a.txt").write_text("a"); (self.outside / "o.txt").write_text("o")
        (self.scripts / "ok.py").write_text("print(1)"); (self.scripts / "no.txt").write_text("x")
        try:
            os.symlink(self.outside, self.docs / "link_out"); self.link_ok = True
        except (OSError, NotImplementedError):                       # Windows without symlink privilege
            self.link_ok = False
        self.g = Guard(GuardConfig(allowed_folders=[str(self.docs)], script_dirs=[str(self.scripts)],
                                   apps={"chrome": "chrome.exe", "VS Code": "Code.exe"},
                                   sites={"youtube": "https://www.youtube.com"},
                                   protected_extra=[str(self.secret)]))

    def tearDown(self): self.t.cleanup()

    def test_paths(self):
        self.assertTrue(self.g.path(str(self.docs / "a.txt")).endswith("a.txt"))
        self.assertTrue(self.g.path(str(self.docs)))                         # the root itself
        bad_paths = [str(self.outside / "o.txt"), str(self.docs2 / "x"),       # outside / prefix trick
                     str(self.secret / "x"),                                    # protected inside allowed
                     str(self.docs / ".." / "outside" / "o.txt")]               # traversal
        if self.link_ok: bad_paths.append(str(self.docs / "link_out" / "o.txt"))   # symlink escape
        for bad in bad_paths:
            with self.assertRaises(PolicyDenied, msg=bad):
                self.g.path(bad)

    def test_new_path(self):
        self.assertTrue(self.g.new_path(str(self.docs / "new.txt")).endswith("new.txt"))
        with self.assertRaises(PolicyDenied): self.g.new_path(str(self.docs))          # not strictly inside
        with self.assertRaises(PolicyDenied): self.g.new_path(str(self.outside / "n.txt"))
        if self.link_ok:
            with self.assertRaises(PolicyDenied): self.g.new_path(str(self.docs / "link_out" / "n.txt"))

    def test_script(self):
        self.assertTrue(self.g.script(str(self.scripts / "ok.py")))
        for bad in (str(self.scripts / "no.txt"), str(self.docs / "a.py"), "/etc/x.py"):
            with self.assertRaises(PolicyDenied): self.g.script(bad)

    def test_no_folders_means_deny(self):
        with self.assertRaises(PolicyDenied): Guard(GuardConfig()).path("/tmp/x")

    def test_app_and_site(self):
        self.assertEqual(self.g.app("Chrome"), "chrome.exe")
        self.assertEqual(self.g.app("vs code"), "Code.exe")
        self.assertEqual(self.g.app("chrome.exe"), "chrome.exe")
        for bad in ("C:\\Windows\\System32\\cmd.exe", "powershell", "", None):
            with self.assertRaises(PolicyDenied): self.g.app(bad)
        self.assertEqual(self.g.site("YouTube"), "https://www.youtube.com")
        with self.assertRaises(PolicyDenied): self.g.site("evil")

    def test_urls(self):
        self.assertEqual(self.g.url("https://example.com/a?b=1"), "https://example.com/a?b=1")
        for bad in ("http://example.com", "javascript:alert(1)", "file:///C:/x", "https://user:pw@example.com",
                    "https://example.com@evil.com", "https://127.0.0.1/", "https://192.168.1.5/", "https://[::1]/",
                    "https://localhost/", "https://printer.local/", "https://intranet/", "https://example.com:8443/",
                    "https://" + "a" * 2000 + ".com", "", "ftp://example.com"):
            with self.assertRaises(PolicyDenied, msg=bad): self.g.url(bad)
        g = Guard(GuardConfig(allowed_domains=["example.com"]))
        self.assertTrue(g.url("https://www.example.com/x")); 
        with self.assertRaises(PolicyDenied): g.url("https://notexample.com/")
        with self.assertRaises(PolicyDenied): g.url("https://example.com.evil.com/")

    def test_process(self):
        self.assertEqual(self.g.process("notepad.exe"), "notepad.exe")
        for bad in ("explorer.exe", "Explorer", "svchost", "python.exe", "lsass.exe", "a;b", "", "x" * 70,
                    os.path.basename(sys.executable)):
            with self.assertRaises(PolicyDenied, msg=bad): self.g.process(bad)

    def test_resolve_args_uses_schema_kinds(self):
        r = resolve_args(get_spec("move_path"), {"source": str(self.docs / "a.txt"),
                                                 "dest": str(self.docs / "b.txt")}, self.g)
        self.assertEqual(set(r), {"source", "dest"})
        with self.assertRaises(PolicyDenied):
            resolve_args(get_spec("delete_path"), {"path": str(self.outside / "o.txt")}, self.g)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.docs = Path(self.t.name) / "Documents"; self.docs.mkdir()
        (self.docs / "a.txt").write_text("x")
        self.now = [1000.0]
        self.cfg = PolicyConfig(allowed_folders=[str(self.docs)])
        self.pe = PolicyEngine(self.cfg, clock=lambda: self.now[0])
        self.ctx = TurnContext()

    def tearDown(self): self.t.cleanup()

    def d(self, tool, args=None, ctx=None):
        spec = get_spec(tool)
        return self.pe.decide(spec, spec.schema.validate(args or {}), ctx or self.ctx)

    def test_every_tool_has_valid_metadata(self):
        for name, s in TOOLS.items():
            self.assertIn(s.tier, (0, 1, 2, 3), name)
            self.assertTrue(s.description and s.fmt, name)
            s.schema.json_schema()
        self.assertEqual(len(llm_tools()), len(TOOLS))
        self.assertEqual(len(llm_tools({"click"})), len(TOOLS) - 1)

    def test_tier_mapping(self):
        self.assertEqual(self.d("system_stats").kind, "allow")
        self.assertEqual(self.d("set_volume", {"level": 30}).kind, "allow")
        d2 = self.d("create_folder", {"path": str(self.docs / "n")})
        self.assertEqual((d2.kind, d2.min_source, d2.grantable), ("confirm", "any", True))
        d3 = self.d("delete_path", {"path": str(self.docs / "a.txt")})
        self.assertEqual((d3.kind, d3.min_source, d3.tier), ("confirm", "ui", 3))

    def test_arg_guard_denies_even_t0(self):
        d = self.d("read_file", {"path": "/etc/passwd"})
        self.assertEqual(d.kind, "deny")

    def test_input_injection_off_by_default(self):
        self.assertEqual(self.d("type_text", {"text": "hi"}).kind, "deny")
        self.cfg.input_injection = True; self.pe.reload(self.cfg)
        self.assertEqual(self.d("type_text", {"text": "hi"}).kind, "confirm")

    def test_disabled_tool(self):
        self.cfg.disabled_tools = ["set_volume"]; self.pe.reload(self.cfg)
        self.assertEqual(self.d("set_volume", {"level": 5}).kind, "deny")

    def test_overrides_only_raise(self):
        self.cfg.tier_overrides = {"delete_path": 0, "set_volume": 3}; self.pe.reload(self.cfg)
        self.assertEqual(self.d("delete_path", {"path": str(self.docs / "a.txt")}).tier, 3)   # cannot lower
        self.assertEqual(self.d("set_volume", {"level": 5}).tier, 3)                           # can raise

    def test_taint_escalates_one_tier(self):
        c = TurnContext(); c.taint("read_file")
        self.assertEqual(self.d("set_volume", {"level": 5}, c).kind, "confirm")          # T1 -> T2
        d = self.d("create_folder", {"path": str(self.docs / "n")}, c)
        self.assertEqual((d.tier, d.grantable, d.kind), (3, False, "confirm"))           # T2 -> T3
        self.assertEqual(d.min_source, "ui")
        self.assertEqual(self.d("delete_path", {"path": str(self.docs / "a.txt")}, c).kind, "deny")  # T3 -> T4
        self.assertEqual(self.d("system_stats", ctx=c).kind, "allow")                    # T0 -> T1 still fine

    def test_panic(self):
        self.pe.set_panic(True)
        self.assertEqual(self.d("system_stats").kind, "allow")
        self.assertEqual(self.d("set_volume", {"level": 5}).kind, "deny")
        self.pe.set_panic(False)
        self.assertEqual(self.d("set_volume", {"level": 5}).kind, "allow")

    def test_rate_limit(self):
        self.cfg.tool_rate = {"set_volume": 3}; self.pe.reload(self.cfg)
        spec = get_spec("set_volume")
        for _ in range(3):
            self.assertEqual(self.d("set_volume", {"level": 5}).kind, "allow"); self.pe.record_execution(spec)
        self.assertEqual(self.d("set_volume", {"level": 5}).kind, "deny")
        self.now[0] += 61
        self.assertEqual(self.d("set_volume", {"level": 5}).kind, "allow")

    def test_global_rate_limit(self):
        self.cfg.global_per_min = 2; self.pe.reload(self.cfg)
        for tool in ("system_stats", "get_time"):
            self.pe.record_execution(get_spec(tool))
        self.assertEqual(self.d("set_volume", {"level": 5}).kind, "deny")

    def test_failure_loop_detection(self):
        spec = get_spec("open_app"); args = {"name": "chrome"}
        for _ in range(3): self.pe.record_result(spec, args, False)
        self.assertEqual(self.d("open_app", args).kind, "deny")
        self.pe.record_result(spec, args, True)
        self.assertEqual(self.d("open_app", args).kind, "allow")

    def test_grants_only_for_t2_and_expire(self):
        args = {"path": str(self.docs / "n")}
        self.pe.grant("create_folder")
        self.assertEqual(self.d("create_folder", args).kind, "allow")
        self.now[0] += 31 * 60
        self.assertEqual(self.d("create_folder", args).kind, "confirm")
        self.pe.grant("delete_path")                                                      # grants never apply to T3
        self.assertEqual(self.d("delete_path", {"path": str(self.docs / "a.txt")}).kind, "confirm")
        c = TurnContext(); c.taint("x"); self.pe.grant("create_folder")
        self.assertNotEqual(self.d("create_folder", args, c).kind, "allow")               # nor in tainted turns

    def test_schedule_source_requires_ui(self):
        d = self.d("create_folder", {"path": str(self.docs / "n")}, TurnContext(source="schedule"))
        self.assertEqual(d.min_source, "ui")


class BrokerTests(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.docs = Path(self.t.name); self.bus = EventBus()
        self.pe = PolicyEngine(PolicyConfig(allowed_folders=[str(self.docs)]))
        self.br = ApprovalBroker(self.bus)

    def tearDown(self): self.t.cleanup()

    def mk(self, tool, args, ttl=5):
        spec = get_spec(tool); args = spec.schema.validate(args)
        return self.br.request("act1", tool, args, self.pe.decide(spec, args, TurnContext()), ttl)

    def test_approve_flow(self):
        ap = self.mk("delete_path", {"path": str(self.docs)})
        threading.Timer(0.1, lambda: self.br.resolve("act1", True, "ui")).start()
        self.assertEqual(self.br.wait(ap), "approved")
        self.assertEqual([e["type"] for e in self.bus.history()],
                         ["action.needs_approval", "action.approval_resolved"])

    def test_deny_and_expire_and_unknown(self):
        ap = self.mk("delete_path", {"path": str(self.docs)})
        self.br.resolve("act1", False, "ui"); self.assertEqual(self.br.wait(ap), "denied")
        ap = self.mk("delete_path", {"path": str(self.docs)}, ttl=0)
        self.assertEqual(self.br.wait(ap), "expired")
        with self.assertRaises(PolicyDenied): self.br.resolve("nope", True, "ui")
        with self.assertRaises(PolicyDenied): self.br.resolve("act1", True, "ui")   # already finished

    def test_voice_cannot_approve_t3(self):                 # a misheard "shut down" must not execute
        ap = self.mk("delete_path", {"path": str(self.docs)})
        with self.assertRaises(PolicyDenied): self.br.resolve("act1", True, "voice")
        self.assertIsNone(ap.outcome)
        self.br.resolve("act1", False, "voice")             # voice may always DENY
        self.assertEqual(ap.outcome, "denied")

    def test_cancel_all(self):
        ap = self.mk("delete_path", {"path": str(self.docs)})
        self.br.cancel_all(); self.assertEqual(self.br.wait(ap), "cancelled"); self.assertEqual(self.br.pending(), [])


if __name__ == "__main__":
    unittest.main()
