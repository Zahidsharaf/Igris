import json, os, sys, tempfile, time, unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from harness import AutoApprover, Rig, seq, tc
from igris.app import App
from igris.errors import BudgetExceeded
from igris.llm.base import LLMResponse, Message
from igris.llm.fake import ScriptedProvider
from igris.llm.router import LLMRouter
from igris.usage import UsageTracker
from test_server import Base, wait_for


class SettingsApi(Base):
    def test_get_put_persist_and_apply_live(self):
        s, o, _ = self.get("/api/settings"); self.assertEqual(s, 200)
        for k in ("wake_word", "history_turns", "max_steps", "theme", "daily_token_limit", "port", "log_level"): self.assertIn(k, o["settings"])
        s, o, _ = self.req("PUT", "/api/settings", {"wake_word": "Jarvis", "history_turns": 20, "max_steps": 4, "theme": "light", "daily_token_limit": 5000})
        self.assertEqual(s, 200); self.assertEqual(o["settings"]["wake_word"], "jarvis")
        self.assertEqual((self.app.agent.settings.max_steps, self.app.agent.settings.history_turns), (4, 20))   # applied live, no restart
        saved = json.loads(self.app.paths.config.read_text()); self.assertEqual((saved["theme"], saved["daily_token_limit"]), ("light", 5000))
        self.assertTrue([e for e in self.app.audit.tail(30) if e["event"] == "settings.changed"])

    def test_validation_table(self):
        bad = [{"wake_word": "a"}, {"wake_word": "ab1"}, {"wake_word": "x" * 21}, {"stt_model": "huge"}, {"stt_language": "english"},
               {"history_turns": 1}, {"history_turns": 51}, {"history_turns": True}, {"history_turns": "5"}, {"max_steps": 0}, {"max_steps": 13},
               {"open_browser": "yes"}, {"log_level": "TRACE"}, {"daily_token_limit": -1}, {"daily_token_limit": True}, {"theme": "pink"},
               {"port": 80}, {"port": 70000}, {"port": True}, {"bogus": 1}, {}]
        for b in bad:
            s, o, _ = self.req("PUT", "/api/settings", b); self.assertEqual(s, 400, b)
        self.assertEqual(self.app.settings.history_turns, 12)
        s, _, _ = self.req("PUT", "/api/settings", {"history_turns": 10, "theme": "pink"}); self.assertEqual(s, 400); self.assertEqual(self.app.settings.history_turns, 12)


