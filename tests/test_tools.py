import json, os, sys, tempfile, unittest
from pathlib import Path

from igris.adapters.fake import FakeAdapter
from igris.adapters.dev import DevAdapter
from igris.executor import ExecutorCore
from igris.guards import GuardConfig


class Clock:
    def __init__(self): self.t = 0.0
    def __call__(self): return self.t
    def sleep(self, s): self.t += s


class Base(unittest.TestCase):
    input_injection = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); r = Path(self.tmp.name)
        self.docs, self.out, self.scripts, self.trash = r / "Documents", r / "outside", r / "scripts", r / "trash"
        for d in (self.docs, self.out, self.scripts): d.mkdir()
        self.fa = FakeAdapter(); self.clock = Clock()
        self.cfg = GuardConfig(allowed_folders=[str(self.docs)], script_dirs=[str(self.scripts)],
                               apps={"chrome": "chrome.exe", "notepad": "notepad.exe"},
                               sites={"youtube": "https://www.youtube.com"},
                               input_injection=self.input_injection)
        self.ex = ExecutorCore(self.fa, self.cfg, self.trash, clock=self.clock, sleep=self.clock.sleep)

    def tearDown(self): self.tmp.cleanup()

    def call(self, tool, **args): return self.ex.call(tool, args)


class VolumeAndDisplay(Base):
    def test_volume_verified_and_undo(self):
        r = self.call("set_volume", level=30)
        self.assertEqual((r["ok"], r["status"]), (True, "verified")); self.assertEqual(self.fa.volume, 30)
        u = self.ex.undo(r["undo"]); self.assertTrue(u["ok"]); self.assertEqual(self.fa.volume, 40)

    def test_lying_driver_is_reported_as_failure(self):          # v1: said done, nothing happened
        self.fa.lie_volume = True
        r = self.call("set_volume", level=10)
        self.assertEqual((r["ok"], r["status"]), (False, "failed")); self.assertIn("reports", r["spoken"])

    def test_adjust_clamps(self):
        self.fa.volume = 95; self.assertEqual(self.call("adjust_volume", delta=50)["data"]["volume"], 100)
        self.fa.volume = 5; self.assertEqual(self.call("adjust_volume", delta=-50)["data"]["volume"], 0)

    def test_mute_is_absolute_not_a_toggle(self):                # v1: unmute pressed the toggle key
        self.call("set_mute", muted=True); self.call("set_mute", muted=True); self.assertTrue(self.fa.muted)
        r = self.call("set_mute", muted=False); self.assertFalse(self.fa.muted)
        self.ex.undo(r["undo"]); self.assertTrue(self.fa.muted)

    def test_brightness(self):
        r = self.call("set_brightness", level=20); self.assertEqual(r["status"], "verified")
        self.fa.get_brightness = lambda: None
        self.assertEqual(self.call("set_brightness", level=50)["status"], "unverified")

    def test_unsupported_is_honest(self):
        ex = ExecutorCore(DevAdapter(), self.cfg, self.trash)
        r = ex.call("set_volume", {"level": 10}); self.assertFalse(r["ok"]); self.assertIn("not supported", r["spoken"])


class Launching(Base):
    def test_open_app_verified_vs_unverified(self):
        r = self.call("open_app", name="Chrome"); self.assertEqual(r["status"], "verified")
        self.assertIn(("launch", "chrome.exe"), self.fa.calls)
        self.fa.launch_starts_process = False
        r = self.call("open_app", name="notepad"); self.assertEqual(r["status"], "unverified")
        self.assertIn("could not confirm", r["spoken"])

    def test_unknown_app_blocked_in_executor(self):
        for n in ("cmd", "C:\\Windows\\System32\\cmd.exe", "powershell"):
            r = self.call("open_app", name=n); self.assertFalse(r["ok"], n); self.assertIn("allowlist", r["spoken"])
        self.assertEqual([c for c in self.fa.calls if c[0] == "launch"], [])

    def test_urls_are_never_claimed_verified(self):              # v1: "YouTube opened" with nothing opened
        r = self.call("open_site", name="youtube"); self.assertEqual(r["status"], "unverified")
        self.assertIn("cannot confirm", r["spoken"])
        r = self.call("open_url", url="https://example.com/x"); self.assertEqual(r["status"], "unverified")
        for bad in ("http://example.com", "https://127.0.0.1", "file:///etc/passwd", "javascript:alert(1)"):
            self.assertFalse(self.call("open_url", url=bad)["ok"], bad)

    def test_close_app(self):
        self.call("open_app", name="chrome")
        r = self.call("polite_close_app", name="chrome"); self.assertEqual(r["status"], "verified")
        self.assertEqual(self.call("polite_close_app", name="chrome")["ok"], False)     # not running

    def test_kill_process_protected_and_normal(self):
        self.fa.running.add("foo.exe")
        for n in ("explorer.exe", "python", "lsass"):
            self.assertFalse(self.call("kill_process", name=n)["ok"], n)
        r = self.call("kill_process", name="foo"); self.assertEqual(r["status"], "verified")
        self.assertFalse(self.call("kill_process", name="foo")["ok"])


