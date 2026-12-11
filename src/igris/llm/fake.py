"""Scripted provider for tests, demos and offline UI development. Never used unless explicitly selected."""
from __future__ import annotations

from typing import Callable

from .base import LLMResponse, Message, Provider, ToolCall


class ScriptedProvider(Provider):
    def __init__(self, script: Callable[[str, list, list], LLMResponse], pid: str = "scripted", model: str = "scripted-1"):
        super().__init__()
        self.id, self.model, self.script = pid, model, script
        self.calls: list = []

    def chat(self, system, messages, tools, max_tokens=1024) -> LLMResponse:
        self.calls.append((system, list(messages), list(tools)))
        r = self.script(system, messages, tools)
        r.provider, r.model = self.id, self.model
        return r

    def list_models(self) -> list[str]:
        return [self.model]
