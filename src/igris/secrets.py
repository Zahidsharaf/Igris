"""
Secret storage. API keys live in the OS credential store (Windows Credential Manager via `keyring`),
never in config files. A plain-file backend exists for development and is flagged INSECURE in Doctor.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import secrets as _rand
from pathlib import Path

from .config import is_placeholder
from .errors import SecretStoreUnavailable
from .util import atomic_write

log = logging.getLogger("igris.secrets")

ENV_NAMES = {"gemini": "GEMINI_API_KEY", "anthropic": "ANTHROPIC_API_KEY",
             "openai": "OPENAI_API_KEY", "groq": "GROQ_API_KEY"}


class Backend:
    name = "base"
    secure = False
    writable = True

    def get(self, name: str): ...
    def set(self, name: str, value: str): ...
    def delete(self, name: str): ...


class MemoryBackend(Backend):
    name, secure = "memory", True

    def __init__(self):
        self._d: dict = {}

    def get(self, name): return self._d.get(name)
    def set(self, name, value): self._d[name] = value
    def delete(self, name): self._d.pop(name, None)


class KeyringBackend(Backend):
    name, secure = "keyring", True
    SERVICE = "igris"

    def __init__(self):
        self._kr = None
        try:
            import keyring
            from keyring.backends import fail
            if not isinstance(keyring.get_keyring(), fail.Keyring):
                self._kr = keyring
        except Exception:
            self._kr = None

    @property
    def available(self) -> bool:
        return self._kr is not None

    def get(self, name):
        try:
            return self._kr.get_password(self.SERVICE, name) if self._kr else None
        except Exception as e:
            log.warning("keyring read failed: %s", e)
            return None

    def set(self, name, value):
        if not self._kr:
            raise SecretStoreUnavailable("keyring is not installed or has no backend")
        self._kr.set_password(self.SERVICE, name, value)

    def delete(self, name):
        try:
            if self._kr:
                self._kr.delete_password(self.SERVICE, name)
        except Exception:
            pass


class EnvBackend(Backend):
    """Read-only. Environment variables are plaintext; Doctor warns when a key is only found here."""
    name, secure, writable = "environment", False, False

    def get(self, name):
        if name.startswith("provider:"):
            var = ENV_NAMES.get(name.split(":", 1)[1])
            return os.environ.get(var) if var else None
        return None


class FileBackend(Backend):
    name, secure = "file", False

    def __init__(self, path: Path):
        self.path = Path(path)

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def get(self, name): return self._load().get(name)

    def set(self, name, value):
        d = self._load()
        d[name] = value
        atomic_write(self.path, json.dumps(d), 0o600)

    def delete(self, name):
        d = self._load()
        if d.pop(name, None) is not None:
            atomic_write(self.path, json.dumps(d), 0o600)


class SecretStore:
    def __init__(self, backends: list[Backend], allow_insecure_write: bool = False):
        self.backends = backends
        self.allow_insecure_write = allow_insecure_write

    def get(self, name: str, *, raw: bool = False) -> str | None:
        """raw=True skips the placeholder check (used for internal random keys)."""
        for b in self.backends:
            v = b.get(name)
            if v and (raw or not is_placeholder(v)):
                return v
        return None

    def where(self, name: str, *, raw: bool = False) -> Backend | None:
        for b in self.backends:
            v = b.get(name)
            if v and (raw or not is_placeholder(v)):
                return b
        return None

    def set(self, name: str, value: str, *, raw: bool = False) -> str:
        if not raw and is_placeholder(value):
            raise ValueError("That looks like placeholder text, not a real value.")
        for b in self.backends:
            if b.writable and (b.secure or self.allow_insecure_write):
                b.set(name, value)
                return b.name
        raise SecretStoreUnavailable(
            "No secure secret store is available. Install it with: python -m pip install keyring "
            "(Windows uses Credential Manager).")

    def delete(self, name: str) -> None:
        for b in self.backends:
            if b.writable:
                b.delete(name)

    def describe(self) -> list[dict]:
        return [{"name": b.name, "secure": b.secure, "writable": b.writable} for b in self.backends]

    @property
    def has_secure_backend(self) -> bool:
        return any(b.secure and b.writable for b in self.backends)


def default_store(keys_file: Path, allow_insecure: bool = False) -> SecretStore:
    backends: list[Backend] = []
    kr = KeyringBackend()
    if kr.available:
        backends.append(kr)
    backends.append(EnvBackend())
    if allow_insecure:
        backends.append(FileBackend(keys_file))
    return SecretStore(backends, allow_insecure_write=allow_insecure)


def get_or_create_key(store: SecretStore, name: str, fallback_file: Path) -> tuple[bytes, bool]:
    """
    32-byte internal key (memory encryption, audit HMAC). Returns (key, secure).
    Prefers the secure store; otherwise a 0600 file that Doctor reports as INSECURE.
    """
    v = store.get(name, raw=True)
    if v:
        return base64.urlsafe_b64decode(v.encode()), store.where(name, raw=True).secure
    fb = FileBackend(fallback_file)
    v = fb.get(name)
    if v:
        return base64.urlsafe_b64decode(v.encode()), False
    key = _rand.token_bytes(32)
    enc = base64.urlsafe_b64encode(key).decode()
    try:
        store.set(name, enc, raw=True)
        return key, True
    except SecretStoreUnavailable:
        fb.set(name, enc)
        log.warning("Internal key %r stored in a plain file (no secure store available)", name)
        return key, False