class Files(Base):
    def test_create_folder_and_file_no_overwrite(self):
        d = self.docs / "new"; f = d / "a.txt"
        self.assertEqual(self.call("create_folder", path=str(d))["status"], "verified")
        self.assertEqual(self.call("create_file", path=str(f), content="hello")["status"], "verified")
        self.assertEqual(f.read_text(), "hello")
        r = self.call("create_file", path=str(f), content="X"); self.assertFalse(r["ok"]); self.assertEqual(f.read_text(), "hello")
        self.assertFalse(self.call("create_folder", path=str(d))["ok"])

    def test_undo_create_file_goes_to_trash(self):
        f = self.docs / "a.txt"; r = self.call("create_file", path=str(f), content="1")
        self.assertTrue(self.ex.undo(r["undo"])["ok"]); self.assertFalse(f.exists())

    def test_delete_goes_to_trash_and_restores(self):
        f = self.docs / "keep.txt"; f.write_text("precious")
        r = self.call("delete_path", path=str(f)); self.assertEqual(r["status"], "verified")
        self.assertFalse(f.exists()); self.assertEqual(len(list(self.trash.iterdir())), 1)
        self.assertTrue(self.ex.undo(r["undo"])["ok"]); self.assertEqual(f.read_text(), "precious")
        self.assertEqual(list(self.trash.iterdir()), [])

    def test_restore_refuses_to_overwrite(self):
        f = self.docs / "k.txt"; f.write_text("old"); r = self.call("delete_path", path=str(f))
        f.write_text("new")
        self.assertFalse(self.ex.undo(r["undo"])["ok"]); self.assertEqual(f.read_text(), "new")

    def test_delete_directory_and_root_protection(self):
        d = self.docs / "dir"; d.mkdir(); (d / "x").write_text("1")
        self.assertEqual(self.call("delete_path", path=str(d))["status"], "verified")
        r = self.call("delete_path", path=str(self.docs)); self.assertFalse(r["ok"])
        self.assertTrue(self.docs.exists())

    def test_executor_guard_holds_even_if_core_is_bypassed(self):   # defence in depth
        victim = self.out / "secret.txt"; victim.write_text("s")
        for tool, args in (("delete_path", {"path": str(victim)}), ("read_file", {"path": str(victim)}),
                           ("move_path", {"source": str(victim), "dest": str(self.docs / "s.txt")}),
                           ("create_file", {"path": str(self.out / "n.txt"), "content": "x"}),
                           ("list_folder", {"path": str(self.out)}), ("read_file", {"path": "../../etc/passwd"})):
            r = self.ex.call(tool, args); self.assertFalse(r["ok"], tool); self.assertIn("Blocked", r["spoken"])
        self.assertTrue(victim.exists()); self.assertFalse((self.out / "n.txt").exists())

    def test_symlink_escape_blocked(self):
        try: os.symlink(self.out, self.docs / "link")
        except (OSError, NotImplementedError): self.skipTest("symlinks not permitted on this system")
        (self.out / "s.txt").write_text("s")
        self.assertFalse(self.call("read_file", path=str(self.docs / "link" / "s.txt"))["ok"])
        self.assertFalse(self.call("delete_path", path=str(self.docs / "link" / "s.txt"))["ok"])

    def test_move_and_rename_with_undo(self):
        a = self.docs / "a.txt"; a.write_text("a")
        r = self.call("move_path", source=str(a), dest=str(self.docs / "b.txt")); self.assertEqual(r["status"], "verified")
        self.assertTrue((self.docs / "b.txt").exists()); self.ex.undo(r["undo"]); self.assertTrue(a.exists())
        r = self.call("rename_path", path=str(a), new_name="c.txt"); self.assertEqual(r["status"], "verified")
        self.assertTrue((self.docs / "c.txt").exists())
        for bad in ("../x.txt", "sub/x.txt", "..", "a\\b.txt", "CON"):
            self.assertFalse(self.call("rename_path", path=str(self.docs / "c.txt"), new_name=bad)["ok"], bad)
        (self.docs / "d.txt").write_text("d")
        self.assertFalse(self.call("move_path", source=str(self.docs / "d.txt"), dest=str(self.docs / "c.txt"))["ok"])

    def test_read_file_rules(self):
        t = self.docs / "t.txt"; t.write_text("x" * 5000)
        r = self.call("read_file", path=str(t), max_chars=200)
        self.assertEqual(len(r["data"]["text"]), 200); self.assertTrue(r["untrusted"])
        b = self.docs / "b.bin"; b.write_bytes(b"\x00\x01\x02" * 50)
        self.assertFalse(self.call("read_file", path=str(b))["ok"])

    def test_list_and_search(self):
        for i in range(30): (self.docs / f"report_{i}.txt").write_text("x")
        (self.docs / "sub").mkdir(); (self.docs / "sub" / "my_report.md").write_text("y")
        r = self.call("search_files", query="REPORT"); self.assertLessEqual(len(r["data"]["files"]), 20)
        self.assertTrue(r["untrusted"]); self.assertGreaterEqual(len(r["data"]["files"]), 20)
        r = self.call("search_files", query="my_report"); self.assertEqual(len(r["data"]["files"]), 1)
        self.assertFalse(self.call("search_files", query="x", folder=str(self.out))["ok"])
        self.assertTrue(self.call("list_folder", path=str(self.docs))["ok"])

    def test_search_does_not_follow_links_out(self):
        (self.out / "leak_report.txt").write_text("x")
        try: os.symlink(self.out, self.docs / "l")
        except (OSError, NotImplementedError): self.skipTest("symlinks not permitted on this system")
        self.assertEqual(self.call("search_files", query="leak")["data"]["files"], [])

    def test_empty_trash(self):
        f = self.docs / "z.txt"; f.write_text("z"); self.call("delete_path", path=str(f))
        self.assertEqual(self.call("empty_trash")["data"]["items"], 1); self.assertEqual(list(self.trash.iterdir()), [])

    def test_screenshot_saved_in_pictures(self):
        pics = self.docs.parent / "Pictures"; pics.mkdir()
        self.cfg.allowed_folders = [str(pics)]; self.ex.reconfigure(self.cfg)
        r = self.call("take_screenshot"); self.assertEqual(r["status"], "verified")
        self.assertTrue(r["data"]["path"].startswith(str(pics)))


