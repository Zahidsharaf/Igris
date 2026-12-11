import json, os, threading, time, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from igris.config import Settings, ProviderConfig
from igris.errors import (AuthRejected, BadToolCall, EmptyResponse, ModelNotFound, NetworkDown, NotConfigured,
                          OutOfCredit, ProviderError, RateLimited, LLMError)
from igris.events import EventBus
from igris.llm.anthropic import AnthropicProvider
from igris.llm.base import (Message, ToolCall, LLMResponse, map_http_error, is_chat_model, suggest_model)
from igris.llm.fake import ScriptedProvider
from igris.llm.openai_compat import OpenAICompatProvider
from igris.llm.router import LLMRouter, build_router
from igris.secrets import SecretStore, MemoryBackend
from igris.tools.specs import llm_tools


def setUpModule():
    os.environ["no_proxy"] = os.environ["NO_PROXY"] = "127.0.0.1,localhost"


class FakeAPI:
    """A tiny local HTTP server that plays the part of a model provider."""
    def __init__(self):
        self.responses, self.requests = [], []
        api = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def _go(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                api.requests.append({"method": self.command, "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body})
                status, payload, hdrs = api.responses.pop(0) if api.responses else (200, {}, {})
                raw = payload if isinstance(payload, str) else json.dumps(payload)
                self.send_response(status)
                for k, v in hdrs.items(): self.send_header(k, v)
                self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw.encode())))
                self.end_headers(); self.wfile.write(raw.encode())
            do_GET = do_POST = _go

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def queue(self, status=200, payload=None, headers=None):
        self.responses.append((status, payload if payload is not None else {}, headers or {}))

    def close(self): self.srv.shutdown(); self.srv.server_close()


