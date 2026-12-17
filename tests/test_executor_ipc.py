import os, sys, tempfile, time, unittest
import socket, threading
from multiprocessing.connection import Client, AuthenticationError
from pathlib import Path

from igris.executor import ExecutorClient, ExecutorCore, serve
from igris.adapters.fake import FakeAdapter
from igris.guards import GuardConfig


@unittest.skipIf(os.name == "nt", "AF_UNIX path used in this test; Windows uses AF_PIPE (see MANUAL_TESTS.md)")
class IPCTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); r = Path(self.tmp.name)
        self.docs = r / "docs"; self.docs.mkdir(); (self.docs / "f.txt").write_text("hello")
        self.other = r / "other"; self.other.mkdir(); (self.other / "g.txt").write_text("x")
        self.cfg = GuardConfig(allowed_folders=[str(self.docs)], apps={"chrome": "chrome.exe"})
        self.c = ExecutorClient("fake", self.cfg, r / "trash", log_file=r / "executor.log")
        self.c.start()

    def tearDown(self):
        self.c.stop(); self.tmp.cleanup()

    def test_roundtrip_in_separate_process(self):
        pong = self.c.ping()
        self.assertTrue(pong["ok"]); self.assertNotEqual(pong["pid"], os.getpid()); self.assertEqual(pong["adapter"], "fake")
        r = self.c.call("set_volume", {"level": 25}); self.assertEqual(r.status, "verified")
        r = self.c.call("read_file", {"path": str(self.docs / "f.txt")}); self.assertEqual(r.data["text"], "hello")

    def test_socket_dir_is_private(self):
        self.assertEqual(oct(os.stat(self.c._tmp).st_mode & 0o777), "0o700")

    @unittest.skipUnless(sys.platform.startswith("linux"), "uses /proc")
    def test_executor_environment_is_scrubbed(self):
        os.environ["MY_SECRET_TOKEN"] = "leak-me"; os.environ["GEMINI_API_KEY"] = "leak-me-too"
        try:
            c2 = ExecutorClient("fake", self.cfg, Path(self.tmp.name) / "t2"); c2.start()
            pid = c2.ping()["pid"]
            with open(f"/proc/{pid}/environ", "rb") as fh:
                env = fh.read().decode(errors="replace")
            c2.stop()
        finally:
            os.environ.pop("MY_SECRET_TOKEN"); os.environ.pop("GEMINI_API_KEY")
        self.assertNotIn("leak-me", env)

    def test_executor_enforces_guards_on_its_own(self):
        r = self.c.call("read_file", {"path": str(self.other / "g.txt")})
        self.assertFalse(r.ok); self.assertIn("Blocked", r.spoken)

    def test_reconfigure_applies(self):
        self.assertTrue(self.c.call("read_file", {"path": str(self.docs / "f.txt")}).ok)
        self.c.reconfigure(GuardConfig(allowed_folders=[str(self.other)]))
        self.assertFalse(self.c.call("read_file", {"path": str(self.docs / "f.txt")}).ok)
        self.assertTrue(self.c.call("read_file", {"path": str(self.other / "g.txt")}).ok)

    def test_restart_after_crash_before_send(self):
        self.c._proc.kill(); self.c._proc.wait()
        r = self.c.call("set_volume", {"level": 10})              # detects dead process, restarts, then sends
        self.assertEqual(r.status, "verified"); self.assertEqual(self.c.restarts, 1)

    def test_hung_call_times_out_and_recovers(self):
        os.environ["FAKE_ADAPTER_DELAY"] = "3"
        try:
            c2 = ExecutorClient("fake", self.cfg, Path(self.tmp.name) / "t3"); c2.start()
        finally:
            os.environ.pop("FAKE_ADAPTER_DELAY")
        try:
            t0 = time.time(); r = c2.call("set_volume", {"level": 10}, timeout=0.5)
            self.assertLess(time.time() - t0, 2.5)
            self.assertFalse(r.ok); self.assertIn("unknown", r.spoken)
        finally:
            c2.stop()

    def test_connection_lost_mid_call_is_not_retried(self):
        os.environ["FAKE_ADAPTER_DELAY"] = "2"
        try:
            c2 = ExecutorClient("fake", self.cfg, Path(self.tmp.name) / "t4"); c2.start()
        finally:
            os.environ.pop("FAKE_ADAPTER_DELAY")
        try:
            threading.Timer(0.5, lambda: c2._proc.kill()).start()
            r = c2.call("set_volume", {"level": 10}, timeout=10)
            self.assertFalse(r.ok); self.assertIn("unknown", r.spoken); self.assertEqual(c2.restarts, 0)
        finally:
            c2.stop()

    def test_inproc_mode_matches(self):
        c3 = ExecutorClient("fake", self.cfg, Path(self.tmp.name) / "t5", inproc=True)
        self.assertEqual(c3.call("set_volume", {"level": 5}).status, "verified"); c3.stop()