class SystemTools(Base):
    def test_stats_are_real(self):
        r = self.call("system_stats"); self.assertTrue(r["ok"]); self.assertIn("CPU", r["spoken"])
        self.assertIn("mem_percent", r["data"])

    def test_network_speed_math(self):
        r = self.call("network_speed", seconds=1)          # fake adapter: +1.25 MB received, +125 KB sent per sample
        self.assertAlmostEqual(r["data"]["down_mbps"], 10.0, places=1); self.assertAlmostEqual(r["data"]["up_mbps"], 1.0, places=1)
        r = self.call("network_speed", seconds=2)          # same bytes over twice the time = half the rate
        self.assertAlmostEqual(r["data"]["down_mbps"], 5.0, places=1)
        self.assertIn("not the maximum", r["spoken"])

    def test_processes_untrusted(self):
        r = self.call("list_processes", limit=3); self.assertTrue(r["ok"]); self.assertTrue(r["untrusted"])
        self.assertLessEqual(len(r["data"]["processes"]), 3)

    def test_clipboard_roundtrip_and_undo(self):
        self.fa.clip = "before"
        r = self.call("set_clipboard", text="after"); self.assertEqual(r["status"], "verified")
        self.ex.undo(r["undo"]); self.assertEqual(self.fa.clip, "before")
        self.assertTrue(self.call("clipboard_get")["untrusted"])

    def test_shutdown_unverified_and_cancel(self):
        r = self.call("shutdown", delay_seconds=30); self.assertEqual(r["status"], "unverified")
        self.assertEqual(self.fa.pending_shutdown, (30, False))
        self.assertTrue(self.call("cancel_shutdown")["ok"]); self.assertFalse(self.call("cancel_shutdown")["ok"])
        self.assertFalse(self.call("shutdown", delay_seconds=1)["ok"])           # below the 15 s minimum

    def test_script_runs_with_scrubbed_env(self):
        s = self.scripts / "ok.py"
        s.write_text("import os\nprint('SECRET' , os.environ.get('MY_API_KEY'), os.environ.get('IGRIS_X'))\n")
        os.environ["MY_API_KEY"] = "topsecret"; os.environ["IGRIS_X"] = "internal"
        try:
            r = self.call("run_script", path=str(s))
        finally:
            os.environ.pop("MY_API_KEY"); os.environ.pop("IGRIS_X")
        self.assertEqual(r["status"], "verified"); self.assertIn("None None", r["data"]["output"]); self.assertTrue(r["untrusted"])
        bad = self.scripts / "bad.py"; bad.write_text("raise SystemExit(3)")
        self.assertEqual(self.call("run_script", path=str(bad))["data"]["exit_code"], 3)
        self.assertFalse(self.call("run_script", path=str(self.docs / "x.py"))["ok"])

    def test_unknown_internal_and_bad_args(self):
        self.assertFalse(self.call("nope")["ok"])
        self.assertFalse(self.call("get_time")["ok"])                            # internal tools never run here
        for args in ({"level": "30"}, {"level": 30, "x": 1}, {}, {"level": True}):
            self.assertFalse(self.ex.call("set_volume", args)["ok"], args)


