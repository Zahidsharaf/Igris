"""Anthropic Messages API client with native tool use."""
from __future__ import annotations

import time

from ..errors import EmptyResponse
from .base import LLMResponse, Message, Provider, ToolCall, http_json, is_chat_model


class AnthropicProvider(Provider):
    VERSION = "2023-06-01"

    def __init__(self, pid: str, base_url: str, model: str, api_key: str | None, timeout: float = 30.0, sleep=time.sleep):
        super().__init__(sleep)
        self.id, self.model, self.timeout = pid, model, timeout
        self.base = (base_url or "https://api.anthropic.com").rstrip("/")
        self.key = api_key

    def _headers(self) -> dict:
        return {"x-api-key": self.key or "", "anthropic-version": self.VERSION}

    @staticmethod
    def _wire_messages(messages: list[Message]) -> list[dict]:
        out: list[dict] = []
        for m in messages:
            if m.role == "tool":
                block = {"type": "tool_result", "tool_use_id": m.tool_call_id, "content": m.content}
                if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list) \
                        and out[-1]["content"] and out[-1]["content"][0].get("type") == "tool_result":
                    out[-1]["content"].append(block)            # all results for one assistant turn go together
                else:
                    out.append({"role": "user", "content": [block]})
            elif m.role == "assistant":
                blocks = []
                if m.content:
                    blocks.append({"type": "text", "text": m.content})
                for c in m.tool_calls:
                    blocks.append({"type": "tool_use", "id": c.id, "name": c.name, "input": c.args})
                out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "(no text)"}]})
            else:
                out.append({"role": "user", "content": m.content})
        return out

    def chat(self, system, messages, tools, max_tokens=1024) -> LLMResponse:
        body = {"model": self.model, "max_tokens": max_tokens, "system": system,
                "messages": self._wire_messages(messages)}
        if tools:
            body["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                             for t in tools]
        t0 = time.time()
        data = self._post(f"{self.base}/v1/messages", self._headers(), body)
        text, calls = [], []
        for b in data.get("content") or []:
            if b.get("type") == "text":
                text.append(b.get("text", ""))
            elif b.get("type") == "tool_use":
                calls.append(ToolCall(b.get("id", ""), b.get("name", ""), b.get("input") or {}))
        out = "".join(text).strip()
        if not out and not calls:
            raise EmptyResponse(f"Empty response (stop_reason={data.get('stop_reason')}).")
        u = data.get("usage") or {}
        return LLMResponse(out, calls, {"in": u.get("input_tokens"), "out": u.get("output_tokens")},
                           self.id, self.model, time.time() - t0)

    def list_models(self) -> list[str]:
        data = http_json("GET", f"{self.base}/v1/models?limit=100", self._headers(), None, self.timeout)
        return sorted(m["id"] for m in data.get("data", []) if m.get("id") and is_chat_model(m["id"]))
