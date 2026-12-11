"""
The agent turn pipeline. Every action, whether it comes from the fast-path router, the language model,
a routine or a button, goes through exactly the same steps:

  validate -> policy -> (approval) -> re-check -> execute -> verify -> audit -> report

The words spoken or shown as the result of an action are produced by CODE from the verified result,
never copied from what the model said it did.
"""
from __future__ import annotations

import hashlib
import json
import logging
import queue
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .audit import AuditLog
from .brain.guard import detect, spotlight
from .brain.intents import IntentRouter
from .confirm import ApprovalBroker
from .config import Settings
from .errors import BadToolCall, IgrisError, LLMError, PolicyDenied
from .events import EventBus
from .executor import ExecutorClient
from .llm.base import Message, ToolCall
from .llm.router import LLMRouter
from .memory import MemoryRejected, MemoryStore
from .policy import PolicyEngine, TurnContext
from .reminders import Reminders
from .routines import RoutineStore
from .schema import ValidationError
from .tools.result import ExecResult
from .tools.specs import TOOLS, get_spec
from .util import new_id, redact_text, truncate

log = logging.getLogger("igris.agent")
MAX_INPUT = 2000
_CTRL = __import__("re").compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass
class Outcome:
    id: str
    tool: str
    args: dict
    status: str                 # verified | unverified | failed | denied | declined | expired | cancelled
    spoken: str
    data: dict = field(default_factory=dict)
    untrusted: bool = False
    undoable: bool = False
    tier: int = 0
    reasons: list = field(default_factory=list)

    @property
    def done(self) -> bool:
        return self.status in ("verified", "unverified")

    def to_dict(self) -> dict:
        return {"id": self.id, "tool": self.tool, "args": self.args, "status": self.status, "spoken": self.spoken,
                "undoable": self.undoable, "tier": self.tier, "reasons": self.reasons}


