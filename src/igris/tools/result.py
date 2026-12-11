from __future__ import annotations

from dataclasses import dataclass, field, asdict


@dataclass
class ExecResult:
    ok: bool
    status: str                      # verified | unverified | failed
    spoken: str
    data: dict = field(default_factory=dict)
    error: str | None = None
    undo: dict | None = None         # token the executor can use to reverse this action
    untrusted: bool = False          # data may contain attacker-controlled text

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "ExecResult":
        return cls(**{k: d.get(k) for k in cls.__dataclass_fields__ if k in d})

    @classmethod
    def verified(cls, spoken, data=None, undo=None, untrusted=False):
        return cls(True, "verified", spoken, data or {}, None, undo, untrusted)

    @classmethod
    def unverified(cls, spoken, data=None, undo=None):
        """The request was sent but the outcome could not be read back. Never presented as success."""
        return cls(True, "unverified", spoken, data or {}, None, undo)

    @classmethod
    def failed(cls, error, data=None):
        return cls(False, "failed", error, data or {}, error)
