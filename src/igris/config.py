"""Settings, policy file and paths. Nothing here ever holds an API key."""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .guards import DEFAULT_SENSITIVE
from .util import atomic_write

log = logging.getLogger("igris.config")

_PLACEHOLDER = re.compile(
    r"(?i)^\s*$|^(your[_\- ]|paste|replace|changeme|change[_\- ]me|insert|enter[_\- ]|todo|xxx+|<.*>|\.\.\.)|"
    r"(your[_\- ]?(api[_\- ]?)?key[_\- ]?here|paste[_a-z\- ]*here|replace[_\- ]?me|example[_\- ]?key)")


def is_placeholder(value: str | None) -> bool:
    """True for empty values and template text such as 'PASTE_MODEL_NAME_FROM_PROVIDER_DOCS'."""
    return value is None or bool(_PLACEHOLDER.search(str(value)))


# ── Paths ────────────────────────────────────────────────────────────────────
@dataclass
class Paths:
    home: Path
    config: Path
    policy: Path
    routines: Path
    data: Path
    logs: Path
    trash: Path
    audit: Path
    memory_db: Path
    reminders_db: Path
    keys_file: Path
    lock: Path

    def ensure(self) -> "Paths":
        for d in (self.home, self.data, self.logs, self.trash):
            d.mkdir(parents=True, exist_ok=True)
        return self


def get_paths(home: str | Path | None = None) -> Paths:
    if home is None:
        home = os.environ.get("IGRIS_HOME")
    if home is None:
        if os.name == "nt":
            base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
            home = base / "Igris"
        else:
            base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
            home = base / "igris"
    h = Path(home)
    d = h / "data"
    return Paths(home=h, config=h / "config.json", policy=h / "policy.json", routines=h / "routines.json",
                 data=d, logs=h / "logs", trash=d / "trash", audit=d / "audit.jsonl",
                 memory_db=d / "memory.db", reminders_db=d / "reminders.db", keys_file=d / ".keys.json", lock=h / "igris.lock")


def load_dotenv(path: Path) -> list[str]:
    """Development convenience only. Returns the NAMES it set. Placeholders are ignored."""
    loaded: list[str] = []
    p = Path(path)
    if not p.is_file():
        return loaded
    for raw in p.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and not is_placeholder(v) and k not in os.environ:
            os.environ[k] = v
            loaded.append(k)
    return loaded


# ── Settings ─────────────────────────────────────────────────────────────────
@dataclass
class ProviderConfig:
    id: str
    kind: str                    # openai_compat | anthropic
    base_url: str = ""
    model: str = ""              # intentionally empty by default: pick from the live model list
    timeout: float = 30.0
    needs_key: bool = True


def default_providers() -> list[ProviderConfig]:
    return [
        ProviderConfig("gemini", "openai_compat", "https://generativelanguage.googleapis.com/v1beta/openai"),
        ProviderConfig("anthropic", "anthropic", "https://api.anthropic.com"),
        ProviderConfig("openai", "openai_compat", "https://api.openai.com/v1"),
        ProviderConfig("ollama", "openai_compat", "http://localhost:11434/v1", timeout=120.0, needs_key=False),
    ]


@dataclass
class Settings:
    host: str = "127.0.0.1"
    port: int = 0                                    # 0 = random free port
    providers: list[ProviderConfig] = field(default_factory=default_providers)
    provider_order: list[str] = field(default_factory=lambda: ["gemini", "ollama"])
    persona: str = "igris"
    wake_word: str = "arise"
    voice_enabled: bool = False
    stt_model: str = "base"
    stt_language: str = "en"
    history_turns: int = 12
    max_steps: int = 6
    log_level: str = "INFO"
    open_browser: bool = True
    daily_token_limit: int = 0                       # 0 = unlimited; counts remote providers only
    theme: str = "auto"                              # dark | light | auto

    def provider(self, pid: str) -> ProviderConfig | None:
        return next((p for p in self.providers if p.id == pid), None)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Settings":
        s = cls()
        known = {f.name for f in fields(cls)}
        for k, v in (d or {}).items():
            if k not in known:
                log.warning("Ignoring unknown setting %r", k)
                continue
            if k == "providers" and isinstance(v, list):
                provs = []
                pk = {f.name for f in fields(ProviderConfig)}
                for item in v:
                    if isinstance(item, dict) and item.get("id") and item.get("kind") in ("openai_compat", "anthropic"):
                        provs.append(ProviderConfig(**{a: b for a, b in item.items() if a in pk}))
                if provs:
                    s.providers = provs
            elif k == "host":
                s.host = "127.0.0.1"            # loopback only, regardless of what the file says
            else:
                setattr(s, k, v)
        return s