class InputTools(Base):
    def test_off_by_default(self):
        for tool, args in (("type_text", {"text": "hi"}), ("press_keys", {"keys": ["ctrl", "c"]}), ("click", {"x": 1, "y": 2})):
            r = self.ex.call(tool, args); self.assertFalse(r["ok"], tool); self.assertEqual(self.fa.typed, [])

class InputToolsEnabled(Base):
    input_injection = True
    def test_enabled_but_dangerous_combos_blocked(self):
        self.assertEqual(self.call("press_keys", keys=["ctrl", "c"])["status"], "unverified")
        for combo in (["win", "r"], ["Alt", "F4"], ["ctrl", "alt", "delete"], ["WIN", "R"]):
            self.assertFalse(self.call("press_keys", keys=combo)["ok"], combo)
        self.assertEqual(self.call("type_text", text="hello")["status"], "unverified"); self.assertEqual(self.fa.typed, ["hello"])


if __name__ == "__main__":
    unittest.main()


class WorkerThread(Base):
    def test_all_tools_run_on_one_long_lived_thread(self):         # Windows COM objects must stay on their own thread
        for lvl in (10, 20, 30): self.call("set_volume", level=lvl)
        self.call("set_mute", muted=True); self.call("set_brightness", level=30)
        self.assertEqual(len(set(self.fa.threads)), 1); self.assertEqual(self.fa.thread_inits, 1)
        import threading; self.assertNotIn(threading.get_ident(), self.fa.threads)

    def test_hung_tool_gets_a_fresh_worker_and_later_calls_still_work(self):
        fa = FakeAdapter(); ex = ExecutorCore(fa, self.cfg, self.trash, timeout_override=0.3)       # own adapter: exact counts
        fa.delay = 1.0
        r = ex.call("set_volume", {"level": 11}); self.assertFalse(r["ok"]); self.assertTrue(r["data"]["timeout"]); self.assertIn("unknown", r["spoken"])
        fa.delay = 0.0
        r = ex.call("set_volume", {"level": 22}); self.assertEqual(r["status"], "verified")
        self.assertEqual(fa.thread_inits, 2); self.assertEqual(len(set(fa.threads)), 2)               # new thread, re-initialised

    def test_clipboard_requires_approval_tier(self):
        from igris.tools.specs import get_spec
        self.assertEqual(get_spec("clipboard_get").tier, 2)
