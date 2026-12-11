"""
Human-in-the-loop approvals. Only an authenticated UI request can approve a T3 action; the language
model has no path to this module. Voice may approve T2 at most.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from .errors import PolicyDenied
from .events import EventBus
from .policy import Decision
from .util import new_id


@dataclass
class Approval:
    id: str
    tool: str
    args: dict
    decision: Decision
    created: float
    expires: float
    event: threading.Event = field(default_factory=threading.Event)
    outcome: str | None = None            # approved | denied | expired | cancelled
    remember: bool = False
    by: str | None = None


class ApprovalBroker:
    def __init__(self, bus: EventBus):
        self.bus = bus
        self._lock = threading.Lock()
        self._pending: dict[str, Approval] = {}

    def request(self, action_id: str, tool: str, args: dict, decision: Decision, ttl: int) -> Approval:
        now = time.time()
        ap = Approval(action_id, tool, args, decision, now, now + ttl)
        with self._lock:
            self._pending[action_id] = ap
        self.bus.publish("action.needs_approval", {
            "id": action_id, "tool": tool, "tier": decision.tier, "summary": decision.summary,
            "args": args, "resolved": decision.resolved, "reasons": decision.reasons,
            "grantable": decision.grantable, "min_source": decision.min_source, "expires_in": ttl})
        return ap

    def wait(self, ap: Approval) -> str:
        remaining = max(0.0, ap.expires - time.time())
        if not ap.event.wait(timeout=remaining) and ap.outcome is None:
            self._finish(ap, "expired", "system", False)
        return ap.outcome or "expired"

    def _finish(self, ap: Approval, outcome: str, by: str, remember: bool):
        with self._lock:
            if ap.outcome is not None:
                return
            ap.outcome, ap.by, ap.remember = outcome, by, remember
            self._pending.pop(ap.id, None)
        ap.event.set()
        self.bus.publish("action.approval_resolved", {"id": ap.id, "outcome": outcome, "by": by})

    def resolve(self, action_id: str, approve: bool, source: str, remember: bool = False) -> Approval:
        with self._lock:
            ap = self._pending.get(action_id)
        if ap is None:
            raise PolicyDenied("No such pending approval (it may have expired).")
        if approve and ap.decision.min_source == "ui" and source != "ui":
            raise PolicyDenied("This action can only be approved by clicking Approve in the app, not by voice.",
                               user_message="This action must be approved on screen.")
        self._finish(ap, "approved" if approve else "denied", source, bool(remember and ap.decision.grantable))
        return ap

    def pending(self) -> list[dict]:
        with self._lock:
            return [{"id": a.id, "tool": a.tool, "tier": a.decision.tier, "summary": a.decision.summary,
                     "args": a.args, "reasons": a.decision.reasons, "grantable": a.decision.grantable,
                     "expires_in": max(0, int(a.expires - time.time()))} for a in self._pending.values()]

    def cancel_all(self, reason: str = "cancelled"):
        with self._lock:
            aps = list(self._pending.values())
        for ap in aps:
            self._finish(ap, "cancelled", "system", False)
