"""LLM provider switch: Groq (default) or Claude.

Choose the provider with ``LLM_PROVIDER`` (``groq`` or ``claude``) in ``.env``
or the environment, or pass ``provider=`` to :func:`complete`. Keys come from
``GROQ_API_KEY`` / ``ANTHROPIC_API_KEY``; models can be overridden with
``GROQ_MODEL`` / ``ANTHROPIC_MODEL``.

Every call, successful or not, is written to the audit log.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from src.common.audit import AGENT_CALL, AuditLog
from src.common.paths import REPO_ROOT, my_workspace

PROVIDERS = ("groq", "claude")
DEFAULT_PROVIDER = "groq"
_ALIASES = {"anthropic": "claude"}

DEFAULT_MODELS = {
    "groq": "llama-3.3-70b-versatile",
    "claude": "claude-opus-5-5",
}
_KEY_VARS = {"groq": "GROQ_API_KEY", "claude": "ANTHROPIC_API_KEY"}
_MODEL_VARS = {"groq": "GROQ_MODEL", "claude": "ANTHROPIC_MODEL"}


class LLMError(RuntimeError):
    pass


class MissingKeyError(LLMError):
    pass


@dataclass
class LLMResult:
    text: str
    provider: str
    model: str


def load_env() -> None:
    """Load ``.env`` from the repo root without overriding real env vars.

    Skipped when ``RESUME_AGENT_NO_DOTENV=1`` (the test suite sets this so a
    local ``.env`` never leaks into tests).
    """
    if os.environ.get("RESUME_AGENT_NO_DOTENV") == "1":
        return
    from dotenv import load_dotenv

    load_dotenv(REPO_ROOT / ".env", override=False)


def get_provider(name: str | None = None) -> str:
    load_env()
    raw = (name or os.environ.get("LLM_PROVIDER") or DEFAULT_PROVIDER).strip().lower()
    raw = _ALIASES.get(raw, raw)
    if raw not in PROVIDERS:
        raise ValueError(f"Unknown LLM provider {raw!r}; choose one of {', '.join(PROVIDERS)}")
    return raw


def get_model(provider: str) -> str:
    load_env()
    return os.environ.get(_MODEL_VARS[provider]) or DEFAULT_MODELS[provider]


def has_key(provider: str) -> bool:
    load_env()
    return bool(os.environ.get(_KEY_VARS[provider]))


def _get_key(provider: str) -> str:
    load_env()
    key = os.environ.get(_KEY_VARS[provider])
    if not key:
        raise MissingKeyError(f"{_KEY_VARS[provider]} is not set. Add it to .env (see .env.example).")
    return key


# Client factories are separate functions so tests can replace them.
def _groq_client(api_key: str):
    from groq import Groq

    return Groq(api_key=api_key)


def _claude_client(api_key: str):
    import anthropic

    return anthropic.Anthropic(api_key=api_key)


def _call_groq(model: str, system: str, user: str, max_tokens: int) -> str:
    client = _groq_client(_get_key("groq"))
    resp = client.chat.completions.create(
        model=model,
        max_tokens=max_tokens,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    )
    return resp.choices[0].message.content or ""


def _call_claude(model: str, system: str, user: str, max_tokens: int) -> str:
    client = _claude_client(_get_key("claude"))
    # Server-side refusal fallback is on: if the model declines, the API
    # retries on a suitable fallback model inside the same call.
    resp = client.beta.messages.create(
        model=model,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user}],
        output_config={"effort": "high"},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if resp.stop_reason == "refusal":
        raise LLMError("Claude declined this request.")
    return "".join(block.text for block in resp.content if block.type == "text")


def complete(
    system: str,
    user: str,
    *,
    agent: str,
    provider: str | None = None,
    max_tokens: int = 8000,
    audit: AuditLog | None = None,
) -> LLMResult:
    """Send one system+user prompt to the chosen provider and return the text."""
    audit = audit or AuditLog(my_workspace().audit_path)
    prov = get_provider(provider)
    model = get_model(prov)
    record = {
        "agent": agent,
        "provider": prov,
        "model": model,
        "input_chars": len(system) + len(user),
    }
    try:
        if prov == "groq":
            text = _call_groq(model, system, user, max_tokens)
        else:
            text = _call_claude(model, system, user, max_tokens)
    except Exception as exc:
        audit.log(AGENT_CALL, **record, ok=False, error=f"{type(exc).__name__}: {exc}")
        raise
    audit.log(AGENT_CALL, **record, ok=True, output_chars=len(text))
    return LLMResult(text=text, provider=prov, model=model)
