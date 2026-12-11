"""OpenAI-compatible chat/completions client: OpenAI, Gemini (OpenAI endpoint), Groq, Ollama, LM Studio."""
from __future__ import annotations

import json
import time
from urllib.parse import urlparse

from ..errors import BadToolCall, EmptyResponse
from .base import LLMResponse, Message, Provider, ToolCall, http_json, is_chat_model


class OpenAICompatProvider(Provider):
    def __init__(self, pid: str, base_url: str, model: str, api_key: str | None, timeout: float = 30.0, sleep=time.sleep):
        super().__init__(sleep)
        self.id, self.model, self.timeout = pid, model, timeout
        self.base = base_url.rstrip("/")
        self.key = api_key
        self.metered = urlparse(self.base).hostname not in ("localhost", "127.0.0.1", "::1")

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.key}"} if self.key else {}

    def _token_param(self) -> str:
        # api.openai.com rejects `max_tokens` for newer models; compatible servers still expect it.
        return "max_completion_tokens" if urlparse(self.base).hostname == "api.openai.com" else "max_tokens"

    @staticmethod
    def _wire_messages(system: str, messages: list[Message]) -> list[dict]:
        out = [{"role": "system", "content": system}]
        for m in messages:
            if m.role == "assistant" and m.tool_calls:
                out.append({"role": "assistant", "content": m.content or None, "tool_calls": [
                    {"id": c.id, "type": "function",
                     "function": {"name": c.name, "arguments": json.dumps(c.args)}} for c in m.tool_calls]})
            elif m.role == "tool":
                out.append({"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content})
            else:
                out.append({"role": m.role, "content": m.content})
        return out

    def chat(self, system, messages, tools, max_tokens=1024) -> LLMResponse:
        body = {"model": self.model, "messages": self._wire_messages(system, messages),
                self._token_param(): max_tokens}
        if tools:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
            body["tool_choice"] = "auto"
        t0 = time.time()
        data = self._post(f"{self.base}/chat/completions", self._headers(), body)
        try:
            choice = data["choices"][0]
            msg = choice.get("message") or {}
        except (KeyError, IndexError, TypeError):
            raise EmptyResponse("No choices in the response.") from None
        calls = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            raw = fn.get("arguments", {})
            try:
                args = raw if isinstance(raw, dict) else json.loads(raw or "{}")
                if not isinstance(args, dict):
                    raise ValueError("arguments are not an object")
            except ValueError:
                raise BadToolCall(f"Tool call '{fn.get('name')}' had unparseable arguments.") from None
            calls.append(ToolCall(tc.get("id") or f"call_{i}", str(fn.get("name", "")), args))
        text = (msg.get("content") or "").strip() if isinstance(msg.get("content"), str) else ""
        if not text and not calls:
            raise EmptyResponse(f"Empty response (finish_reason={choice.get('finish_reason')}).")
        u = data.get("usage") or {}
        return LLMResponse(text, calls, {"in": u.get("prompt_tokens"), "out": u.get("completion_tokens")},
                           self.id, self.model, time.time() - t0)

    def list_models(self) -> list[str]:
        data = http_json("GET", f"{self.base}/models", self._headers(), None, self.timeout)
        ids = []
        for m in data.get("data") or data.get("models") or []:
            mid = m.get("id") or m.get("name") or ""
            mid = mid[7:] if mid.startswith("models/") else mid
            if mid and is_chat_model(mid):
                ids.append(mid)
        return sorted(set(ids))
