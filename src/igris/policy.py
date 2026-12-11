"""
Deterministic policy engine. The language model proposes; this code decides.

  decide() -> ALLOW | CONFIRM | DENY, with reasons the user can read.

Rules (in order): disabled tool -> input-injection switch -> panic -> per-argument guards ->
rate limits -> failure loops -> tier mapping. Config can only make things STRICTER than the tool's
built-in tier (tier_overrides raise, never lower). After the model has read untrusted content in the
same turn, every action is escalated one tier.
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from .config import PolicyConfig
from .errors import PolicyDenied
from .guards import Guard, GuardConfig, resolve_args
from .tools.specs import ToolSpec


@dataclass
class TurnContext:
    source: str = "ui"                       # ui | voice | schedule | routine
    tainted: bool = False
    taint_reasons: list = field(default_factory=list)

    def taint(self, reason: str):
        self.tainted = True
        if reason not in self.taint_reasons:
            self.taint_reasons.append(reason)


@dataclass
class Decision:
    kind: str                                # allow | confirm | deny
    base_tier: int
    tier: int
    reasons: list = field(default_factory=list)
    min_source: str = "any"                  # "ui" = must be approved by a click in the UI
    grantable: bool = False
    resolved: dict = field(default_factory=dict)
    summary: str = ""

    def to_dict(self) -> dict:
        return {"kind": self.kind, "base_tier": self.base_tier, "tier": self.tier, "reasons": self.reasons,
                "min_source": self.min_source, "grantable": self.grantable, "summary": self.summary}


class PolicyEngine:
    def __init__(self, cfg: PolicyConfig, protected_extra: list | None = None, clock=time.monotonic):
        self._lock = threading.RLock()
        self._clock = clock
        self.protected_extra = list(protected_extra or [])
        self._panic = False
        self._grants: dict = {}
        self._calls: dict = {}
        self._global: deque = deque()
        self._fails: dict = {}
        self.reload(cfg)

    # ── configuration ───────────────────────────────────────────────────────
    def reload(self, cfg: PolicyConfig):
        with self._lock:
            self.cfg = cfg
            self.guard = Guard(self.guard_config())

    def guard_config(self) -> GuardConfig:
        c = self.cfg
        return GuardConfig(allowed_folders=list(c.allowed_folders), script_dirs=list(c.script_dirs),
                           apps=dict(c.apps), sites=dict(c.sites), allowed_domains=list(c.allowed_domains),
                           protected_extra=list(self.protected_extra), input_injection=c.input_injection,
                           sensitive_globs=list(c.sensitive_globs))

    # ── panic ────────────────────────────────────────────────────────────────
    @property
    def panic(self) -> bool:
        return self._panic

    def set_panic(self, on: bool):
        with self._lock:
            self._panic = bool(on)
            if on:
                self._grants.clear()

    # ── grants ("remember for N minutes", T2 only) ──────────────────────────────
    def grant(self, tool: str):
        with self._lock:
            self._grants[tool] = self._clock() + self.cfg.grant_minutes * 60

    def has_grant(self, tool: str) -> bool:
        with self._lock:
            exp = self._grants.get(tool)
            if exp and exp > self._clock():
                return True
            self._grants.pop(tool, None)
            return False

    def revoke_grants(self):
        with self._lock:
            self._grants.clear()

    # ── rate limits & loop detection ─────────────────────────────────────────────
    @staticmethod
    def _purge(dq: deque, now: float, window: float):
        while dq and now - dq[0] > window:
            dq.popleft()

    def _rate_ok(self, tool: str) -> str | None:
        now = self._clock()
        with self._lock:
            self._purge(self._global, now, 60)
            dq = self._calls.setdefault(tool, deque())
            self._purge(dq, now, 60)
            limit = self.cfg.tool_rate.get(tool, self.cfg.rate_per_min)
            if len(dq) >= limit:
                return f"Rate limit: more than {limit} '{tool}' actions in a minute."
            if len(self._global) >= self.cfg.global_per_min:
                return f"Global rate limit: more than {self.cfg.global_per_min} actions in a minute."
        return None

    def record_execution(self, spec: ToolSpec):
        now = self._clock()
        with self._lock:
            self._calls.setdefault(spec.name, deque()).append(now)
            self._global.append(now)

    @staticmethod
    def _key(spec: ToolSpec, args: dict) -> str:
        return spec.name + ":" + json.dumps(args, sort_keys=True, default=str)

    def record_result(self, spec: ToolSpec, args: dict, ok: bool):
        k = self._key(spec, args)
        now = self._clock()
        with self._lock:
            dq = self._fails.setdefault(k, deque())
            self._purge(dq, now, 60)
            if ok:
                dq.clear()
            else:
                dq.append(now)

    def _looping(self, spec: ToolSpec, args: dict) -> bool:
        with self._lock:
            dq = self._fails.get(self._key(spec, args))
            if not dq:
                return False
            self._purge(dq, self._clock(), 60)
            return len(dq) >= 3

    # ── the decision ──────────────────────────────────────────────────────────────
    def effective_tier(self, spec: ToolSpec, tainted: bool) -> tuple[int, int]:
        base = max(spec.tier, int(self.cfg.tier_overrides.get(spec.name, 0)))   # overrides only raise
        eff = min(4, base + 1) if tainted else base
        return base, eff

    def decide(self, spec: ToolSpec, args: dict, ctx: TurnContext) -> Decision:
        base, eff = self.effective_tier(spec, ctx.tainted)
        summary = spec.describe(args)
        d = Decision("deny", base, eff, summary=summary)

        def deny(reason: str) -> Decision:
            d.kind, d.reasons = "deny", [reason]
            return d

        if spec.name in self.cfg.disabled_tools:
            return deny(f"'{spec.name}' is switched off in Permissions.")
        if spec.needs_injection and not self.cfg.input_injection:
            return deny("Keyboard/mouse control is switched off. Enable it in Permissions if you want it.")
        if self._panic and eff > 0:
            return deny("PANIC mode is on: only read-only actions are allowed.")
        try:
            d.resolved = resolve_args(spec, args, self.guard)
        except PolicyDenied as e:
            return deny(e.user_message)
        why = self._rate_ok(spec.name)
        if why:
            return deny(why)
        if self._looping(spec, args):
            return deny("This exact action failed 3 times in the last minute; refusing to retry it.")

        if eff >= 4:
            if ctx.tainted and base < 4:
                return deny("this request read content from outside (a file, the clipboard, the process list or the web), "
                            "so destructive actions are refused automatically.")
            return deny("Tier-4 (critical) actions are not enabled in this version.")
        if ctx.tainted and eff > base and eff >= 2:
            d.reasons.append("Escalated one level: this request read content from outside (file, clipboard, "
                             "process list or web) that could contain hidden instructions.")
        if eff <= 1:
            d.kind = "allow"
            return d
        d.kind = "confirm"
        if eff == 2:
            d.grantable = not ctx.tainted
            d.reasons.append("Changes something on your computer (recoverable).")
            if d.grantable and self.has_grant(spec.name):
                d.kind, d.reasons = "allow", d.reasons + ["Allowed by your recent 'remember' grant."]
        else:
            d.reasons.append("Destructive or has an external effect: needs your explicit approval each time.")
        d.min_source = "ui" if (eff >= 3 or ctx.source in ("schedule", "routine")) else "any"
        return d
