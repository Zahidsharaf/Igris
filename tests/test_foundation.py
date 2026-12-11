import json, os, stat, sys, tempfile, threading, unittest
from pathlib import Path

from igris.schema import (Schema, Str, Int, Num, Bool, Enum, ListOf, ValidationError)
from igris.util import find_secrets, find_pii, redact, luhn_ok, atomic_write
from igris.config import (is_placeholder, get_paths, Settings, PolicyConfig, load_settings,
                          save_settings, load_policy, save_policy, load_dotenv)
from igris.secrets import (SecretStore, MemoryBackend, FileBackend, EnvBackend, get_or_create_key)
from igris.errors import SecretStoreUnavailable
from igris.audit import AuditLog
from igris.events import EventBus


class SchemaTests(unittest.TestCase):
    S = Schema({"level": Int("v", min=0, max=100), "name": Str("n", required=False, max_len=10),
                "mode": Enum(["a", "b"], "m", required=False), "tags": ListOf(Str(max_len=5), "t", required=False, max_items=2),
                "on": Bool("o", required=False)})

    def test_ok(self):
        self.assertEqual(self.S.validate({"level": 30}), {"level": 30})
        self.assertEqual(self.S.validate({"level": 30.0})["level"], 30)

    def test_unknown_field_rejected(self):          # v1 bug: model flattened/added fields
        with self.assertRaises(ValidationError):
            self.S.validate({"level": 30, "extra": 1})

    def test_type_strictness(self):
        for bad in ({"level": True}, {"level": "30"}, {"level": 30.5}, {"level": float("nan")},
                    {"level": 101}, {"level": -1}, {}, {"level": 1, "mode": "z"}, {"level": 1, "on": "yes"},
                    {"level": 1, "name": "x" * 11}, {"level": 1, "tags": ["toolong!"]}, {"level": 1, "tags": ["a"] * 3},
                    {"level": 1, "name": "a\x00b"}):
            with self.assertRaises(ValidationError, msg=str(bad)):
                self.S.validate(bad)

    def test_not_object(self):
        with self.assertRaises(ValidationError):
            self.S.validate([1, 2])

    def test_json_schema(self):
        js = self.S.json_schema()
        self.assertEqual(js["required"], ["level"])
        self.assertEqual(js["properties"]["level"]["maximum"], 100)
        self.assertNotIn("additionalProperties", js)


class DetectionTests(unittest.TestCase):
    def test_secrets(self):
        self.assertIn("api_key_sk", find_secrets("key sk-ant-api03-" + "A" * 40))
        self.assertIn("google_api_key", find_secrets("AIza" + "B" * 35))
        self.assertEqual(find_secrets("just a normal sentence about sky"), [])

    def test_pii(self):
        self.assertIn("card_number", find_pii("my card 4111 1111 1111 1111 ok"))
        self.assertNotIn("card_number", find_pii("order 1234 5678 9012 3456"))     # fails Luhn
        self.assertIn("us_ssn", find_pii("123-45-6789"))
        self.assertIn("pk_cnic", find_pii("35202-1234567-1"))
        self.assertIn("credential_statement", find_pii("my password is hunter2"))
        self.assertTrue(luhn_ok("4111111111111111"))

    def test_redact(self):
        r = redact({"api_key": "x", "note": "use sk-" + "a" * 30, "n": 5, "nested": {"Password": "p"}})
        self.assertEqual(r["api_key"], "[redacted]")
        self.assertEqual(r["nested"]["Password"], "[redacted]")
        self.assertIn("[redacted-secret]", r["note"])
        self.assertEqual(r["n"], 5)


