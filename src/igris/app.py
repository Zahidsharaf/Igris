"""Composition root: builds every component once and owns the settings/permission change logic."""
from __future__ import annotations

import logging
import os
import re
import sys
import time
from pathlib import Path

from . import __version__
from .adapters import get_adapter
from .agent import Agent
from .audit import AuditLog
from .config import (PolicyConfig, Settings, get_paths, is_placeholder, load_dotenv, load_policy, load_settings,
                     save_policy, save_settings)
from .confirm import ApprovalBroker
from .errors import PolicyDenied
from .events import EventBus
from .executor import ExecutorClient
from .guards import Guard, GuardConfig, is_within, system_protected_dirs, canonical
from .llm.base import suggest_model
from .llm.fake import ScriptedProvider
from .llm.router import LLMRouter, build_provider, build_router
from .memory import MemoryStore
from .policy import PolicyEngine
from .reminders import Reminders
from .routines import RoutineStore, valid_routine
from .secrets import default_store, get_or_create_key
from .telemetry import Telemetry
from .usage import UsageTracker
from .tools.specs import TOOLS

log = logging.getLogger("igris.app")
_EXE = re.compile(r"^[A-Za-z0-9._\- ]{1,64}\.(exe|EXE)$")
_ALIAS = re.compile(r"^[a-z0-9 ._\-]{1,40}$")
_DOMAIN = re.compile(r"^([a-z0-9\-]+\.)+[a-z]{2,}$")


