"""Shared helpers: ids, time, atomic writes, logging, secret/PII detection."""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import re
import secrets as _secrets
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def new_id(prefix: str = "") -> str:
    return prefix + _secrets.token_hex(6)


def truncate(s: str, n: int) -> str:
    s = str(s)
    return s if len(s) <= n else s[: max(0, n - 1)] + "…"


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def atomic_write(path: Path, data, mode: int = 0o600) -> None:
    """Write via temp file + os.replace so a crash never leaves a half-written file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = data.encode("utf-8") if isinstance(data, str) else data
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def setup_logging(log_dir: Path, level: str = "INFO") -> None:
    """UTF-8 everywhere (v1 crashed logging non-Latin text on a cp1252 console)."""
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    for h in list(root.handlers):
        root.removeHandler(h)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    fh = logging.handlers.RotatingFileHandler(
        log_dir / "igris.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(sh)


# ── Secret / PII detection (used by audit redaction, memory consent, Doctor) ──
SECRET_PATTERNS = {
    "api_key_sk": re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"),
    "google_api_key": re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),
    "github_token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    "slack_token": re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"),
    "aws_access_key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "private_key_block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "bearer_token": re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{20,}"),
    "jwt": re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
}
_PII_PATTERNS = {
    "us_ssn": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "pk_cnic": re.compile(r"\b\d{5}-\d{7}-\d\b"),
}
_CARD_CANDIDATE = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_SECRET_WORDS = re.compile(
    r"(?i)\b(my\s+)?(password|passcode|passwd|pin\s*code|pin|secret\s*key|api\s*key|private\s*key|seed\s*phrase|recovery\s*phrase)\b\s*(is|=|:)")


def luhn_ok(digits: str) -> bool:
    ds = [int(c) for c in digits if c.isdigit()]
    if not 13 <= len(ds) <= 19:
        return False
    total = 0
    for i, d in enumerate(reversed(ds)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def find_secrets(text: str) -> list[str]:
    """Names of secret-looking patterns in text (never returns the values)."""
    found = [n for n, p in SECRET_PATTERNS.items() if p.search(text)]
    return found


def find_pii(text: str) -> list[str]:
    found = [n for n, p in _PII_PATTERNS.items() if p.search(text)]
    for m in _CARD_CANDIDATE.finditer(text):
        if luhn_ok(m.group(0)):
            found.append("card_number")
            break
    if _SECRET_WORDS.search(text):
        found.append("credential_statement")
    return found


def redact_text(text: str) -> str:
    """Replace API keys, tokens, card numbers and national-ID numbers. Used before text goes to a cloud model
    or into the audit log."""
    for p in SECRET_PATTERNS.values():
        text = p.sub("[redacted-secret]", text)
    for p in _PII_PATTERNS.values():
        text = p.sub("[redacted-id]", text)
    return _CARD_CANDIDATE.sub(lambda m: "[redacted-card]" if luhn_ok(m.group(0)) else m.group(0), text)


_SENSITIVE_KEY = re.compile(r"(?i)(pass(word|wd)?|secret|token|api[_-]?key|authorization|cookie|credential)")


def redact(obj, depth: int = 0):
    """Recursively scrub secrets and cap sizes before anything is written to the audit log."""
    if depth > 6:
        return "[truncated]"
    if isinstance(obj, dict):
        out = {}
        for k, v in list(obj.items())[:60]:
            out[str(k)] = "[redacted]" if _SENSITIVE_KEY.search(str(k)) else redact(v, depth + 1)
        return out
    if isinstance(obj, (list, tuple)):
        return [redact(v, depth + 1) for v in list(obj)[:50]]
    if isinstance(obj, str):
        return truncate(redact_text(obj), 400)
    return obj