def load_settings(paths: Paths) -> Settings:
    try:
        return Settings.from_dict(json.loads(paths.config.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return Settings()
    except Exception as e:
        log.error("config.json unreadable (%s); using defaults", e)
        return Settings()


def save_settings(paths: Paths, s: Settings) -> None:
    atomic_write(paths.config, json.dumps(s.to_dict(), indent=2))


# ── Policy file ──────────────────────────────────────────────────────────────
DEFAULT_APPS = {
    "chrome": "chrome.exe", "firefox": "firefox.exe", "edge": "msedge.exe", "notepad": "notepad.exe",
    "calculator": "calc.exe", "explorer": "explorer.exe", "spotify": "Spotify.exe", "discord": "Discord.exe",
    "word": "WINWORD.EXE", "excel": "EXCEL.EXE", "powerpoint": "POWERPNT.EXE", "vlc": "vlc.exe",
    "vscode": "Code.exe", "vs code": "Code.exe", "task manager": "taskmgr.exe", "whatsapp": "WhatsApp.exe",
    "steam": "steam.exe", "terminal": "wt.exe",
}
DEFAULT_SITES = {
    "youtube": "https://www.youtube.com", "google": "https://www.google.com",
    "claude": "https://claude.ai", "wikipedia": "https://www.wikipedia.org",
    "github": "https://github.com", "tradingview": "https://www.tradingview.com",
}


def _default_folders() -> list[str]:
    h = Path.home()
    return [str(h / n) for n in ("Documents", "Downloads", "Desktop", "Pictures", "Videos", "Music")]


@dataclass
class PolicyConfig:
    allowed_folders: list[str] = field(default_factory=_default_folders)
    script_dirs: list[str] = field(default_factory=lambda: [str(Path.home() / "scripts")])
    apps: dict = field(default_factory=lambda: dict(DEFAULT_APPS))
    sites: dict = field(default_factory=lambda: dict(DEFAULT_SITES))
    allowed_domains: list[str] = field(default_factory=list)       # empty = any public https host
    sensitive_globs: list[str] = field(default_factory=lambda: list(DEFAULT_SENSITIVE))
    disabled_tools: list[str] = field(default_factory=list)
    tier_overrides: dict = field(default_factory=dict)             # may only RAISE a tool's tier
    input_injection: bool = False                                  # keyboard/mouse tools off by default
    confirm_ttl: int = 120                                         # seconds an approval request stays open
    grant_minutes: int = 30                                        # "remember for N minutes" (T2 only)
    rate_per_min: int = 30
    global_per_min: int = 60
    tool_rate: dict = field(default_factory=lambda: {
        "delete_path": 5, "shutdown": 2, "restart": 2, "kill_process": 5, "run_script": 5,
        "type_text": 10, "press_keys": 10, "click": 20})

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "PolicyConfig":
        p = cls()
        known = {f.name for f in fields(cls)}
        for k, v in (d or {}).items():
            if k in known:
                setattr(p, k, v)
        p.sanitize()
        return p

    def sanitize(self) -> None:
        """Coerce to safe types and bounds; never raises."""
        def strs(x): return [str(i) for i in x] if isinstance(x, list) else []
        def smap(x): return {str(k).lower().strip(): str(v) for k, v in x.items()} if isinstance(x, dict) else {}
        self.allowed_folders = strs(self.allowed_folders)
        self.script_dirs = strs(self.script_dirs)
        self.allowed_domains = [d.lower().strip() for d in strs(self.allowed_domains)]
        self.disabled_tools = strs(self.disabled_tools)
        self.sensitive_globs = [g for g in strs(self.sensitive_globs) if 0 < len(g) <= 60 and "/" not in g and "\\" not in g]
        self.apps, self.sites = smap(self.apps), smap(self.sites)
        self.tier_overrides = {str(k): int(v) for k, v in (self.tier_overrides or {}).items()
                               if isinstance(v, int) and 0 <= v <= 4}
        self.tool_rate = {str(k): int(v) for k, v in (self.tool_rate or {}).items() if isinstance(v, int) and v > 0}
        self.input_injection = bool(self.input_injection)
        self.confirm_ttl = max(10, min(600, int(self.confirm_ttl)))
        self.grant_minutes = max(1, min(60, int(self.grant_minutes)))
        self.rate_per_min = max(1, min(600, int(self.rate_per_min)))
        self.global_per_min = max(1, min(1200, int(self.global_per_min)))


def load_policy(paths: Paths) -> PolicyConfig:
    try:
        return PolicyConfig.from_dict(json.loads(paths.policy.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return PolicyConfig()
    except Exception as e:
        log.error("policy.json unreadable (%s); using SAFE defaults", e)
        return PolicyConfig()


def save_policy(paths: Paths, p: PolicyConfig) -> None:
    atomic_write(paths.policy, json.dumps(p.to_dict(), indent=2))
