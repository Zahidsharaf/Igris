import os, sys, threading, time, unittest

sys.path.insert(0, os.path.dirname(__file__))

# numpy builds the synthetic audio these tests listen to. Missing optional voice
# packages must skip the module during discovery instead of aborting collection.
try:
    import numpy as np
except ImportError as exc:
    raise unittest.SkipTest("numpy is not installed") from exc

try:
    import sounddevice  # noqa: F401  (optional; tests inject a fake)
    import faster_whisper  # noqa: F401
    import pyttsx3  # noqa: F401
except ImportError:
    pass

SR, FR = 16000, 480
rng = np.random.default_rng(1)

from harness import Rig, seq, tc
from igris.audio.service import VoiceService, AWAKE_SECONDS
from igris.audio.textfilters import find_wake_word, is_hallucination
from igris.audio.tts import speakable
from igris.audio.vad import EnergyVAD
from igris.events import EventBus


def silence(sec, level=0.003): return (rng.standard_normal(int(SR * sec)) * level).astype(np.float32)
def speech(sec, amp=0.25):
    t = np.arange(int(SR * sec)) / SR
    return (amp * np.sin(2 * np.pi * 220 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3 * t)) + rng.standard_normal(len(t)) * 0.01).astype(np.float32)
def frames(sig): return [sig[i:i + FR] for i in range(0, len(sig) - FR + 1, FR)]


class TextFilters(unittest.TestCase):
    def test_hallucinations_are_dropped(self):                # the kinds of text v1 let through from room noise
        for t in ("Thank you.", "Thanks for watching!", "[Music]", "(applause)", "you", "마이 highlighted dressed for rehearsal 음",
                  "مرحبا بك في القناة", "I I I I I I I I", "a", ""):
            self.assertTrue(is_hallucination(t), t)
        self.assertTrue(is_hallucination("set the volume", avg_logprob=-2.0))
        self.assertTrue(is_hallucination("ok then", avg_logprob=-1.2, no_speech_prob=0.8))
        for t in ("set volume to thirty", "open chrome", "arise what is the time"):
            self.assertFalse(is_hallucination(t, avg_logprob=-0.3, no_speech_prob=0.05), t)

    def test_wake_word_only_at_the_start(self):
        T = [("Arise, set volume to 30", (True, "set volume to 30")), ("arise", (True, "")), ("Arise.", (True, "")),
             ("a rise open chrome", (True, "open chrome")), ("Arize mute", (True, "mute")), ("arises what time is it", (True, "what time is it")),
             ("the sun will arise", (False, "")), ("rise and shine", (False, "")), ("set volume to 30", (False, "")),
             ("", (False, "")), ("promise me something", (False, ""))]
        for text, want in T: self.assertEqual(find_wake_word(text), want, text)

    def test_speakable_strips_urls_paths_and_markup(self):
        s = speakable("Opened https://example.com/a?b=1 and C:\\Users\\me\\Documents\\x.txt **now** `ok`")
        self.assertNotIn("http", s); self.assertNotIn("Users", s); self.assertNotIn("*", s); self.assertIn("a link", s)
        self.assertLessEqual(len(speakable("x " * 1000)), 400)