@unittest.skipIf(os.name == "nt", "AF_UNIX in this test")
class HandshakeTests(unittest.TestCase):
    """serve() runs in a thread here so we can attack its accept loop directly."""

    def test_rogue_and_wrong_key_connections_never_block_the_real_client(self):
        with tempfile.TemporaryDirectory() as t:
            addr, key = os.path.join(t, "s.sock"), os.urandom(32)
            core = ExecutorCore(FakeAdapter(), GuardConfig(), Path(t) / "trash")
            srv = threading.Thread(target=serve, args=(addr, "AF_UNIX", key, core, None, 0.5), daemon=True)
            srv.start()
            for _ in range(50):
                if os.path.exists(addr): break
                time.sleep(0.05)
            rogue = socket.socket(socket.AF_UNIX); rogue.connect(addr)              # connects, never answers
            try:
                with self.assertRaises(AuthenticationError):
                    Client(addr, "AF_UNIX", authkey=b"not-the-key")                   # wrong key
                t0 = time.time()
                conn = Client(addr, "AF_UNIX", authkey=key)                           # real client still gets in
                self.assertLess(time.time() - t0, 3)
                conn.send_bytes(b'{"op":"ping"}')
                self.assertIn(b'"ok": true', conn.recv_bytes())
                conn.send_bytes(b'{"op":"shutdown"}'); conn.recv_bytes(); conn.close()
                srv.join(3); self.assertFalse(srv.is_alive())
            finally:
                rogue.close()


@unittest.skipUnless(os.name == "nt", "named pipes (AF_PIPE) exist only on Windows; verified by CI on windows-latest")
class WindowsPipeTests(unittest.TestCase):
    """UNVERIFIED in the author's environment (no Windows machine): these mirror the AF_UNIX tests for AF_PIPE."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); r = Path(self.tmp.name)
        self.docs = r / "docs"; self.docs.mkdir(); (self.docs / "f.txt").write_text("hello")
        self.cfg = GuardConfig(allowed_folders=[str(self.docs)])

    def tearDown(self): self.tmp.cleanup()

    def _within(self, fn, timeout, what):
        """multiprocessing's pipe client can block forever inside the handshake. Fail the test instead."""
        box = {}

        def run():
            try:
                box["v"] = fn()
            except Exception as e:
                box["e"] = e

        t = threading.Thread(target=run, daemon=True)
        t.start(); t.join(timeout)
        if t.is_alive():
            raise TimeoutError(what)
        if "e" in box:
            raise box["e"]
        return box.get("v")

    def test_roundtrip_restart_and_scrubbed_start(self):
        c = ExecutorClient("fake", self.cfg, Path(self.tmp.name) / "trash"); c.start()
        try:
            self.assertTrue(c.ping()["ok"]); self.assertEqual(c.call("set_volume", {"level": 25}).status, "verified")
            self.assertEqual(c.call("read_file", {"path": str(self.docs / "f.txt")}).data["text"], "hello")
            c._proc.kill(); c._proc.wait()
            self.assertEqual(c.call("set_volume", {"level": 10}).status, "verified"); self.assertEqual(c.restarts, 1)
        finally: c.stop()

    def test_wrong_key_and_idle_connection_do_not_block_the_real_client(self):
        addr, key = r"\\.\pipe\igris-test-" + os.urandom(6).hex(), os.urandom(32)
        core = ExecutorCore(FakeAdapter(), GuardConfig(), Path(self.tmp.name) / "t2")
        srv = threading.Thread(target=serve, args=(addr, "AF_PIPE", key, core, None, 0.5), daemon=True); srv.start()
        time.sleep(0.5)
        idle = self._within(lambda: open(addr, "r+b", buffering=0), 5, "idle pipe connect blocked")
        try:
            with self.assertRaises(AuthenticationError):
                self._within(lambda: Client(addr, "AF_PIPE", authkey=b"not-the-key"), 5, "wrong-key client blocked")
            conn = self._within(lambda: Client(addr, "AF_PIPE", authkey=key), 5, "real pipe client blocked")
            conn.send_bytes(b'{"op":"ping"}'); self.assertIn(b'"ok": true', conn.recv_bytes())
            conn.send_bytes(b'{"op":"shutdown"}'); conn.recv_bytes(); conn.close()
        finally:
            try:
                idle.close()
            except Exception:
                pass
            srv.join(3)
        self.assertFalse(srv.is_alive())


if __name__ == "__main__":
    unittest.main()