class Agent:
    def __init__(self, *, settings: Settings, policy: PolicyEngine, executor: ExecutorClient, router: LLMRouter,
                 memory: MemoryStore, reminders: Reminders, audit: AuditLog, bus: EventBus, broker: ApprovalBroker,
                 routines: RoutineStore | None = None, prompts_dir: Path | None = None):
        self.settings, self.policy, self.executor, self.router = settings, policy, executor, router
        self.memory, self.reminders, self.audit, self.bus, self.broker = memory, reminders, audit, bus, broker
        self.routines = routines
        self.prompt_path = (prompts_dir or Path(__file__).parent / "brain" / "prompts") / "system.md"
        self.intents = IntentRouter(lambda: self.policy.cfg.apps, lambda: self.policy.cfg.sites,
                                    lambda: self.policy.cfg.allowed_folders)
        self.history: list[Message] = []
        self.transcript: deque = deque(maxlen=200)
        self._undo: OrderedDict = OrderedDict()
        self._q: queue.Queue = queue.Queue()
        self._worker: threading.Thread | None = None
        self._cancel = threading.Event()
        self._busy = threading.Event()

    # ── lifecycle ───────────────────────────────────────────────────────────
    def start(self):
        if self._worker:
            return
        def loop():
            while True:
                item = self._q.get()
                if item is None:
                    return
                text, source, turn_id = item
                try:
                    self.handle(text, source, turn_id)
                except Exception:
                    log.exception("turn crashed")
        self._worker = threading.Thread(target=loop, daemon=True, name="agent")
        self._worker.start()

    def stop(self):
        self._q.put(None)
        if self._worker:
            self._worker.join(2)

    def submit(self, text: str, source: str = "ui") -> str:
        turn_id = new_id("u")
        self._q.put((text, source, turn_id))
        return turn_id

    @property
    def busy(self) -> bool:
        return self._busy.is_set() or not self._q.empty()

    # ── events ──────────────────────────────────────────────────────────────
    def _status(self, state: str):
        self.bus.publish("status", {"state": state})

    def _chat(self, role: str, text: str, turn_id: str, **extra):
        msg = {"id": new_id("msg"), "role": role, "text": text, "turn_id": turn_id, "ts": time.time(), **extra}
        self.transcript.append(msg)
        self.bus.publish("chat.message", msg)
        return msg

    # ── panic ───────────────────────────────────────────────────────────────
    def set_panic(self, on: bool):
        self.policy.set_panic(on)
        if on:
            self._cancel.set()
            self.broker.cancel_all("panic")
        self.audit.append("user", "panic", {"on": on})
        self.bus.publish("panic", {"on": on})
        self._status("panic" if on else "idle")

    # ── helpers ─────────────────────────────────────────────────────────────
    @staticmethod
    def _clean(text: str) -> str:
        t = _CTRL.sub("", text or "").strip()
        if not t:
            raise ValueError("Empty message.")
        return t[:MAX_INPUT]

    def _visible_tools(self) -> list[dict]:
        cfg = self.policy.cfg
        return [s.llm_tool() for s in TOOLS.values()
                if s.name not in cfg.disabled_tools and not (s.needs_injection and not cfg.input_injection)]

    def _system_prompt(self, user_text: str) -> str:
        base = self.prompt_path.read_text(encoding="utf-8")
        now = datetime.now().strftime("%A %d %B %Y, %H:%M")
        mem = self.memory.block(user_text)
        return f"{base}\nCurrent local time: {now}.\n" + (f"\n{mem}\n" if mem else "")

    @staticmethod
    def _tool_message(o: Outcome) -> str:
        # Everything the model sees is scrubbed of API keys / card / ID numbers first: a cloud model never gets them.
        if o.untrusted:        # even the summary can contain attacker-chosen text (file names, process names)
            payload = redact_text(json.dumps({"summary": o.spoken, "data": o.data}, default=str, ensure_ascii=False))
            return json.dumps({"status": o.status}) + "\n" + spotlight(payload, o.tool)
        body = {"status": o.status, "summary": o.spoken}
        if o.data:
            body["data"] = o.data
        return redact_text(truncate(json.dumps(body, default=str, ensure_ascii=False), 3000))

    # ── the turn ────────────────────────────────────────────────────────────
    def handle(self, text: str, source: str = "ui", turn_id: str | None = None) -> dict:
        turn_id = turn_id or new_id("u")
        self._busy.set()
        self._cancel.clear()
        try:
            text = self._clean(text)
        except ValueError as e:
            self._busy.clear()
            return {"turn_id": turn_id, "error": {"code": "empty", "message": str(e)}}
        self.audit.append("user", "input", {"source": source, "chars": len(text),
                                            "sha256": hashlib.sha256(text.encode()).hexdigest()[:16],
                                            "injection_hints": detect(text)})
        self._chat("user", text, turn_id, source=source)
        self.bus.publish("turn.started", {"turn_id": turn_id})
        self._status("thinking")
        ctx = TurnContext(source=source)
        outcomes: list[Outcome] = []
        model_text, error = "", None
        try:
            calls = self.intents.match(text)
            if calls:
                for tool, args in calls:
                    outcomes.append(self.run_tool_call(ToolCall(new_id("c"), tool, args), ctx, turn_id))
            else:
                model_text = self._llm_loop(text, ctx, turn_id, outcomes)
        except LLMError as e:
            error = e
        except IgrisError as e:
            error = e
        except Exception as e:                                  # a bug must never take the assistant down
            log.exception("turn failed")
            error = IgrisError(str(e), user_message="Something went wrong inside the assistant.")
        result = self._finish(turn_id, text, outcomes, model_text, error)
        self._busy.clear()
        return result

    def _finish(self, turn_id, text, outcomes, model_text, error) -> dict:
        if error is not None:
            self.audit.append("system", "turn.error", {"code": error.code, "turn_id": turn_id})
            self.bus.publish("error", {**error.to_dict(), "turn_id": turn_id})
            self._chat("assistant", error.user_message, turn_id, error=True, code=error.code,
                       outcomes=[o.to_dict() for o in outcomes])                                  # never stored in history
            self._status("error")
            self.bus.publish("turn.finished", {"turn_id": turn_id, "error": error.code})
            return {"turn_id": turn_id, "spoken": error.user_message, "error": error.to_dict(),
                    "outcomes": [o.to_dict() for o in outcomes]}
        results = " ".join(o.spoken for o in outcomes if o.spoken).strip()
        shown = results or model_text or "Understood."
        spoken = results or model_text or "Understood."
        self._chat("assistant", shown, turn_id, note=(model_text if results and model_text else ""),
                   outcomes=[o.to_dict() for o in outcomes])
        # History keeps the TRUTH (what code reports), not what the model claimed.
        self.history += [Message("user", redact_text(text)), Message("assistant", redact_text(spoken))]
        self.history = self.history[-self.settings.history_turns * 2:]
        self._status("idle")
        self.bus.publish("turn.finished", {"turn_id": turn_id})
        return {"turn_id": turn_id, "spoken": spoken, "note": model_text if results else "", "error": None,
                "outcomes": [o.to_dict() for o in outcomes]}

    def _llm_loop(self, text: str, ctx: TurnContext, turn_id: str, outcomes: list) -> str:
        system = self._system_prompt(text)
        msgs = list(self.history) + [Message("user", redact_text(text))]
        tools = self._visible_tools()
        seen: set = set()
        repaired = False
        for _ in range(self.settings.max_steps):
            if self._cancel.is_set():
                raise IgrisError("cancelled", user_message="Cancelled.")
            try:
                resp = self.router.chat(system, msgs, tools, 1024)
            except BadToolCall:
                if repaired:
                    raise
                repaired = True                                  # re-prompt exactly once
                msgs.append(Message("user", "(system notice) Your previous tool call had unparseable arguments. "
                                            "Call the tool again with valid JSON arguments, or answer in plain text."))
                continue
            self.audit.append("llm", "response", {"provider": resp.provider, "model": resp.model, "tokens": resp.usage,
                                                  "latency_ms": int(resp.latency * 1000),
                                                  "tool_calls": [c.name for c in resp.tool_calls]})
            if not resp.tool_calls:
                return resp.text
            msgs.append(Message("assistant", resp.text, resp.tool_calls))
            for c in resp.tool_calls:
                key = c.name + json.dumps(c.args, sort_keys=True, default=str)
                if key in seen:
                    out = Outcome(new_id("a"), c.name, c.args, "failed", "That exact action was already requested in this turn.")
                else:
                    seen.add(key)
                    out = self.run_tool_call(c, ctx, turn_id)
                outcomes.append(out)
                msgs.append(Message("tool", self._tool_message(out), tool_call_id=c.id, name=c.name))
        return "I stopped after reaching the step limit."

    # ── one action ──────────────────────────────────────────────────────────
    def _outcome(self, aid, call, args, status, spoken, tier=0, reasons=None, **kw) -> Outcome:
        o = Outcome(aid, call.name, args, status, spoken, tier=tier, reasons=reasons or [], **kw)
        self.audit.append("agent", "action.result", {"id": aid, "tool": call.name, "args": args, "status": status,
                                                     "tier": tier, "result": truncate(spoken, 200)})
        self.bus.publish("action.result", o.to_dict())
        return o

    def run_tool_call(self, call: ToolCall, ctx: TurnContext, turn_id: str = "") -> Outcome:
        aid = new_id("a")
        spec = get_spec(call.name)
        args = call.args if isinstance(call.args, dict) else {}
        if spec is None:
            return self._outcome(aid, call, args, "denied", f"There is no tool called '{call.name}'.")
        try:
            args = spec.schema.validate(args)
        except ValidationError as e:
            return self._outcome(aid, call, args, "failed", "Invalid arguments: " + "; ".join(e.problems), spec.tier)
        d = self.policy.decide(spec, args, ctx)
        self.audit.append("policy", "decision", {"id": aid, "tool": spec.name, "args": args, "kind": d.kind,
                                                 "tier": d.tier, "base_tier": d.base_tier, "reasons": d.reasons,
                                                 "source": ctx.source, "tainted": ctx.tainted})
        self.bus.publish("action.proposed", {"id": aid, "tool": spec.name, "args": args, "tier": d.tier,
                                             "summary": d.summary, "decision": d.kind, "reasons": d.reasons})
        if d.kind == "deny":
            return self._outcome(aid, call, args, "denied", f"Blocked: {d.reasons[0] if d.reasons else 'policy'}", d.tier, d.reasons)
        if d.kind == "confirm":
            if spec.name == "forget":
                try:
                    hits = self.memory.forget(args["query"], dry_run=True)
                    d.summary += "\nWould delete: " + ("; ".join(truncate(h["text"], 60) for h in hits) or "(nothing)")
                except MemoryRejected as e:
                    return self._outcome(aid, call, args, "failed", e.user_message, d.tier)
            self._status("awaiting_approval")
            ap = self.broker.request(aid, spec.name, args, d, self.policy.cfg.confirm_ttl)
            verdict = self.broker.wait(ap)
            self._status("acting")
            if verdict != "approved":
                status = "declined" if verdict == "denied" else verdict       # broker "denied" = the user clicked Deny
                msg = {"declined": "Cancelled: you declined that action.",
                       "expired": "That approval request expired, so I did nothing.",
                       "cancelled": "Cancelled."}.get(status, "Cancelled.")
                return self._outcome(aid, call, args, status, msg, d.tier, d.reasons)
            if ap.remember:
                self.policy.grant(spec.name)
            d2 = self.policy.decide(spec, args, ctx)             # conditions may have changed while waiting (panic!)
            if d2.kind == "deny":
                return self._outcome(aid, call, args, "denied", f"Blocked: {d2.reasons[0]}", d2.tier, d2.reasons)
        # execute
        self.policy.record_execution(spec)
        self._status("acting")
        self.bus.publish("action.running", {"id": aid, "tool": spec.name})
        try:
            res = self._run_internal(spec.name, args) if spec.internal else self.executor.call(spec.name, args)
        except Exception as e:
            log.exception("tool crashed")
            res = ExecResult.failed(f"{type(e).__name__}: {e}")
        self.policy.record_result(spec, args, res.ok)
        if res.untrusted or spec.untrusted_output:
            ctx.taint(f"tool:{spec.name}")
        out = Outcome(aid, spec.name, args, res.status, res.spoken, res.data, res.untrusted or spec.untrusted_output,
                      bool(res.undo), d.tier, d.reasons)
        if res.undo:
            self._undo[aid] = {"token": res.undo, "internal": spec.internal, "tool": spec.name, "ts": time.time()}
            while len(self._undo) > 100:
                self._undo.popitem(last=False)
        self.audit.append("agent", "action.result", {"id": aid, "tool": spec.name, "args": args, "status": res.status,
                                                     "tier": d.tier, "undoable": bool(res.undo),
                                                     "result": truncate(res.spoken, 200)})
        self.bus.publish("action.result", out.to_dict())
        return out

    # ── tools that run inside the core (no OS access) ────────────────────────
    def _run_internal(self, name: str, a: dict) -> ExecResult:
        R = ExecResult
        if name == "get_time":
            n = datetime.now()
            return R.verified(f"It is {n:%H:%M} on {n:%A}, {n.day} {n:%B %Y}.", {"iso": n.isoformat(timespec="seconds")})
        if name == "recall":
            hits = self.memory.search(a["query"])
            if not hits:
                return R.verified("I have nothing stored about that.")
            return R.verified("I remember: " + "; ".join(h["text"] for h in hits) + ".", {"items": [h["text"] for h in hits]})
        if name == "list_reminders":
            p = self.reminders.pending()
            if not p:
                return R.verified("You have no pending reminders.")
            mins = lambda r: max(0, round((r["due"] - time.time()) / 60))
            return R.verified(f"{len(p)} reminder{'s' if len(p) != 1 else ''}: " +
                              "; ".join(f"{r['text']} in {mins(r)} min" for r in p[:5]) + ".", {"reminders": p})
        if name == "set_reminder":
            try:
                r = self.reminders.add(a["text"], a["in_minutes"])
            except ValueError as e:
                return R.failed(str(e))
            if not any(x["id"] == r["id"] for x in self.reminders.pending()):
                return R.failed("The reminder was not saved.")
            at = datetime.fromtimestamp(r["due"]).strftime("%H:%M")
            return R.verified(f"Reminder set for {at}: {r['text']}.", {"id": r["id"]}, {"op": "cancel_reminder", "id": r["id"]})
        if name == "cancel_reminder":
            return R.verified("Reminder cancelled.") if self.reminders.cancel(a["id"]) else R.failed("No such pending reminder.")
        if name == "remember":
            try:
                m = self.memory.add(a["text"], a.get("category", "note"), source="user_confirmed")
            except MemoryRejected as e:
                return R.failed(e.user_message)
            if not any(x["id"] == m["id"] for x in self.memory.list()):
                return R.failed("The memory was not saved.")
            return R.verified("I will remember that.", {"id": m["id"]}, {"op": "forget_memory", "id": m["id"]})
        if name == "forget":
            try:
                hits = self.memory.forget(a["query"])
            except MemoryRejected as e:
                return R.failed(e.user_message)
            if not hits:
                return R.failed("Nothing matched, so nothing was forgotten.")
            return R.verified(f"Forgot {len(hits)} memor{'ies' if len(hits) != 1 else 'y'}.", {"count": len(hits)})
        return R.failed(f"Internal tool '{name}' is not implemented.")

    # ── undo ────────────────────────────────────────────────────────────────
    def undo(self, action_id: str) -> dict:
        rec = self._undo.get(action_id)
        if not rec:
            return {"ok": False, "message": "Nothing to undo for that action (it may be too old)."}
        if self.policy.panic:
            return {"ok": False, "message": "Undo is disabled while PANIC mode is on."}
        tok = rec["token"]
        if rec["internal"]:
            if tok.get("op") == "cancel_reminder":
                ok = self.reminders.cancel(tok["id"])
            elif tok.get("op") == "forget_memory":
                ok = self.memory.delete(tok["id"])
            else:
                ok = False
            res = ExecResult.verified("Undone.") if ok else ExecResult.failed("That could not be undone.")
        else:
            res = self.executor.undo(tok)
        self.audit.append("user", "action.undo", {"id": action_id, "tool": rec["tool"], "ok": res.ok})
        if res.ok:
            self._undo.pop(action_id, None)
        self.bus.publish("action.undone", {"id": action_id, "ok": res.ok, "message": res.spoken})
        return {"ok": res.ok, "message": res.spoken}

    # ── routines ────────────────────────────────────────────────────────────
    def run_routine(self, name: str, dry_run: bool = False) -> dict:
        r = self.routines.get(name) if self.routines else None
        if not r:
            return {"ok": False, "message": f"No routine called '{name}'."}
        ctx = TurnContext(source="routine")
        steps = []
        try:
            self._run_routine_steps(r, ctx, name, dry_run, steps)
        finally:
            if not dry_run:
                self._status("idle")                                  # direct tool runs must not leave the orb "acting"
        self.audit.append("user", "routine", {"name": name, "dry_run": dry_run, "steps": len(steps)})
        return {"ok": True, "dry_run": dry_run, "steps": steps}

    def _run_routine_steps(self, r, ctx, name, dry_run, steps):
        for st in r["steps"]:
            spec = get_spec(st["tool"])
            args = st.get("args", {})
            if dry_run:
                try:
                    clean = spec.schema.validate(args)
                    d = self.policy.decide(spec, clean, ctx)
                    steps.append({"tool": spec.name, "summary": d.summary, "decision": d.kind, "tier": d.tier,
                                  "reasons": d.reasons})
                except ValidationError as e:
                    steps.append({"tool": spec.name, "summary": spec.describe(args), "decision": "invalid",
                                  "reasons": e.problems})
                continue
            o = self.run_tool_call(ToolCall(new_id("c"), st["tool"], args), ctx, name)
            steps.append(o.to_dict())
            if o.status in ("denied", "declined", "expired", "cancelled"):
                break                                            # stop at the first step the user/policy refused
