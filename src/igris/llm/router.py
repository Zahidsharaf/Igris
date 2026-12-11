"""Provider chain with fallback and a circuit breaker."""
from __future__ import annotations

import logging
import time

from ..config import Settings, is_placeholder
from ..errors import (AuthRejected, BudgetExceeded, LLMError, ModelNotFound, NotConfigured, OutOfCredit)
from ..events import EventBus
from ..secrets import SecretStore
from .anthropic import AnthropicProvider
from .base import LLMResponse, Message, Provider
from .openai_compat import OpenAICompatProvider

log = logging.getLogger("igris.llm")
_PERSISTENT = (AuthRejected, ModelNotFound, OutOfCredit)       # will not fix themselves in a minute


class LLMRouter:
    def __init__(self, providers: list[Provider], bus: EventBus | None = None, clock=time.monotonic,
                 skipped: list[dict] | None = None, usage=None, limit_fn=None):
        self.providers, self.bus, self._clock = providers, bus, clock
        self.usage, self.limit_fn = usage, limit_fn or (lambda: 0)
        self.skipped = skipped or []                           # providers left out, with the reason
        self._state: dict[str, dict] = {p.id: {"fails": 0, "open_until": 0.0, "last_error": None,
                                               "last_ok": None, "latency_ms": None} for p in providers}

    def _emit(self, type_, data):
        if self.bus:
            self.bus.publish(type_, data)

    def chat(self, system: str, messages: list[Message], tools: list[dict], max_tokens: int = 1024) -> LLMResponse:
        if not self.providers:
            raise NotConfigured("No usable provider.")
        last: LLMError | None = None
        tried, over_budget = 0, False
        limit = int(self.limit_fn() or 0)
        spent = self.usage.tokens_today(metered_only=True) if (self.usage and limit) else 0
        for p in self.providers:
            st = self._state[p.id]
            if st["open_until"] > self._clock():
                continue
            if limit and getattr(p, "metered", True) and spent >= limit:
                over_budget = True                                    # local providers are never metered; they still run
                continue
            tried += 1
            try:
                r = p.chat(system, messages, tools, max_tokens)
            except LLMError as e:
                last = e
                if self.usage:
                    self.usage.error(p.id)
                st["fails"] += 1
                st["last_error"] = e.code
                if isinstance(e, _PERSISTENT):
                    st["open_until"] = self._clock() + 300
                elif st["fails"] >= 3:
                    st["open_until"] = self._clock() + 60
                log.warning("provider %s failed: %s", p.id, e.code)
                self._emit("llm.error", {"provider": p.id, **e.to_dict()})
                if not e.retriable:
                    raise
                continue
            st.update(fails=0, open_until=0.0, last_error=None, last_ok=time.time(),
                      latency_ms=round(r.latency * 1000))
            if self.usage:
                metered = getattr(p, "metered", True)
                tin = r.usage.get("in") or (sum(len(m.content or "") for m in messages) + len(system)) // 4
                tout = r.usage.get("out") or len(r.text or "") // 4
                self.usage.record(p.id, tin, tout, metered=metered)
            return r
        if last is not None:
            raise last
        if over_budget and tried == 0:
            raise BudgetExceeded("Daily token budget reached.")
        raise NotConfigured("All providers are temporarily disabled after repeated failures.",
                            user_message="Every model provider is temporarily failing. Check Models & Keys.")

    def status(self) -> list[dict]:
        out = []
        for p in self.providers:
            st = self._state[p.id]
            out.append({"id": p.id, "model": p.model, "breaker_open": st["open_until"] > self._clock(),
                        "last_error": st["last_error"], "last_ok": st["last_ok"], "latency_ms": st["latency_ms"]})
        return out + [{"id": s["id"], "skipped": s["reason"]} for s in self.skipped]


def build_provider(cfg, secrets: SecretStore, sleep=time.sleep) -> tuple[Provider | None, str | None]:
    """Returns (provider, None) or (None, reason)."""
    if is_placeholder(cfg.model):
        return None, "no model selected (pick one in Models & Keys)"
    key = secrets.get(f"provider:{cfg.id}") if cfg.needs_key else None
    if cfg.needs_key and not key:
        return None, "no API key saved"
    cls = AnthropicProvider if cfg.kind == "anthropic" else OpenAICompatProvider
    return cls(cfg.id, cfg.base_url, cfg.model, key, cfg.timeout, sleep), None


def build_router(settings: Settings, secrets: SecretStore, bus: EventBus | None = None, usage=None) -> LLMRouter:
    provs, skipped = [], []
    for pid in settings.provider_order:
        cfg = settings.provider(pid)
        if cfg is None:
            skipped.append({"id": pid, "reason": "not defined in settings"})
            continue
        p, why = build_provider(cfg, secrets)
        if p:
            provs.append(p)
        else:
            skipped.append({"id": pid, "reason": why})
    return LLMRouter(provs, bus, skipped=skipped, usage=usage, limit_fn=lambda: settings.daily_token_limit)
