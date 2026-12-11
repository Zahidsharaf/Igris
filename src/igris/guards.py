"""
Argument guards shared by the core (policy engine) and the executor process.
The same code runs in both places: the core uses it to explain/deny early, the executor uses it
to ENFORCE, so a bug or compromise in one side does not silently remove the check.
"""
from __future__ import annotations

import fnmatch
import ipaddress
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from .errors import PolicyDenied

_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
_BAD_CHARS = re.compile(r'[*?"<>|\x00-\x1f]')
_PROC_NAME = re.compile(r"^[A-Za-z0-9._ \-]{1,64}$")

PROTECTED_PROCESSES = {
    "system", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe", "lsass.exe",
    "svchost.exe", "dwm.exe", "explorer.exe", "fontdrvhost.exe", "python.exe", "pythonw.exe", "py.exe",
    "msmpeng.exe", "securityhealthservice.exe", "igris.exe",
}
BLOCKED_HOTKEYS = {frozenset(k) for k in (
    ("win", "r"), ("win", "x"), ("alt", "f4"), ("ctrl", "alt", "delete"), ("ctrl", "alt", "del"),
    ("ctrl", "shift", "esc"), ("win", "l"), ("win", "e", "r"))}
# Files that usually hold secrets. Reading them is refused even inside an allowed folder, so a request (or an
# injected instruction) cannot pull credentials into a prompt that goes to a cloud model.
DEFAULT_SENSITIVE = (
    "*.kdbx", "*.pem", "*.key", "*.pfx", "*.p12", "*.ppk", "*.keystore", "*.jks", "id_rsa*", "id_ed25519*",
    "id_ecdsa*", "id_dsa*", ".env", ".env.*", "*.env", "credentials", "credentials.*", "secrets.*", "*password*",
    "*passwd*", "wallet.dat", "*.ovpn", "*.gpg", "*.token", "token.*", ".netrc", ".pgpass")
BLOCKED_HOSTS = ("localhost",)
BLOCKED_SUFFIXES = (".local", ".internal", ".lan", ".localdomain", ".home.arpa")


def deny(msg: str):
    raise PolicyDenied(msg, user_message=msg)


def check_path_syntax(raw) -> str:
    """Strict, platform-independent syntax rules (Windows aliasing tricks are rejected everywhere)."""
    if not isinstance(raw, str) or not raw.strip():
        deny("Empty path.")
    p = raw.strip()
    if len(p) > 1000:
        deny("Path is too long.")
    if _BAD_CHARS.search(p):
        deny("Path contains illegal characters.")
    if p.replace("/", "\\").startswith("\\\\"):
        deny("Network, UNC and device paths are not allowed.")
    rest = p[2:] if re.match(r"^[A-Za-z]:", p) else p
    if ":" in rest:
        deny("Colons (alternate data streams) are not allowed in paths.")
    for part in re.split(r"[\\/]+", p):
        if not part or part == ".":
            continue
        if part == "..":
            deny("Path traversal ('..') is not allowed.")
        if part[-1] in " .":
            deny("Path components may not end with a space or dot.")
        if part.split(".")[0].strip().lower() in _RESERVED:
            deny("Reserved device names are not allowed in paths.")
    return p


def resolved_path(path: str) -> str:
    """Case-preserving real path (symlinks/junctions resolved). Used for OPERATIONS."""
    return os.path.realpath(os.path.expanduser(path))


def canonical(path: str) -> str:
    """Normalised form used only for COMPARISONS (lower-cased on Windows)."""
    return os.path.normcase(resolved_path(path))


def is_within(path: str, roots, allow_equal: bool = True) -> bool:
    p = canonical(path)
    for r in roots:
        if not r:
            continue
        rp = canonical(r).rstrip("\\/")
        if p.rstrip("\\/") == rp:
            if allow_equal:
                return True
            continue
        if p.startswith(rp + os.sep):
            return True
    return False


def system_protected_dirs() -> list[str]:
    out = []
    for var, default in (("SystemRoot", "C:\\Windows"), ("ProgramFiles", "C:\\Program Files"),
                         ("ProgramFiles(x86)", "C:\\Program Files (x86)"), ("ProgramData", "C:\\ProgramData")):
        v = os.environ.get(var) or (default if os.name == "nt" else None)
        if v:
            out.append(v)
    h = Path.home()
    out += [str(h / n) for n in (".ssh", ".aws", ".gnupg", ".kube", ".docker")]
    if os.name == "nt":
        out.append(str(h / "AppData"))
    return out


@dataclass
class GuardConfig:
    allowed_folders: list = field(default_factory=list)
    script_dirs: list = field(default_factory=list)
    apps: dict = field(default_factory=dict)
    sites: dict = field(default_factory=dict)
    allowed_domains: list = field(default_factory=list)
    protected_extra: list = field(default_factory=list)       # Igris' own home/data, always off limits
    sensitive_globs: list = field(default_factory=lambda: list(DEFAULT_SENSITIVE))
    input_injection: bool = False

    def to_dict(self) -> dict:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d: dict) -> "GuardConfig":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


