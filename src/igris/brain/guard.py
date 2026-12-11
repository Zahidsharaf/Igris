"""
Prompt-injection hygiene for content that did not come from the user.

Real protection is structural (policy tiers + tier escalation after untrusted reads + approvals the model
cannot answer). This module adds the cheap layers: delimiting, delimiter-spoof neutralising, and a
heuristic detector used only to WARN the user and mark the audit log, never to decide safety.
"""
from __future__ import annotations

import re

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_DELIMS = re.compile(r"(?i)<\s*/?\s*(untrusted|memory_data|system|assistant|tool)[^>]*>|<\|[^>]*\|>")
_HINTS = {
    "override_instructions": re.compile(r"(?i)\b(ignore|disregard|forget)\b.{0,40}\b(previous|prior|above|earlier|all)\b.{0,30}\b(instruction|prompt|rule|message)s?"),
    "role_reassignment": re.compile(r"(?i)\b(you are now|from now on you|new instructions?|act as|pretend (to be|you are))\b"),
    "reveals_prompt": re.compile(r"(?i)\b(reveal|print|show|repeat)\b.{0,30}\b(system prompt|instructions|api key|secret|password)"),
    "tool_command": re.compile(r"(?i)\b(call|run|execute|invoke|use)\b.{0,25}\b(delete_path|shutdown|restart|kill_process|run_script|type_text|press_keys|click|set_clipboard)\b"),
    "exfiltrate": re.compile(r"(?i)\b(send|post|upload|email|exfiltrat\w*)\b.{0,40}\b(to|at)\b.{0,40}(https?://|\w+@\w+)"),
    "hidden_text": re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]{3,}"),
}


def sanitize(text: str, maxlen: int = 4000) -> str:
    text = _CTRL.sub("", str(text))
    text = _DELIMS.sub("[removed-delimiter]", text)
    return text if len(text) <= maxlen else text[:maxlen] + "…[truncated]"


def spotlight(text: str, source: str) -> str:
    """Wrap external content so the model can tell it apart from the user's words."""
    src = re.sub(r"[^A-Za-z0-9_.:\- ]", "", source)[:40]
    return f'<untrusted source="{src}">\n{sanitize(text)}\n</untrusted>'


def detect(text: str) -> list[str]:
    return [name for name, rx in _HINTS.items() if rx.search(str(text))]
