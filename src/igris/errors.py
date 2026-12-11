"""Typed errors. Every failure the user can see has a stable code and a speakable message."""
from __future__ import annotations


class IgrisError(Exception):
    code = "error"
    retriable = False
    default_user_message = "Something went wrong."

    def __init__(self, message: str = "", *, user_message: str | None = None, detail: str | None = None):
        super().__init__(message or self.default_user_message)
        self.user_message = user_message or self.default_user_message
        self.detail = detail

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.user_message, "retriable": self.retriable}


# ── LLM errors ───────────────────────────────────────────────────────────────
class LLMError(IgrisError):
    code = "llm_error"


class OutOfCredit(LLMError):
    code = "out_of_credit"
    retriable = True            # another provider may still work
    default_user_message = "My API account is out of credit."


class AuthRejected(LLMError):
    code = "auth_rejected"
    retriable = True
    default_user_message = "My API key was rejected."


class ModelNotFound(LLMError):
    code = "model_not_found"
    retriable = True
    default_user_message = "The configured model was not found or is not available to this account."


class RateLimited(LLMError):
    code = "rate_limited"
    retriable = True
    default_user_message = "The API is rate limiting me. Try again shortly."


class NetworkDown(LLMError):
    code = "network_down"
    retriable = True
    default_user_message = "I can't reach the API. Check the internet connection."


class ProviderError(LLMError):
    code = "provider_error"
    retriable = True
    default_user_message = "The model provider returned an error."


class EmptyResponse(LLMError):
    code = "empty_response"
    retriable = True
    default_user_message = "The model returned an empty response."


class BadToolCall(LLMError):
    code = "bad_tool_call"
    default_user_message = "The model produced an invalid action request."


class BudgetExceeded(LLMError):
    code = "budget_exceeded"
    retriable = False
    default_user_message = "My daily usage limit is reached. Raise it in Settings, or switch to a local model."


class NotConfigured(LLMError):
    code = "not_configured"
    default_user_message = "No language model is configured. Open Models & Keys to set one up."


# ── Safety / system errors ───────────────────────────────────────────────────
class PolicyDenied(IgrisError):
    code = "policy_denied"
    default_user_message = "That action is blocked by policy."


class ToolValidationError(IgrisError):
    code = "invalid_arguments"
    default_user_message = "The action arguments were invalid."


class ExecutorError(IgrisError):
    code = "executor_error"
    default_user_message = "The action executor failed."


class NotSupported(IgrisError):
    code = "not_supported"
    default_user_message = "That is not supported on this system."


class SecretStoreUnavailable(IgrisError):
    code = "secret_store_unavailable"
    default_user_message = "No secure place to store secrets is available."