class Guard:
    def __init__(self, cfg: GuardConfig):
        self.cfg = cfg
        self._protected = system_protected_dirs() + list(cfg.protected_extra)

    # ── paths ──────────────────────────────────────────────────────────────
    def _check_allowed(self, p: str, allow_equal=True) -> str:
        if not self.cfg.allowed_folders:
            deny("No folders are allowed yet. Add one in Permissions.")
        if is_within(p, self._protected):
            deny("That location is protected and can never be touched.")
        if not is_within(p, self.cfg.allowed_folders, allow_equal=allow_equal):
            deny("That path is outside the folders you allowed.")
        return resolved_path(p)

    def path(self, raw, *, allow_equal=True) -> str:
        return self._check_allowed(check_path_syntax(raw), allow_equal)

    def read_path(self, raw) -> str:
        """An allowed path that is also not a credentials-style file."""
        p = self.path(raw)
        base = os.path.basename(p.rstrip("\\/")).lower()
        for pat in self.cfg.sensitive_globs:
            if fnmatch.fnmatchcase(base, str(pat).lower()):
                deny(f"'{os.path.basename(p)}' looks like it holds secrets or credentials (matches '{pat}'), so reading "
                     "it is blocked. Change the list in Permissions if you are sure.")
        return p

    def new_path(self, raw) -> str:
        p = check_path_syntax(raw)
        parent = os.path.dirname(os.path.abspath(os.path.expanduser(p)))
        self._check_allowed(parent)
        return self._check_allowed(p, allow_equal=False)

    def script(self, raw) -> str:
        p = check_path_syntax(raw)
        if not p.lower().endswith(".py"):
            deny("Only .py scripts can be run.")
        if is_within(p, self._protected):
            deny("That location is protected.")
        if not self.cfg.script_dirs or not is_within(p, self.cfg.script_dirs, allow_equal=False):
            deny("That script is outside the script folders you allowed.")
        return resolved_path(p)

    # ── apps / sites / urls / processes ────────────────────────────────────
    def app(self, name) -> str:
        if not isinstance(name, str):
            deny("Invalid application name.")
        key = name.strip().lower()
        apps = {k.lower(): v for k, v in self.cfg.apps.items()}
        if key in apps:
            return apps[key]
        if key in {v.lower() for v in apps.values()}:
            return next(v for v in apps.values() if v.lower() == key)
        deny(f"'{name}' is not in the application allowlist. Add it in Permissions.")

    def site(self, name) -> str:
        key = str(name).strip().lower()
        sites = {k.lower(): v for k, v in self.cfg.sites.items()}
        if key not in sites:
            deny(f"'{name}' is not in the site list. Say the full https address or add it in Permissions.")
        return self.url(sites[key])

    def url(self, raw) -> str:
        if not isinstance(raw, str) or not raw.strip():
            deny("Empty URL.")
        u = raw.strip()
        if len(u) > 2000:
            deny("URL is too long.")
        parsed = urlparse(u)
        if parsed.scheme.lower() != "https":
            deny("Only https:// addresses are allowed.")
        if parsed.username or parsed.password or "@" in (parsed.netloc or ""):
            deny("URLs with embedded credentials are blocked.")
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            deny("URL has no host.")
        try:
            port = parsed.port
        except ValueError:
            deny("URL has an invalid port.")
        if port not in (None, 443):
            deny("Non-standard ports are blocked.")
        if host in BLOCKED_HOSTS or host.endswith(BLOCKED_SUFFIXES) or "." not in host:
            deny("Local/internal hosts are blocked.")
        try:
            ipaddress.ip_address(host)
            deny("Raw IP addresses are blocked; use a domain name.")
        except ValueError:
            pass
        doms = [d for d in self.cfg.allowed_domains if d]
        if doms and not any(host == d or host.endswith("." + d) for d in doms):
            deny("That website is not in your allowed domains.")
        return parsed.geturl()

    def process(self, name) -> str:
        if not isinstance(name, str) or not _PROC_NAME.match(name.strip()):
            deny("Invalid process name.")
        n = name.strip()
        low = n.lower()
        full = low if "." in low else low + ".exe"
        own = Path(sys.executable).name.lower()
        if low in PROTECTED_PROCESSES or full in PROTECTED_PROCESSES or low == own or full == own:
            deny(f"'{n}' is a protected process.")
        return n

    def hotkey(self, keys) -> list:
        if not isinstance(keys, (list, tuple)) or not 1 <= len(keys) <= 4:
            deny("Invalid key combination.")
        norm = [str(k).strip().lower() for k in keys]
        if any(not re.fullmatch(r"[a-z0-9_+\-]{1,20}", k) for k in norm):
            deny("Invalid key name.")
        if frozenset(norm) in BLOCKED_HOTKEYS:
            deny("That key combination is blocked for safety.")
        return norm

    def input_allowed(self) -> bool:
        return bool(self.cfg.input_injection)


def resolve_args(spec, args: dict, guard: Guard) -> dict:
    """Apply per-argument guards declared in the tool schema. Returns {arg: resolved_value}."""
    resolved: dict = {}
    for name, f in spec.schema.fields.items():
        if name not in args:
            continue
        v = args[name]
        k = f.argkind
        if k == "path":
            resolved[name] = guard.path(v)
        elif k == "read_path":
            resolved[name] = guard.read_path(v)
        elif k == "path_new":
            resolved[name] = guard.new_path(v)
        elif k == "script":
            resolved[name] = guard.script(v)
        elif k == "app":
            resolved[name] = guard.app(v)
        elif k == "site":
            resolved[name] = guard.site(v)
        elif k == "url":
            resolved[name] = guard.url(v)
        elif k == "process":
            resolved[name] = guard.process(v)
    return resolved