def oai_text(text): return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}
def oai_tool(name, args, cid="c1"):
    return {"choices": [{"message": {"content": None, "tool_calls": [{"id": cid, "type": "function",
            "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}}]}, "finish_reason": "tool_calls"}]}


class ErrorMapping(unittest.TestCase):
    def test_table(self):
        cases = [
            (400, '{"error":{"message":"Your credit balance is too low to access the Anthropic API"}}', OutOfCredit),
            (429, '{"error":{"code":"insufficient_quota","message":"You exceeded your current quota"}}', OutOfCredit),
            (402, "payment required", OutOfCredit),
            (401, "bad", AuthRejected), (403, "forbidden", AuthRejected),
            (400, '[{"error":{"message":"API key not valid. Please pass a valid API key.","status":"INVALID_ARGUMENT"}}]', AuthRejected),
            (404, '[{"error":{"message":"This model models/gemini-2.5-flash-lite is no longer available to new users."}}]', ModelNotFound),
            (400, '{"error":{"message":"The model `x` does not exist"}}', ModelNotFound),
            (429, '[{"error":{"code":429,"message":"You exceeded your current quota, please check your plan and billing details.","status":"RESOURCE_EXHAUSTED"}}]', RateLimited),
            (429, "slow down", RateLimited), (500, "oops", ProviderError), (503, "busy", ProviderError), (400, "bad request", ProviderError),
        ]
        for status, text, cls in cases:
            self.assertIsInstance(map_http_error(status, text), cls, f"{status} {text[:50]}")

    def test_user_messages_are_speakable(self):
        for e in (OutOfCredit(), AuthRejected(), ModelNotFound(), RateLimited(), NetworkDown(), EmptyResponse()):
            self.assertTrue(e.user_message.endswith(".")); self.assertNotIn("Error processing request", e.user_message)

    def test_model_list_helpers(self):
        self.assertFalse(is_chat_model("gemini-2.5-flash-preview-tts")); self.assertFalse(is_chat_model("text-embedding-3"))
        self.assertTrue(is_chat_model("gemini-3.5-flash-lite"))
        self.assertEqual(suggest_model(["gemini-3.1-pro-preview", "gemini-3.5-flash", "gemini-3.5-flash-lite", "x-tts"]), "gemini-3.5-flash-lite")
        self.assertIsNone(suggest_model([]))


class OpenAICompat(unittest.TestCase):
    def setUp(self): self.api = FakeAPI(); self.sleeps = []
    def tearDown(self): self.api.close()

    def prov(self, key="k", **kw):
        return OpenAICompatProvider("t", self.api.url + "/v1", "m1", key, 5, sleep=self.sleeps.append)

    def test_text_and_request_shape(self):
        self.api.queue(200, oai_text("hello"))
        r = self.prov().chat("SYS", [Message("user", "hi")], llm_tools({"click"}), 123)
        self.assertEqual((r.text, r.tool_calls, r.usage["in"]), ("hello", [], 5))
        q = self.api.requests[0]; b = q["body"]
        self.assertEqual(q["path"], "/v1/chat/completions"); self.assertEqual(q["headers"]["authorization"], "Bearer k")
        self.assertEqual([m["role"] for m in b["messages"]], ["system", "user"]); self.assertEqual(b["max_tokens"], 123)
        self.assertEqual(b["tool_choice"], "auto"); self.assertEqual(b["tools"][0]["type"], "function")
        names = [t["function"]["name"] for t in b["tools"]]; self.assertIn("set_volume", names); self.assertNotIn("click", names)
        self.assertNotIn("additionalProperties", json.dumps(b["tools"]))          # Gemini rejects it

    def test_tool_call_roundtrip_messages(self):
        self.api.queue(200, oai_tool("set_volume", {"level": 30}, cid=""))      # Gemini sometimes sends an empty id
        r = self.prov().chat("S", [Message("user", "vol 30")], [])
        self.assertEqual((r.tool_calls[0].name, r.tool_calls[0].args), ("set_volume", {"level": 30}))
        self.assertTrue(r.tool_calls[0].id)
        self.api.queue(200, oai_text("done"))
        msgs = [Message("user", "vol 30"), Message("assistant", "", [r.tool_calls[0]]),
                Message("tool", "Volume set", tool_call_id=r.tool_calls[0].id, name="set_volume")]
        self.prov().chat("S", msgs, [])
        wire = self.api.requests[1]["body"]["messages"]
        self.assertEqual([m["role"] for m in wire], ["system", "user", "assistant", "tool"])
        self.assertEqual(json.loads(wire[2]["tool_calls"][0]["function"]["arguments"]), {"level": 30})
        self.assertEqual(wire[3]["tool_call_id"], r.tool_calls[0].id)

    def test_openai_host_uses_max_completion_tokens(self):
        p = OpenAICompatProvider("o", "https://api.openai.com/v1", "m", "k")
        self.assertEqual(p._token_param(), "max_completion_tokens")

    def test_bad_tool_args_and_empty(self):
        self.api.queue(200, oai_tool("set_volume", "{not json"))
        with self.assertRaises(BadToolCall): self.prov().chat("S", [Message("user", "x")], [])
        self.api.queue(200, {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]})
        with self.assertRaises(EmptyResponse): self.prov().chat("S", [Message("user", "x")], [])
        self.api.queue(200, {})
        with self.assertRaises(EmptyResponse): self.prov().chat("S", [Message("user", "x")], [])

    def test_no_key_sends_no_auth_header(self):
        self.api.queue(200, oai_text("ok")); self.prov(key=None).chat("S", [Message("user", "x")], [])
        self.assertNotIn("authorization", self.api.requests[0]["headers"])

    def test_retry_on_429_then_success(self):
        self.api.queue(429, "slow", {"Retry-After": "2"}); self.api.queue(200, oai_text("ok"))
        self.assertEqual(self.prov().chat("S", [Message("user", "x")], []).text, "ok"); self.assertEqual(self.sleeps, [2.0])

    def test_no_retry_for_credit_or_auth_and_long_retry_after(self):
        self.api.queue(401, "no"); 
        with self.assertRaises(AuthRejected): self.prov().chat("S", [Message("user", "x")], [])
        self.assertEqual(len(self.api.requests), 1)
        self.api.queue(429, "slow", {"Retry-After": "60"})
        with self.assertRaises(RateLimited): self.prov().chat("S", [Message("user", "x")], [])
        self.assertEqual(self.sleeps, [])                                       # did not block for 60 s

    def test_persistent_500_gives_provider_error_after_one_retry(self):
        self.api.queue(500, "x"); self.api.queue(500, "x")
        with self.assertRaises(ProviderError): self.prov().chat("S", [Message("user", "x")], [])
        self.assertEqual(len(self.api.requests), 2)

    def test_network_down(self):
        p = OpenAICompatProvider("t", "http://127.0.0.1:9/v1", "m", "k", 2, sleep=lambda s: None)
        with self.assertRaises(NetworkDown): p.chat("S", [Message("user", "x")], [])

    def test_list_models_normalised_and_filtered(self):
        self.api.queue(200, {"data": [{"id": "models/gemini-3.5-flash"}, {"id": "models/gemini-embedding-001"},
                                      {"id": "models/gemini-3.5-flash-lite"}, {"id": "models/lyria-3"}]})
        self.assertEqual(self.prov().list_models(), ["gemini-3.5-flash", "gemini-3.5-flash-lite"])

    def test_check_flags_unknown_model(self):
        self.api.queue(200, {"data": [{"id": "other"}]})
        c = self.prov().check(); self.assertFalse(c["ok"]); self.assertEqual(c["code"], "model_not_found")
        self.api.queue(401, "no"); self.assertEqual(self.prov().check()["code"], "auth_rejected")
        self.api.queue(200, {"data": [{"id": "m1"}]}); self.assertTrue(self.prov().check()["ok"])


class Anthropic(unittest.TestCase):
    def setUp(self): self.api = FakeAPI()
    def tearDown(self): self.api.close()
    def prov(self): return AnthropicProvider("a", self.api.url, "claude-x", "k", 5, sleep=lambda s: None)

    def test_request_shape_and_tool_results_merged(self):
        self.api.queue(200, {"content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 3, "output_tokens": 1}})
        calls = [ToolCall("t1", "set_volume", {"level": 5}), ToolCall("t2", "set_mute", {"muted": True})]
        msgs = [Message("user", "do both"), Message("assistant", "working", calls),
                Message("tool", "vol ok", tool_call_id="t1"), Message("tool", "mute ok", tool_call_id="t2")]
        r = self.prov().chat("SYS", msgs, llm_tools({"click"}), 50)
        q = self.api.requests[0]; b = q["body"]
        self.assertEqual(q["path"], "/v1/messages"); self.assertEqual(q["headers"]["x-api-key"], "k")
        self.assertEqual(q["headers"]["anthropic-version"], "2023-06-01"); self.assertEqual(b["system"], "SYS")
        self.assertEqual([m["role"] for m in b["messages"]], ["user", "assistant", "user"])
        results = b["messages"][2]["content"]; self.assertEqual([x["tool_use_id"] for x in results], ["t1", "t2"])
        self.assertEqual(b["messages"][1]["content"][1]["type"], "tool_use")
        self.assertIn("input_schema", b["tools"][0]); self.assertEqual(r.usage["in"], 3)

    def test_parse_tool_use_and_errors(self):
        self.api.queue(200, {"content": [{"type": "text", "text": "sure"}, {"type": "tool_use", "id": "u1", "name": "set_volume", "input": {"level": 9}}]})
        r = self.prov().chat("S", [Message("user", "x")], [])
        self.assertEqual((r.text, r.tool_calls[0].args), ("sure", {"level": 9}))
        self.api.queue(200, {"content": []})
        with self.assertRaises(EmptyResponse): self.prov().chat("S", [Message("user", "x")], [])
        self.api.queue(400, {"type": "error", "error": {"type": "invalid_request_error", "message": "Your credit balance is too low to access the Anthropic API."}})
        with self.assertRaises(OutOfCredit): self.prov().chat("S", [Message("user", "x")], [])


class Router(unittest.TestCase):
    def mk(self, behaviour):
        calls = []
        def script(system, messages, tools):
            calls.append(1)
            b = behaviour()
            if isinstance(b, Exception): raise b
            return LLMResponse(b, [])
        return ScriptedProvider(script, "p"), calls

    def test_fallback_on_retriable_but_not_on_bad_tool_call(self):
        a, _ = self.mk(lambda: RateLimited()); b, _ = self.mk(lambda: "from b"); b.id = "b"
        r = LLMRouter([a, b]); self.assertEqual(r.chat("S", [], []).text, "from b")
        a2, _ = self.mk(lambda: BadToolCall()); b2, bc = self.mk(lambda: "x"); b2.id = "b2"
        with self.assertRaises(BadToolCall): LLMRouter([a2, b2]).chat("S", [], [])
        self.assertEqual(bc, [])

    def test_all_fail_raises_last_error_and_emits_events(self):
        bus = EventBus(); a, _ = self.mk(lambda: OutOfCredit()); b, _ = self.mk(lambda: NetworkDown()); b.id = "b"
        with self.assertRaises(NetworkDown): LLMRouter([a, b], bus).chat("S", [], [])
        self.assertEqual([e["data"]["code"] for e in bus.history()], ["out_of_credit", "network_down"])

    def test_circuit_breaker_opens_skips_and_closes(self):
        now = [0.0]; a, ac = self.mk(lambda: ProviderError()); b, bc = self.mk(lambda: "b ok"); b.id = "b"
        r = LLMRouter([a, b], clock=lambda: now[0])
        for _ in range(3): r.chat("S", [], [])
        self.assertEqual(len(ac), 3); r.chat("S", [], []); self.assertEqual(len(ac), 3)        # skipped while open
        self.assertTrue(r.status()[0]["breaker_open"])
        now[0] += 61; r.chat("S", [], []); self.assertEqual(len(ac), 4)                          # half-open retry

    def test_persistent_errors_open_breaker_for_5_minutes(self):
        now = [0.0]; a, ac = self.mk(lambda: AuthRejected()); b, _ = self.mk(lambda: "ok"); b.id = "b"
        r = LLMRouter([a, b], clock=lambda: now[0]); r.chat("S", [], []); now[0] += 200; r.chat("S", [], [])
        self.assertEqual(len(ac), 1)

    def test_empty_router(self):
        with self.assertRaises(NotConfigured): LLMRouter([]).chat("S", [], [])

    def test_build_router_skips_placeholders_and_missing_keys(self):
        s = Settings(); s.providers = [ProviderConfig("gemini", "openai_compat", "http://x/v1", "PASTE_MODEL_NAME_FROM_PROVIDER_DOCS"),
                                       ProviderConfig("openai", "openai_compat", "http://y/v1", "gpt-x"),
                                       ProviderConfig("ollama", "openai_compat", "http://localhost:11434/v1", "llama", needs_key=False)]
        s.provider_order = ["gemini", "openai", "ollama", "ghost"]
        r = build_router(s, SecretStore([MemoryBackend()]))
        self.assertEqual([p.id for p in r.providers], ["ollama"])
        reasons = {x["id"]: x["reason"] for x in r.skipped}
        self.assertIn("no model", reasons["gemini"]); self.assertIn("no API key", reasons["openai"]); self.assertIn("not defined", reasons["ghost"])


if __name__ == "__main__":
    unittest.main()