class VAD(unittest.TestCase):
    def run_vad(self, sig, vad=None):
        vad = vad or EnergyVAD(); out = []
        for f in frames(sig):
            u = vad.process(f)
            if u is not None: out.append(u)
        return out

    def test_one_phrase_gives_one_utterance_with_sensible_length(self):
        out = self.run_vad(np.concatenate([silence(1.0), speech(1.2), silence(1.2)]))
        self.assertEqual(len(out), 1); self.assertTrue(1.2 <= len(out[0]) / SR <= 2.4, len(out[0]) / SR)

    def test_silence_noise_and_clicks_produce_nothing(self):
        click = np.zeros(FR * 2, dtype=np.float32); click[100:140] = 0.5                    # 60 ms click
        self.assertEqual(self.run_vad(np.concatenate([silence(2.0), click, silence(1.5)])), [])
        self.assertEqual(self.run_vad(silence(3.0, 0.01)), [])                               # steady hiss

    def test_two_phrases_two_utterances_and_long_speech_is_split(self):
        sig = np.concatenate([silence(0.8), speech(1.0), silence(1.0), speech(1.0), silence(1.0)])
        self.assertEqual(len(self.run_vad(sig)), 2)
        long = self.run_vad(np.concatenate([silence(0.5), speech(20.0), silence(1.0)]))
        self.assertGreaterEqual(len(long), 2); self.assertTrue(all(len(u) / SR <= 15.5 for u in long))

    def test_steady_fan_noise_is_not_speech_and_stops_triggering(self):
        vad = EnergyVAD(); hum = np.concatenate([silence(6.0, 0.02), silence(0.1, 0.0)])
        self.assertEqual(self.run_vad(hum, vad), [])                                          # discarded as steady noise
        self.assertGreater(vad.threshold, 0.05)                                                # floor raised to the room
        out = self.run_vad(np.concatenate([speech(1.0, 0.4), silence(1.2, 0.02)]), vad); self.assertEqual(len(out), 1)

    def test_long_monologue_does_not_cut_itself_off(self):
        out = self.run_vad(np.concatenate([silence(0.5), speech(9.0), silence(1.0)]))
        self.assertEqual(len(out), 1); self.assertGreater(len(out[0]) / SR, 8.5)

    def test_adapts_to_a_noisy_room(self):
        vad = EnergyVAD(); self.run_vad(silence(3.0, 0.02), vad)                              # fan noise
        out = self.run_vad(np.concatenate([silence(0.5, 0.02), speech(1.0, 0.4), silence(1.2, 0.02)]), vad)
        self.assertEqual(len(out), 1)


class FakeSTT:
    def __init__(self, texts): self.texts, self.calls = list(texts), 0; self.ready = threading.Event()
    def load(self): self.ready.set()
    def transcribe(self, audio): self.calls += 1; return self.texts.pop(0) if self.texts else ""


class FakeTTS:
    def __init__(self): self.said, self.speaking = [], threading.Event()
    def speak(self, t): self.said.append(t)
    def stop(self): pass


class StubAgent:
    def __init__(self): self.calls = []
    def submit(self, text, source="ui"): self.calls.append((text, source)); return f"u{len(self.calls)}"


def say(svc, sec=1.0):
    out = None
    for f in frames(np.concatenate([speech(sec), silence(1.0)])):
        r = svc.process_frame(f); out = r or out
    return out