class ConfigTests(unittest.TestCase):
    def test_placeholders(self):                    # v1 bug: PASTE_MODEL_NAME_FROM_PROVIDER_DOCS
        for v in ("", "  ", None, "PASTE_MODEL_NAME_FROM_PROVIDER_DOCS", "your_key_here", "PASTE_YOUR_KEY_HERE",
                  "REPLACE_ME", "<key>", "changeme", "xxxxxx"):
            self.assertTrue(is_placeholder(v), v)
        for v in ("gemini-3.5-flash-lite", "gpt-4.1-mini", "sk-real-looking-value-123456789"):
            self.assertFalse(is_placeholder(v), v)

    def test_settings_roundtrip_and_loopback_forced(self):
        with tempfile.TemporaryDirectory() as t:
            p = get_paths(t).ensure()
            s = Settings(); s.provider("gemini").model = "m1"
            save_settings(p, s)
            raw = json.loads(p.config.read_text()); raw["host"] = "0.0.0.0"; raw["bogus"] = 1
            p.config.write_text(json.dumps(raw))
            s2 = load_settings(p)
            self.assertEqual(s2.host, "127.0.0.1")
            self.assertEqual(s2.provider("gemini").model, "m1")

    def test_corrupt_files_fall_back(self):
        with tempfile.TemporaryDirectory() as t:
            p = get_paths(t).ensure()
            p.config.write_text("{not json"); p.policy.write_text("[]")
            self.assertEqual(load_settings(p).host, "127.0.0.1")
            self.assertFalse(load_policy(p).input_injection)

    def test_policy_sanitize(self):
        pc = PolicyConfig.from_dict({"confirm_ttl": 99999, "grant_minutes": 0, "tier_overrides": {"x": 9, "y": 3},
                                     "allowed_folders": "notalist", "input_injection": 1})
        self.assertEqual(pc.confirm_ttl, 600); self.assertEqual(pc.grant_minutes, 1)
        self.assertEqual(pc.tier_overrides, {"y": 3}); self.assertEqual(pc.allowed_folders, [])
        self.assertIs(pc.input_injection, True)

    def test_dotenv_ignores_placeholders(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / ".env"
            f.write_text("IGRIS_T1=your_key_here\nIGRIS_T2=real-value\n# c\n")
            os.environ.pop("IGRIS_T1", None); os.environ.pop("IGRIS_T2", None)
            self.assertEqual(load_dotenv(f), ["IGRIS_T2"])
            self.assertNotIn("IGRIS_T1", os.environ)
            os.environ.pop("IGRIS_T2", None)


class SecretTests(unittest.TestCase):
    def test_store_basic(self):
        st = SecretStore([MemoryBackend()])
        st.set("provider:x", "real-key-123456")
        self.assertEqual(st.get("provider:x"), "real-key-123456")
        with self.assertRaises(ValueError):
            st.set("provider:y", "your_key_here")
        st.delete("provider:x"); self.assertIsNone(st.get("provider:x"))

    def test_no_secure_backend_refuses_plaintext_by_default(self):
        with tempfile.TemporaryDirectory() as t:
            st = SecretStore([EnvBackend(), FileBackend(Path(t) / "k.json")])
            with self.assertRaises(SecretStoreUnavailable):
                st.set("provider:x", "real-key-123456")
            st2 = SecretStore([FileBackend(Path(t) / "k.json")], allow_insecure_write=True)
            self.assertEqual(st2.set("provider:x", "real-key-123456"), "file")

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_file_backend_is_0600(self):
        with tempfile.TemporaryDirectory() as t:
            fb = FileBackend(Path(t) / "k.json"); fb.set("a", "b")
            self.assertEqual(stat.S_IMODE(os.stat(fb.path).st_mode), 0o600)

    def test_env_backend(self):
        os.environ["GEMINI_API_KEY"] = "env-key-value-123456"
        try:
            self.assertEqual(SecretStore([EnvBackend()]).get("provider:gemini"), "env-key-value-123456")
            os.environ["GEMINI_API_KEY"] = "PASTE_YOUR_KEY_HERE"
            self.assertIsNone(SecretStore([EnvBackend()]).get("provider:gemini"))
        finally:
            os.environ.pop("GEMINI_API_KEY", None)

    def test_internal_key_stable(self):
        with tempfile.TemporaryDirectory() as t:
            st = SecretStore([MemoryBackend()])
            k1, secure1 = get_or_create_key(st, "internal:k", Path(t) / "f.json")
            k2, _ = get_or_create_key(st, "internal:k", Path(t) / "f.json")
            self.assertEqual(k1, k2); self.assertEqual(len(k1), 32); self.assertTrue(secure1)

    def test_internal_key_file_fallback_flagged_insecure(self):
        with tempfile.TemporaryDirectory() as t:
            st = SecretStore([EnvBackend()])
            k1, secure = get_or_create_key(st, "internal:k", Path(t) / "f.json")
            k2, secure2 = get_or_create_key(st, "internal:k", Path(t) / "f.json")
            self.assertEqual(k1, k2); self.assertFalse(secure); self.assertFalse(secure2)


class AuditTests(unittest.TestCase):
    def mk(self, t, key=None):
        return AuditLog(Path(t) / "a.jsonl", key)

    def fill(self, a, n=5):
        for i in range(n):
            a.append("test", "evt", {"i": i})

    def test_clean_chain(self):
        with tempfile.TemporaryDirectory() as t:
            a = self.mk(t); self.fill(a)
            r = a.verify(); self.assertTrue(r.ok); self.assertEqual(r.entries, 5)

    def test_persists_across_instances(self):
        with tempfile.TemporaryDirectory() as t:
            a = self.mk(t); self.fill(a, 3)
            b = self.mk(t); b.append("x", "y")
            self.assertTrue(b.verify().ok); self.assertEqual(b.count, 4)

    def test_edit_detected(self):
        with tempfile.TemporaryDirectory() as t:
            a = self.mk(t); self.fill(a)
            lines = a.path.read_text().splitlines()
            e = json.loads(lines[2]); e["data"]["i"] = 999; lines[2] = json.dumps(e)
            a.path.write_text("\n".join(lines) + "\n")
            r = a.verify(); self.assertFalse(r.ok); self.assertEqual(r.bad_seq, 3)

    def test_delete_middle_detected(self):
        with tempfile.TemporaryDirectory() as t:
            a = self.mk(t); self.fill(a)
            lines = a.path.read_text().splitlines(); del lines[1]
            a.path.write_text("\n".join(lines) + "\n")
            self.assertFalse(a.verify().ok)

    def test_tail_truncation_detected_by_anchor(self):
        with tempfile.TemporaryDirectory() as t:
            a = self.mk(t); self.fill(a)
            lines = a.path.read_text().splitlines()[:3]
            a.path.write_text("\n".join(lines) + "\n")
            r = a.verify(); self.assertFalse(r.ok); self.assertEqual(r.anchor, "truncated")

    def test_reorder_detected(self):
        with tempfile.TemporaryDirectory() as t:
            a = self.mk(t); self.fill(a)
            lines = a.path.read_text().splitlines(); lines[1], lines[2] = lines[2], lines[1]
            a.path.write_text("\n".join(lines) + "\n")
            self.assertFalse(a.verify().ok)

    def test_hmac_prevents_recompute_without_key(self):
        with tempfile.TemporaryDirectory() as t:
            a = self.mk(t, key=b"k" * 32); self.fill(a, 3)
            self.assertTrue(a.verify().ok)
            other = AuditLog(a.path, key=b"z" * 32)
            self.assertFalse(other.verify().ok)

    def test_secrets_never_written(self):
        with tempfile.TemporaryDirectory() as t:
            a = self.mk(t)
            a.append("x", "e", {"api_key": "SECRETVALUE", "text": "sk-" + "q" * 40})
            raw = a.path.read_text()
            self.assertNotIn("SECRETVALUE", raw); self.assertNotIn("q" * 40, raw)

    def test_concurrent_appends_keep_chain(self):
        with tempfile.TemporaryDirectory() as t:
            a = self.mk(t)
            ts = [threading.Thread(target=self.fill, args=(a, 20)) for _ in range(4)]
            [x.start() for x in ts]; [x.join() for x in ts]
            r = a.verify(); self.assertTrue(r.ok); self.assertEqual(r.entries, 80)


class EventTests(unittest.TestCase):
    def test_publish_subscribe_replay(self):
        b = EventBus(); b.publish("a"); b.publish("b")
        s = b.subscribe(since=0)
        self.assertEqual([s.get(0.1)["type"], s.get(0.1)["type"]], ["a", "b"])
        b.publish("c"); self.assertEqual(s.get(0.5)["type"], "c")
        s.close(); b.publish("d")
        self.assertEqual([e["type"] for e in b.history(2)], ["c", "d"])

    def test_slow_subscriber_never_blocks(self):
        b = EventBus(); s = b.subscribe()
        for i in range(3000): b.publish("x")        # queue max 1000 -> must not block or raise
        self.assertEqual(len(b.history()), 500)


if __name__ == "__main__":
    unittest.main()