class App:
    def __init__(self, home: str | Path | None = None, *, adapter_name: str | None = None, inproc: bool = False,
                 allow_insecure_secrets: bool = False, scripted=None, load_env_file: Path | None = None,
                 demo: bool = False):
        self.demo = demo
        self.demo_dir = None
        if demo:                                                   # nothing real is touched in demo mode
            import tempfile
            from .demo import make_script, prepare_demo_files
            home = home or tempfile.mkdtemp(prefix="igris-demo-home-")
            adapter_name, inproc, allow_insecure_secrets = "fake", True, True
            self.demo_dir = prepare_demo_files()
            scripted = make_script(self.demo_dir)
        self.paths = get_paths(home).ensure()
        if load_env_file:
            load_dotenv(load_env_file)
        self.settings = load_settings(self.paths)
        self.policy_cfg = load_policy(self.paths)
        if not self.paths.config.exists():
            save_settings(self.paths, self.settings)
        if not self.paths.policy.exists():
            save_policy(self.paths, self.policy_cfg)
        self.bus = EventBus()
        self.secrets = default_store(self.paths.keys_file, allow_insecure_secrets)
        audit_key, k1 = get_or_create_key(self.secrets, "internal:audit_hmac", self.paths.keys_file)
        mem_key, k2 = get_or_create_key(self.secrets, "internal:memory_key", self.paths.keys_file)
        self.keys_insecure = not (k1 and k2)
        self.audit = AuditLog(self.paths.audit, audit_key)
        self.policy = PolicyEngine(self.policy_cfg, protected_extra=[str(self.paths.home)])
        self.adapter_name = adapter_name or ("windows" if os.name == "nt" else "dev")
        self.executor = ExecutorClient(self.adapter_name, self.policy.guard_config(), self.paths.trash, inproc=inproc,
                                       log_file=self.paths.logs / "executor.log")
        self.memory = MemoryStore(self.paths.memory_db, mem_key)
        self.reminders = Reminders(self.paths.reminders_db, self.bus)
        self.broker = ApprovalBroker(self.bus)
        self.routines = RoutineStore(self.paths.routines)
        self.telemetry = Telemetry()
        self.usage = UsageTracker(self.paths.data / "usage.db")
        self._scripted = scripted
        self.router = self._make_router()
        self.agent = Agent(settings=self.settings, policy=self.policy, executor=self.executor, router=self.router,
                           memory=self.memory, reminders=self.reminders, audit=self.audit, bus=self.bus,
                           broker=self.broker, routines=self.routines)
        self.server = None
        self.voice = None
        if demo:
            self.apply_permissions({"allowed_folders": [str(self.demo_dir)]})

    # ── lifecycle ───────────────────────────────────────────────────────────
    def start(self):
        self.executor.start()
        self.reminders.start()
        self.agent.start()
        self.audit.append("system", "start", {"version": __version__, "adapter": self.adapter_name,
                                              "python": sys.version.split()[0], "platform": sys.platform})

    def shutdown(self, reason: str = "requested"):
        log.info("shutting down (%s)", reason)
        try:
            self.audit.append("system", "stop", {"reason": reason})
        except Exception:
            pass
        self.broker.cancel_all("shutdown")
        if self.voice:
            self.voice.stop()
        self.agent.stop()
        if self.server:
            self.server.stop()
        self.reminders.stop()
        self.executor.stop()
        self.memory.close()
        self.usage.close()
        if self.demo:
            import shutil
            shutil.rmtree(self.demo_dir, ignore_errors=True)

    # ── providers ───────────────────────────────────────────────────────────
    def _make_router(self) -> LLMRouter:
        if self._scripted is not None:
            sp = ScriptedProvider(self._scripted)
            sp.metered = False
            return LLMRouter([sp], self.bus, usage=self.usage, limit_fn=lambda: self.settings.daily_token_limit)
        return build_router(self.settings, self.secrets, self.bus, usage=self.usage)

    def rebuild_router(self):
        self.router = self._make_router()
        self.agent.router = self.router
        self.bus.publish("providers.changed", {})

    def set_key(self, provider: str, key: str) -> str:
        if self.settings.provider(provider) is None:
            raise ValueError("Unknown provider.")
        backend = self.secrets.set(f"provider:{provider}", key.strip())
        self.audit.append("user", "key.saved", {"provider": provider, "backend": backend})
        self.rebuild_router()
        return backend

    def delete_key(self, provider: str):
        self.secrets.delete(f"provider:{provider}")
        self.audit.append("user", "key.deleted", {"provider": provider})
        self.rebuild_router()

    def key_status(self) -> dict:
        out = {}
        for p in self.settings.providers:
            b = self.secrets.where(f"provider:{p.id}")
            out[p.id] = {"saved": b is not None, "backend": b.name if b else None, "secure": bool(b and b.secure),
                         "needs_key": p.needs_key}
        return out

    def set_provider(self, pid: str, model: str | None = None, base_url: str | None = None):
        cfg = self.settings.provider(pid)
        if cfg is None:
            raise ValueError("Unknown provider.")
        if model is not None:
            if is_placeholder(model) or not re.fullmatch(r"[A-Za-z0-9._:\-/]{1,100}", model):
                raise ValueError("That is not a valid model name. Pick one from the list.")
            cfg.model = model
        if base_url is not None:
            if not re.fullmatch(r"https?://[A-Za-z0-9.\-:_/\[\]]{1,200}", base_url):
                raise ValueError("That is not a valid base URL.")
            if base_url.startswith("http://") and not re.match(r"http://(localhost|127\.0\.0\.1)(:\d+)?(/|$)", base_url):
                raise ValueError("Plain http:// is only allowed for localhost (for example Ollama).")
            cfg.base_url = base_url.rstrip("/")
        save_settings(self.paths, self.settings)
        self.audit.append("user", "provider.changed", {"provider": pid, "model": cfg.model, "base_url": cfg.base_url})
        self.rebuild_router()

    def set_provider_order(self, order: list[str]):
        known = {p.id for p in self.settings.providers}
        if not isinstance(order, list) or any(o not in known for o in order):
            raise ValueError("Unknown provider in the list.")
        self.settings.provider_order = list(dict.fromkeys(order))
        save_settings(self.paths, self.settings)
        self.audit.append("user", "provider.order", {"order": self.settings.provider_order})
        self.rebuild_router()

    def provider_instance(self, pid: str):
        cfg = self.settings.provider(pid)
        if cfg is None:
            raise ValueError("Unknown provider.")
        # Build WITHOUT requiring a model, so the model list can be fetched before one is chosen.
        from .llm.anthropic import AnthropicProvider
        from .llm.openai_compat import OpenAICompatProvider
        key = self.secrets.get(f"provider:{pid}") if cfg.needs_key else None
        if cfg.needs_key and not key:
            raise PolicyDenied("No API key saved for this provider yet.", user_message="Save an API key first.")
        cls = AnthropicProvider if cfg.kind == "anthropic" else OpenAICompatProvider
        return cls(cfg.id, cfg.base_url, cfg.model, key, cfg.timeout)

    def list_models(self, pid: str) -> dict:
        models = self.provider_instance(pid).list_models()
        return {"models": models, "suggested": suggest_model(models), "current": self.settings.provider(pid).model}

    # ── settings ────────────────────────────────────────────────────────────
    _SETTING_RULES = {
        "wake_word": (lambda v: isinstance(v, str) and re.fullmatch(r"[A-Za-z]{3,20}", v), lambda v: v.lower(), "3-20 letters"),
        "stt_model": (lambda v: v in ("tiny", "base", "small", "medium"), str, "tiny, base, small or medium"),
        "stt_language": (lambda v: isinstance(v, str) and re.fullmatch(r"[a-z]{2,3}", v), str, "a language code such as en"),
        "history_turns": (lambda v: isinstance(v, int) and not isinstance(v, bool) and 2 <= v <= 50, int, "2 to 50"),
        "max_steps": (lambda v: isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 12, int, "1 to 12"),
        "open_browser": (lambda v: isinstance(v, bool), bool, "true or false"),
        "log_level": (lambda v: v in ("DEBUG", "INFO", "WARNING", "ERROR"), str, "DEBUG, INFO, WARNING or ERROR"),
        "daily_token_limit": (lambda v: isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 50_000_000, int, "0 (off) to 50,000,000"),
        "theme": (lambda v: v in ("dark", "light", "auto"), str, "dark, light or auto"),
        "port": (lambda v: isinstance(v, int) and not isinstance(v, bool) and (v == 0 or 1024 <= v <= 65535), int, "0 (random) or 1024-65535"),
    }

    def settings_view(self) -> dict:
        s = self.settings
        return {k: getattr(s, k) for k in self._SETTING_RULES}

    def apply_settings(self, payload: dict) -> dict:
        if not isinstance(payload, dict) or not payload:
            raise ValueError("Expected an object of settings.")
        clean = {}
        for k, v in payload.items():
            rule = self._SETTING_RULES.get(k)
            if rule is None:
                raise ValueError(f"Unknown setting '{k}'.")
            ok, conv, hint = rule
            if not ok(v):
                raise ValueError(f"Invalid value for {k}: use {hint}.")
            clean[k] = conv(v)
        for k, v in clean.items():
            setattr(self.settings, k, v)
        save_settings(self.paths, self.settings)
        self.audit.append("user", "settings.changed", {"keys": sorted(clean)})
        self.bus.publish("settings.changed", {"keys": sorted(clean)})
        return self.settings_view()

    # ── your data ───────────────────────────────────────────────────────────
    def data_summary(self) -> dict:
        trash_items = trash_bytes = 0
        if self.paths.trash.exists():
            for d in self.paths.trash.iterdir():
                trash_items += 1
                for cur, _, files in os.walk(d):
                    trash_bytes += sum(os.path.getsize(os.path.join(cur, f)) for f in files if os.path.exists(os.path.join(cur, f)))
        return {"memory": self.memory.count(), "reminders": len(self.reminders.pending()), "audit": self.audit.count,
                "trash_items": trash_items, "trash_bytes": trash_bytes, "chat": len(self.agent.transcript),
                "usage_days": len(self.usage.history(3650)), "home": str(self.paths.home)}

    WIPE_TARGETS = ("chat", "memory", "reminders", "trash", "usage", "audit")

    def wipe(self, what: list, confirm: str) -> dict:
        if confirm != "WIPE":
            raise ValueError("Type WIPE (capital letters) to confirm.")
        if not isinstance(what, list) or not what or any(w not in self.WIPE_TARGETS for w in what):
            raise ValueError("Choose what to erase: " + ", ".join(self.WIPE_TARGETS) + ".")
        what = [w for w in self.WIPE_TARGETS if w in what]                 # fixed order; the audit log goes last
        done = {}
        if "chat" in what:
            done["chat"] = len(self.agent.transcript)
            self.agent.transcript.clear()
            self.agent.history.clear()
        if "memory" in what:
            done["memory"] = self.memory.wipe()
        if "reminders" in what:
            done["reminders"] = self.reminders.wipe()
        if "trash" in what:
            r = self.executor.call("empty_trash", {})
            if not r.ok:
                raise ValueError("The trash could not be emptied: " + r.spoken)
            done["trash"] = r.data.get("items", 0)
        if "usage" in what:
            self.usage.wipe()
            done["usage"] = True
        self.audit.append("user", "data.wiped", {"what": what})
        if "audit" in what:
            self.audit.reset()
            self.audit.append("system", "audit.reset", {"by": "user", "also_erased": [w for w in what if w != "audit"]})
            done["audit"] = True
        self.bus.publish("data.wiped", {"what": what})
        return {"erased": done, "summary": self.data_summary()}

    # ── voice ───────────────────────────────────────────────────────────────
    def set_voice(self, enabled: bool) -> dict:
        from .audio import availability
        if enabled:
            av = availability(self)
            if not av["available"]:
                why = "; ".join(f"{m['package']} ({m['why']})" for m in av["missing"]) or "no microphone found"
                raise ValueError(f"Voice is not available: {why}. {av['install']}".strip())
            if self.voice is None:
                from .audio.service import VoiceService
                from .audio.stt import WhisperSTT
                from .audio.tts import SapiTTS
                self.voice = VoiceService(self.agent, self.bus, WhisperSTT(self.settings.stt_model, self.settings.stt_language),
                                          SapiTTS(), self.settings.wake_word, self.settings.stt_language)
            try:
                self.voice.start()
            except RuntimeError as e:
                raise ValueError(str(e))
        elif self.voice:
            self.voice.stop()
        self.audit.append("user", "voice", {"enabled": enabled})
        return availability(self)

    # ── permissions ─────────────────────────────────────────────────────────
    def _check_folder(self, raw: str) -> str:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("Folder path is empty.")
        p = os.path.expanduser(raw.strip())
        if not os.path.isabs(p):
            raise ValueError(f"Use a full path (starting with a drive letter): {raw}")
        if not os.path.isdir(p):
            raise ValueError(f"Folder does not exist: {raw}")
        c = canonical(p)
        home = canonical(str(Path.home()))
        if Path(c).parent == Path(c) or c.rstrip("\\/") == home.rstrip("\\/"):
            raise ValueError(f"'{raw}' is too broad (a drive root or your whole user folder). Choose a specific folder.")
        if is_within(p, system_protected_dirs() + [str(self.paths.home)]):
            raise ValueError(f"'{raw}' is a protected location and cannot be allowed.")
        if is_within(str(self.paths.home), [p]):
            raise ValueError(f"'{raw}' contains Igris' own data folder; choose a folder that does not.")
        return os.path.realpath(p)

    def apply_permissions(self, payload: dict) -> PolicyConfig:
        if not isinstance(payload, dict):
            raise ValueError("Expected an object.")
        cfg = PolicyConfig.from_dict(self.policy.cfg.to_dict())
        changed = []
        for key, val in payload.items():
            if key in ("allowed_folders", "script_dirs"):
                if not isinstance(val, list) or len(val) > 30:
                    raise ValueError(f"{key} must be a list of at most 30 folders.")
                setattr(cfg, key, [self._check_folder(v) for v in val])
            elif key == "apps":
                if not isinstance(val, dict) or len(val) > 100:
                    raise ValueError("apps must be an object of name -> program.exe")
                clean = {}
                for a, exe in val.items():
                    if not _ALIAS.match(str(a).lower()) or not isinstance(exe, str) or not _EXE.match(exe):
                        raise ValueError(f"Invalid app entry '{a}': use a short name and a program file name such as chrome.exe (no paths).")
                    clean[str(a).lower()] = exe
                cfg.apps = clean
            elif key == "sites":
                if not isinstance(val, dict) or len(val) > 100:
                    raise ValueError("sites must be an object of name -> https URL")
                g = Guard(GuardConfig())
                clean = {}
                for a, url in val.items():
                    if not _ALIAS.match(str(a).lower()):
                        raise ValueError(f"Invalid site name '{a}'.")
                    try:
                        clean[str(a).lower()] = g.url(url)
                    except PolicyDenied as e:
                        raise ValueError(f"Site '{a}': {e.user_message}")
                cfg.sites = clean
            elif key == "allowed_domains":
                if not isinstance(val, list) or any(not _DOMAIN.match(str(d).lower()) for d in val):
                    raise ValueError("allowed_domains must be a list of domain names like example.com")
                cfg.allowed_domains = [d.lower() for d in val]
            elif key == "sensitive_globs":
                if not isinstance(val, list) or len(val) > 60 or any(
                        not isinstance(g, str) or not re.fullmatch(r"[A-Za-z0-9*?._\-\[\] ]{1,60}", g) for g in val):
                    raise ValueError("sensitive_globs must be a list of file-name patterns such as *.kdbx (no folders).")
                cfg.sensitive_globs = list(val)
            elif key == "disabled_tools":
                if not isinstance(val, list) or any(t not in TOOLS for t in val):
                    raise ValueError("Unknown tool name in disabled_tools.")
                cfg.disabled_tools = list(dict.fromkeys(val))
            elif key == "tier_overrides":
                if not isinstance(val, dict) or any(t not in TOOLS or not isinstance(v, int) or not 0 <= v <= 3 for t, v in val.items()):
                    raise ValueError("tier_overrides must map known tools to 0-3.")
                cfg.tier_overrides = dict(val)
            elif key == "input_injection":
                if not isinstance(val, bool):
                    raise ValueError("input_injection must be true or false.")
                cfg.input_injection = val
            elif key in ("confirm_ttl", "grant_minutes"):
                if not isinstance(val, int) or isinstance(val, bool):
                    raise ValueError(f"{key} must be a whole number.")
                setattr(cfg, key, val)
            else:
                raise ValueError(f"Unknown permission setting '{key}'.")
            changed.append(key)
        cfg.sanitize()
        save_policy(self.paths, cfg)
        self.policy.reload(cfg)
        res = self.executor.reconfigure(self.policy.guard_config())
        if isinstance(res, dict) and res.get("ok") is False:
            raise ValueError("The executor rejected the new permissions.")
        self.audit.append("user", "permissions.changed", {"keys": changed,
                                                           "input_injection": cfg.input_injection,
                                                           "allowed_folders": len(cfg.allowed_folders)})
        self.bus.publish("permissions.changed", {"keys": changed})
        return cfg

    def save_routines(self, data: dict):
        if not isinstance(data, dict) or len(data) > 50:
            raise ValueError("Expected an object of routines.")
        for name, r in data.items():
            if not re.fullmatch(r"[A-Za-z0-9_\- ]{1,40}", str(name)):
                raise ValueError(f"Invalid routine name '{name}'.")
            why = valid_routine(r)
            if why:
                raise ValueError(f"Routine '{name}': {why}")
        self.routines.save(data)
        self.audit.append("user", "routines.saved", {"count": len(data)})