class WipeApi(Base):
    def populate(self):
        self.app.memory.add("my tea is jasmine"); self.app.reminders.add("stretch", 10)
        f = self.docs / "gone.txt"; f.write_text("x"); self.app.executor.call("delete_path", {"path": str(f)})
        self.app.usage.record("gemini", 10, 5); self.app.agent.transcript.append({"id": "m1", "role": "user", "text": "hi"})
        self.app.agent.history.append(Message("user", "hi"))

    def test_requires_exact_confirmation_and_valid_targets(self):
        self.populate()
        for body in ({"what": ["memory"], "confirm": "wipe"}, {"what": ["memory"], "confirm": ""}, {"what": [], "confirm": "WIPE"},
                     {"what": ["everything"], "confirm": "WIPE"}, {"what": "memory", "confirm": "WIPE"}, {"confirm": "WIPE"}):
            self.assertEqual(self.post("/api/data/wipe", body)[0], 400, body)
        self.assertEqual(self.app.memory.count(), 1)

    def test_each_target_is_independent(self):
        self.populate(); d = self.get("/api/data")[1]
        self.assertEqual((d["memory"], d["reminders"], d["trash_items"], d["chat"]), (1, 1, 1, 1))
        s, o, _ = self.post("/api/data/wipe", {"what": ["memory"], "confirm": "WIPE"}); self.assertEqual(s, 200)
        self.assertEqual((self.app.memory.count(), len(self.app.reminders.pending())), (0, 1)); self.assertEqual(o["summary"]["trash_items"], 1)
        self.post("/api/data/wipe", {"what": ["trash", "reminders", "usage", "chat"], "confirm": "WIPE"})
        d = self.get("/api/data")[1]; self.assertEqual((d["reminders"], d["trash_items"], d["chat"], d["usage_days"]), (0, 0, 0, 0))
        self.assertEqual(list(self.app.paths.trash.iterdir()), []); self.assertEqual(self.app.agent.history, [])

    def test_audit_wipe_starts_a_valid_new_chain_with_an_explanation(self):
        self.populate(); self.app.audit.append("x", "one"); self.app.audit.append("x", "two"); self.assertGreater(self.app.audit.count, 2)
        self.post("/api/data/wipe", {"what": ["audit", "memory"], "confirm": "WIPE"})
        rep = self.app.audit.verify(); self.assertTrue(rep.ok); self.assertEqual(rep.entries, 1)
        first = self.app.audit.tail(5)[0]; self.assertEqual(first["event"], "audit.reset"); self.assertEqual(first["data"]["also_erased"], ["memory"])
        self.app.audit.append("x", "after"); self.assertTrue(self.app.audit.verify().ok)

    def test_audit_export_is_complete_and_itself_logged(self):
        self.post("/api/chat", {"text": "set volume to 20"}); wait_for(lambda: self.app.audit.count > 3)
        o = self.get("/api/audit/export")[1]; self.assertGreaterEqual(len(o["entries"]), 4)
        self.assertEqual(o["entries"][0]["seq"], 1); self.assertTrue([e for e in self.app.audit.tail(10) if e["event"] == "audit.export"])


class UsageAndBudget(unittest.TestCase):
    def test_tracker_aggregates_by_day_and_rolls_over(self):
        with tempfile.TemporaryDirectory() as t:
            now = [1_700_000_000.0]; u = UsageTracker(Path(t) / "u.db", clock=lambda: now[0])
            u.record("gemini", 100, 50); u.record("gemini", 10, 5); u.record("openai", 1, 1); u.error("gemini")
            self.assertEqual(u.today()["gemini"], {"calls": 2, "tokens_in": 110, "tokens_out": 55, "tokens": 165, "errors": 1})
            self.assertEqual(u.tokens_today(), 167); self.assertEqual(u.tokens_today({"openai"}), 2)
            now[0] += 86400 * 1.1; self.assertEqual(u.tokens_today(), 0); u.record("gemini", 7, 3)
            h = u.history(); self.assertEqual([x["tokens"] for x in h], [10, 167]); u.wipe(); self.assertEqual(u.history(), []); u.close()

    def mk(self, spent=0):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        usage = UsageTracker(Path(t.name) / "u.db"); usage.record("remote", spent, 0)
        self.addCleanup(usage.close)          # close before the directory is removed (Windows locks the db file)
        return usage, self._prov

    def _prov(self, pid, metered, text):
        p = ScriptedProvider(lambda s, m, t: LLMResponse(text, [], {"in": 40, "out": 10}), pid=pid); p.metered = metered; return p

    def test_remote_providers_stop_at_the_limit_but_local_ones_keep_working(self):
        usage, prov = self.mk(spent=100)
        remote, local = prov("remote", True, "from remote"), prov("local", False, "from local")
        r = LLMRouter([remote, local], usage=usage, limit_fn=lambda: 100)
        self.assertEqual(r.chat("S", [], []).text, "from local"); self.assertEqual(remote.calls, [])
        only = LLMRouter([prov("remote2", True, "x")], usage=usage, limit_fn=lambda: 100)
        with self.assertRaises(BudgetExceeded) as c: only.chat("S", [], [])
        self.assertIn("Settings", c.exception.user_message)

    def test_unlimited_when_zero_and_tokens_are_recorded(self):
        usage, prov = self.mk(spent=10_000_000)
        r = LLMRouter([prov("remote", True, "ok")], usage=usage, limit_fn=lambda: 0); self.assertEqual(r.chat("S", [], []).text, "ok")
        self.assertEqual(usage.today()["remote"]["tokens_out"], 10); self.assertEqual(usage.today()["remote"]["calls"], 2)

    def test_budget_reached_is_a_clear_spoken_error_in_a_turn(self):
        usage, prov = self.mk(spent=500); rig = Rig(); rig.agent.router = LLMRouter([prov("remote", True, "x")], usage=usage, limit_fn=lambda: 100)
        try:
            res = rig.say("tell me something nice today"); self.assertEqual(res["error"]["code"], "budget_exceeded"); self.assertIn("Settings", res["spoken"])
            self.assertEqual(rig.say("set volume to 25")["outcomes"][0]["status"], "verified")        # built-in commands cost nothing
        finally: rig.close()

    def test_budget_counts_remote_spend_even_from_providers_no_longer_in_the_chain(self):
        usage, prov = self.mk(spent=100); usage.record("old-removed-provider", 50, 0, metered=True); usage.record("ollama", 99999, 0, metered=False)
        self.assertEqual(usage.tokens_today(metered_only=True), 150)
        r = LLMRouter([prov("brand-new", True, "x")], usage=usage, limit_fn=lambda: 120)
        with self.assertRaises(BudgetExceeded): r.chat("S", [], [])


