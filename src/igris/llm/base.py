"""Provider-neutral message types, HTTP helper and error mapping."""
from __future__ import annotations

import json
import logging
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from ..errors import (AuthRejected, EmptyResponse, LLMError, ModelNotFound, NetworkDown, OutOfCredit,
                      ProviderError, RateLimited)

log = logging.getLogger("igris.llm")
USER_AGENT = "igris/0.2"


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class Message:
    role: str                                   # user | assistant | tool
    content: str = ""
    tool_calls: list = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None


@dataclass
class LLMResponse:
    text: str
    tool_calls: list
    usage: dict = field(default_factory=dict)
    provider: str = ""
    model: str = ""
    latency: float = 0.0


# Names that are never chat models (used to clean the live model list shown to the user).
_NON_CHAT = ("embed", "tts", "image", "audio", "live", "realtime", "transcribe", "whisper", "moderation",
             "dall-e", "imagen", "veo", "lyria", "robotics", "aqa", "computer-use", "deep-research",
             "antigravity", "guard", "omni", "translate", "search", "codex", "diarize", "banana", "sora")


def is_chat_model(model_id: str) -> bool:
    m = model_id.lower()
    return not any(t in m for t in _NON_CHAT)


def suggest_model(models: list[str]) -> str | None:
    """Prefer small, fast, stable models. A suggestion only: the user confirms it in the UI."""
    def score(m: str) -> int:
        m = m.lower()
        s = 0
        for tok, w in (("lite", 3), ("flash", 2), ("mini", 2), ("haiku", 2), ("nano", 1), ("instant", 1)):
            if tok in m:
                s += w
        for tok in ("preview", "exp", "-pro", "ultra", "opus", "thinking", "latest"):
            if tok in m:
                s -= 2
        return s
    cands = [m for m in models if is_chat_model(m)]
    return max(cands, key=score) if cands else None


def map_http_error(status: int, text: str, retry_after: float | None = None) -> LLMError:
    t = (text or "").lower()
    snippet = text[:300] if text else ""
    # Explicit credit markers only. Gemini's free-tier RATE limit also says "billing details", so the
    # words "billing"/"quota" alone must not be read as "out of credit".
    if status == 402 or any(k in t for k in ("credit balance", "insufficient_quota", "payment required",
                                             "out of credit", "insufficient funds")):
        return OutOfCredit(f"HTTP {status}: {snippet}")
    if status in (401, 403) or any(k in t for k in ("api key not valid", "invalid api key", "api_key_invalid",
                                                     "invalid x-api-key", "unauthenticated", "permission_denied",
                                                     "incorrect api key", "authentication_error")):
        return AuthRejected(f"HTTP {status}: {snippet}")
    if status == 404 or (status == 400 and "model" in t and any(k in t for k in ("not found", "does not exist",
                                                                                 "no longer available", "unsupported", "not available"))):
        return ModelNotFound(f"HTTP {status}: {snippet}")
    if status == 429 or "resource_exhausted" in t or "rate_limit" in t:
        e = RateLimited(f"HTTP {status}: {snippet}")
        e.retry_after = retry_after
        return e
    if status >= 500:
        return ProviderError(f"HTTP {status}: {snippet}")
    return ProviderError(f"HTTP {status}: {snippet}")


def http_json(method: str, url: str, headers: dict, body: dict | None, timeout: float) -> dict:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" and not (parsed.scheme == "http" and host in ("localhost", "127.0.0.1", "::1")):
        raise NetworkDown("Only https URLs are called, plus http on localhost.")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    h = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": USER_AGENT, **headers}
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace") if hasattr(e, "read") else ""
        ra = e.headers.get("Retry-After") if e.headers else None
        try:
            ra_f = float(ra) if ra is not None else None
        except ValueError:
            ra_f = None
        raise map_http_error(e.code, raw, ra_f) from None
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as e:
        raise NetworkDown(f"{type(e).__name__}: {e}") from None
    try:
        return json.loads(raw)
    except ValueError:
        raise ProviderError("The provider returned a non-JSON response.") from None


class Provider(ABC):
    id: str = ""
    model: str = ""
    timeout: float = 30.0
    max_retries: int = 1

    def __init__(self, sleep=time.sleep):
        self._sleep = sleep

    def _post(self, url: str, headers: dict, body: dict) -> dict:
        """POST with a small, bounded retry for transient failures (rate limit, 5xx, network)."""
        attempt = 0
        while True:
            try:
                return http_json("POST", url, headers, body, self.timeout)
            except (RateLimited, NetworkDown, ProviderError) as e:
                if isinstance(e, OutOfCredit) or attempt >= self.max_retries:
                    raise
                wait = getattr(e, "retry_after", None)
                if isinstance(e, RateLimited) and wait is not None and wait > 5:
                    raise                                           # not worth blocking the assistant
                attempt += 1
                self._sleep(min(5.0, wait if wait is not None else 0.5 * (2 ** attempt)))

    @abstractmethod
    def chat(self, system: str, messages: list[Message], tools: list[dict], max_tokens: int = 1024) -> LLMResponse: ...

    @abstractmethod
    def list_models(self) -> list[str]: ...

    def check(self) -> dict:
        """Cheap connectivity/auth/model test used by Doctor and the Models page."""
        t0 = time.time()
        try:
            models = self.list_models()
        except LLMError as e:
            return {"ok": False, "code": e.code, "message": e.user_message, "latency_ms": round((time.time() - t0) * 1000)}
        out = {"ok": True, "latency_ms": round((time.time() - t0) * 1000), "models": len(models)}
        if self.model and self.model not in models and models:
            out.update(ok=False, code="model_not_found",
                       message=f"The configured model '{self.model}' is not in this account's model list.")
        return out
