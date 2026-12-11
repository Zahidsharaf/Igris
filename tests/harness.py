"""Builds a complete in-process Igris (fake OS adapter, scripted model) for tests and demos."""
import os, tempfile, threading, time
from pathlib import Path

from igris.adapters.fake import FakeAdapter
from igris.agent import Agent
from igris.audit import AuditLog
from igris.confirm import ApprovalBroker
from igris.config import PolicyConfig, Settings, get_paths
from igris.events import EventBus
from igris.executor import ExecutorClient
from igris.llm.base import LLMResponse, ToolCall
from igris.llm.fake import ScriptedProvider
from igris.llm.router import LLMRouter
from igris.memory import MemoryStore
from igris.policy import PolicyEngine
from igris.reminders import Reminders
from igris.routines import RoutineStore


def tc(name, args=None, cid=None):
    return ToolCall(cid or f"call_{name}", name, args or {})


def seq(*responses):
    """A scripted model: returns the given responses in order, then plain text."""
    items = list(responses)
    def script(system, messages, tools):
        r = items.pop(0) if items else LLMResponse("(end of script)", [])
        if isinstance(r, Exception):
            raise r
        if isinstance(r, str):
            return LLMResponse(r, [])
        if isinstance(r, ToolCall):
            return LLMResponse("", [r])
        if isinstance(r, list):
            return LLMResponse("", r)
        return r
    return script


class AutoApprover:
    """Plays the human at the UI: resolves approval requests as they appear."""
    def __init__(self, bus, broker, approve=True, source="ui", remember=False, delay=0.0):
        self.bus, self.broker, self.approve, self.source, self.remember, self.delay = bus, broker, approve, source, remember, delay
        self.seen = []
        self.sub = bus.subscribe()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while not self.sub.closed:
            ev = self.sub.get(0.2)
            if ev and ev["type"] == "action.needs_approval":
                self.seen.append(ev["data"])
                time.sleep(self.delay)
                try:
                    self.broker.resolve(ev["data"]["id"], self.approve, self.source, self.remember)
                except Exception:
                    pass

    def close(self): self.sub.close()


class Rig:
    def __init__(self, script=None, input_injection=False, provider=True, folders=None):
        self.tmp = tempfile.TemporaryDirectory(); root = Path(self.tmp.name)
        self.paths = get_paths(root / "home").ensure()
        self.docs = root / "Documents"; self.docs.mkdir()
        (root / "scripts").mkdir()
        self.clock = [1_000_000.0]
        self.bus = EventBus()
        self.cfg = PolicyConfig(allowed_folders=folders or [str(self.docs)], script_dirs=[str(root / "scripts")],
                                input_injection=input_injection)
        self.policy = PolicyEngine(self.cfg, protected_extra=[str(self.paths.home)])
        self.fa_name = "fake"
        self.executor = ExecutorClient("fake", self.policy.guard_config(), self.paths.trash, inproc=True)
        self.executor.start()
        self.adapter = self.executor._core.adapter                  # the FakeAdapter, shared in-process
        self.provider = ScriptedProvider(script or seq()) if provider else None
        self.router = LLMRouter([self.provider] if provider else [], self.bus)
        self.audit = AuditLog(self.paths.audit, key=b"k" * 32)
        self.memory = MemoryStore(self.paths.memory_db, os.urandom(32))
        self.reminders = Reminders(self.paths.reminders_db, self.bus, clock=lambda: self.clock[0])
        self.broker = ApprovalBroker(self.bus)
        self.settings = Settings()
        self.agent = Agent(settings=self.settings, policy=self.policy, executor=self.executor, router=self.router,
                           memory=self.memory, reminders=self.reminders, audit=self.audit, bus=self.bus,
                           broker=self.broker, routines=RoutineStore(self.paths.routines))

    def approver(self, **kw): return AutoApprover(self.bus, self.broker, **kw)

    def say(self, text, source="ui"): return self.agent.handle(text, source)

    def events(self, type_): return [e["data"] for e in self.bus.history() if e["type"] == type_]

    def close(self):
        self.executor.stop(); self.memory.close(); self.reminders.stop(); self.tmp.cleanup()