class Service(unittest.TestCase):
    def mk(self, texts, **kw):
        self.agent, self.tts, self.now = StubAgent(), FakeTTS(), [100.0]
        return VoiceService(self.agent, EventBus(), FakeSTT(texts), self.tts, clock=lambda: self.now[0], **kw)

    def test_wake_word_with_command(self):
        svc = self.mk(["Arise, set volume to 30"])
        self.assertEqual(say(svc), "set volume to 30"); self.assertEqual(self.agent.calls, [("set volume to 30", "voice")])

    def test_speech_without_wake_word_is_ignored(self):
        svc = self.mk(["set volume to 30", "delete everything"]); say(svc); say(svc); self.assertEqual(self.agent.calls, [])

    def test_bare_wake_word_then_command_within_window(self):
        svc = self.mk(["arise", "open chrome"]); say(svc); self.assertEqual(self.agent.calls, [])
        self.now[0] += 3; say(svc); self.assertEqual(self.agent.calls, [("open chrome", "voice")])
        say(svc); self.assertEqual(len(self.agent.calls), 1)                                  # window closed after one command

    def test_awake_window_expires(self):
        svc = self.mk(["arise", "open chrome"]); say(svc); self.now[0] += AWAKE_SECONDS + 1; say(svc)
        self.assertEqual(self.agent.calls, [])

    def test_hallucinations_never_reach_the_agent(self):
        svc = self.mk(["Thank you.", "[Music]", "arise", "마이 highlighted dressed for rehearsal 음", "uh"])
        for _ in range(5): say(svc)
        self.assertEqual(self.agent.calls, [])                       # even inside the awake window, noise is not a command
        self.assertEqual(svc.heard, ["arise"])                        # and it is not even "heard"

    def test_does_not_listen_while_speaking(self):
        svc = self.mk(["arise set volume to 5"]); self.tts.speaking.set(); say(svc)
        self.assertEqual(svc.stt.calls, 0); self.tts.speaking.clear(); say(svc); self.assertEqual(svc.stt.calls, 1)

    def test_exactly_one_capture_stream_even_if_started_twice(self):     # v1 opened the mic from two threads
        class FakeSD:
            instances = []
            class InputStream:
                def __init__(inner, **kw): inner.kw, inner.started, inner.closed = kw, False, False; FakeSD.instances.append(inner)
                def start(inner): inner.started = True
                def stop(inner): inner.started = False
                def close(inner): inner.closed = True
        sys.modules["sounddevice"] = FakeSD
        try:
            svc = self.mk([]); svc.start(); svc.start(); svc.start()
            self.assertEqual(len(FakeSD.instances), 1); st = FakeSD.instances[0]
            self.assertTrue(st.started); self.assertEqual((st.kw["samplerate"], st.kw["channels"]), (16000, 1))
            st.kw["callback"](np.ones((FR, 1), dtype=np.float32), FR, None, None)            # what the audio thread does
            self.assertEqual(svc._frames.qsize() >= 0, True)
            svc.stop(); self.assertTrue(st.closed); self.assertFalse(svc.enabled)
        finally: sys.modules.pop("sounddevice", None)

    def test_start_fails_cleanly_when_the_microphone_cannot_open(self):
        class BadSD:
            class InputStream:
                def __init__(inner, **kw): raise OSError("PortAudio library not found")
        sys.modules["sounddevice"] = BadSD
        try:
            svc = self.mk([]); sub = svc.bus.subscribe()
            with self.assertRaises(RuntimeError): svc.start()
            self.assertFalse(svc.enabled); self.assertEqual(svc._threads, [])                 # nothing half-started
            self.assertEqual(sub.get(0.5)["data"]["code"], "mic_unavailable")
        finally: sys.modules.pop("sounddevice", None)


class VoiceWithRealAgent(unittest.TestCase):
    def test_voice_turn_executes_and_reply_is_spoken_from_verified_result(self):
        r = Rig(); tts = FakeTTS()
        svc = VoiceService(r.agent, r.bus, FakeSTT(["arise set volume to 30"]), tts)
        r.agent.start(); svc._stop.clear(); svc.enabled = True
        threading.Thread(target=svc._speak_replies, daemon=True).start(); time.sleep(0.2)
        try:
            say(svc)
            for _ in range(80):
                if tts.said: break
                time.sleep(0.05)
            self.assertEqual(r.adapter.volume, 30); self.assertEqual(tts.said, ["Volume set to 30 percent."])
        finally: svc._stop.set(); r.agent.stop(); r.close()

    def test_a_voice_command_can_never_shut_the_computer_down(self):
        r = Rig(); svc = VoiceService(r.agent, r.bus, FakeSTT(["arise shut down the computer"]), FakeTTS())
        ap = r.approver(approve=True, source="voice"); r.agent.start()
        try:
            say(svc); time.sleep(1.2)
            self.assertIsNone(r.adapter.pending_shutdown); self.assertTrue(r.broker.pending())         # waiting for a CLICK
            r.broker.cancel_all()
        finally: ap.close(); r.agent.stop(); r.close()


if __name__ == "__main__":
    unittest.main()