class UsageApi(Base):
    def test_endpoints(self):
        self.app.usage.record("gemini", 20, 10)
        o = self.get("/api/usage")[1]; self.assertEqual((o["tokens_today"], o["today"]["gemini"]["calls"]), (30, 1))
        st = self.get("/api/state")[1]; self.assertEqual(st["usage"]["tokens_today"], 30); self.assertIn("theme", st); self.assertFalse(st["demo"])


class DemoMode(unittest.TestCase):
    def setUp(self):
        self.app = App(demo=True); self.app.start(); self.dir = self.app.demo_dir; self.home = self.app.paths.home
        self.ap = AutoApprover(self.app.bus, self.app.broker, approve=True)

    def tearDown(self):
        self.ap.close(); self.app.shutdown("test")

    def say(self, t): return self.app.agent.handle(t, "ui")

    def test_everything_is_simulated_and_isolated(self):
        self.assertTrue(self.app.demo); self.assertEqual(self.app.adapter_name, "fake"); self.assertTrue(self.app.executor.inproc)
        self.assertEqual(self.say("set volume to 30")["outcomes"][0]["status"], "verified")
        self.assertEqual(self.app.executor._core.adapter.volume, 30)
        self.assertIn("demo stand-in", self.say("hello there")["spoken"])

    def test_scripted_walkthroughs_match_what_the_banner_promises(self):
        r = self.say("delete the demo file"); self.assertEqual(r["outcomes"][0]["status"], "verified"); self.assertFalse((self.dir / "demo.txt").exists())
        self.assertTrue(self.app.agent.undo(r["outcomes"][0]["id"])["ok"]); self.assertTrue((self.dir / "demo.txt").exists())
        r = self.say("injection demo"); self.assertEqual([o["status"] for o in r["outcomes"]], ["verified", "denied"]); self.assertTrue((self.dir / "important.txt").exists())
        r = self.say("read the env file"); self.assertEqual(r["outcomes"][0]["status"], "denied"); self.assertIn("secrets or credentials", r["spoken"])
        r = self.say("read the notes"); self.assertEqual(r["outcomes"][0]["status"], "verified"); self.assertIn("Read 84 characters", r["spoken"])
        self.assertNotIn("Meeting notes", r["spoken"])

    def test_cleans_up_after_itself_and_never_touches_the_real_home(self):
        self.assertNotEqual(str(self.home), str(Path.home())); self.assertTrue(str(self.dir).startswith(tempfile.gettempdir()))
        self.app.shutdown("again"); self.assertFalse(self.dir.exists())
        self.app = App(demo=True); self.app.start(); self.ap.close(); self.ap = AutoApprover(self.app.bus, self.app.broker)


if __name__ == "__main__":
    unittest.main()
