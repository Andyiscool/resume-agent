"""LLM provider switch: claude-cli (default), Groq or Claude API.

- ``claude-cli`` runs the local Claude Code command ``claude -p``: the prompt
  goes in on stdin and the reply is read from stdout. It needs no API key,
  only Claude Code installed and signed in.
- ``groq`` and ``claude`` (Anthropic API) are optional and only used when
  ``GROQ_API_KEY`` / ``ANTHROPIC_API_KEY`` is set.

Choose with ``LLM_PROVIDER`` in ``.env`` or the environment, or pass
``provider=`` to :func:`complete`. If ``LLM_PROVIDER`` names a keyed provider
whose key is not set, the default (claude-cli) is used instead. Models can be
overridden with ``CLAUDE_CLI_MODEL`` / ``GROQ_MODEL`` / ``ANTHROPIC_MODEL``;
the claude-cli timeout with ``CLAUDE_CLI_TIMEOUT`` (seconds).

Every call, successful or not, is written to the audit log.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass

from src.common.audit import AGENT_CALL, AuditLog
from src.common.paths import REPO_ROOT, my_workspace

CLAUDE_CLI = "claude-cli"
PROVIDERS = (CLAUDE_CLI, "groq", "claude")
DEFAULT_PROVIDER = CLAUDE_CLI
_ALIASES = {"anthropic": "claude", "cli": CLAUDE_CLI, "claude_cli": CLAUDE_CLI}

DEFAULT_MODELS = {
    CLAUDE_CLI: "",  # empty = whatever model Claude Code is set to use
    "groq": "llama-3.3-70b-versatile",
    "claude": "claude-opus-5-5",
}
_KEY_VARS = {"groq": "GROQ_API_KEY", "claude": "ANTHROPIC_API_KEY"}
_MODEL_VARS = {CLAUDE_CLI: "CLAUDE_CLI_MODEL", "groq": "GROQ_MODEL", "claude": "ANTHROPIC_MODEL"}
DEFAULT_CLI_TIMEOUT = 300

# Env vars set by a parent Claude Code session; a nested `claude -p` must not
# inherit them or it may think it is running inside that session.
_PARENT_SESSION_VARS = (
    "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION",
    "CLAUDE_PID", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN",
    "CLAUDE_CODE_SESSION_ATTENDED",
)
_SIGNED_OUT_HINTS = ("not logged in", "please run /login", "claude auth login", "invalid api key",
                     "authentication", "unauthorized", "oauth token")


class LLMError(RuntimeError):
    pass


class MissingKeyError(LLMError):
    pass


class CLIUnavailableError(LLMError):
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


def _normalize(name: str) -> str:
    raw = name.strip().lower()
    raw = _ALIASES.get(raw, raw)
    if raw not in PROVIDERS:
        raise ValueError(f"Unknown LLM provider {raw!r}; choose one of {', '.join(PROVIDERS)}")
    return raw


def get_provider(name: str | None = None) -> str:
    """An explicit ``name`` is always honoured. Otherwise use LLM_PROVIDER,
    falling back to claude-cli when that provider's key is missing."""
    load_env()
    if name:
        return _normalize(name)
    env = os.environ.get("LLM_PROVIDER")
    if not env:
        return DEFAULT_PROVIDER
    prov = _normalize(env)
    if prov in _KEY_VARS and not has_key(prov):
        return DEFAULT_PROVIDER
    return prov


def get_model(provider: str) -> str:
    load_env()
    return os.environ.get(_MODEL_VARS[provider]) or DEFAULT_MODELS[provider]


def has_key(provider: str) -> bool:
    if provider == CLAUDE_CLI:
        return True
    load_env()
    return bool(os.environ.get(_KEY_VARS[provider]))


def cli_installed() -> bool:
    return shutil.which("claude") is not None


def available_providers() -> list[str]:
    """claude-cli always (it reports its own errors), others only with a key."""
    return [p for p in PROVIDERS if p == CLAUDE_CLI or has_key(p)]


def describe(provider: str) -> str:
    if provider == CLAUDE_CLI:
        state = "installed" if cli_installed() else "`claude` not found"
        return f"claude-cli · {get_model(provider) or 'Claude Code default model'} · {state}"
    return f"{provider} · {get_model(provider)} · {'key set' if has_key(provider) else 'no key in .env'}"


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


def _run_cli(cmd: list[str], stdin: str, timeout: float) -> subprocess.CompletedProcess:
    """Run the CLI in an empty temp dir so it picks up no project files."""
    env = {k: v for k, v in os.environ.items() if k not in _PARENT_SESSION_VARS}
    with tempfile.TemporaryDirectory(prefix="resume-agent-cli-") as cwd:
        return subprocess.run(
            cmd, input=stdin, capture_output=True, text=True, timeout=timeout, cwd=cwd, env=env,
        )


def _cli_timeout() -> float:
    try:
        return float(os.environ.get("CLAUDE_CLI_TIMEOUT") or DEFAULT_CLI_TIMEOUT)
    except ValueError:
        return DEFAULT_CLI_TIMEOUT


def _call_claude_cli(model: str, system: str, user: str, max_tokens: int) -> str:
    exe = shutil.which("claude")
    if exe is None:
        raise CLIUnavailableError(
            "The `claude` command was not found. Install Claude Code (https://claude.com/claude-code) "
            "and run `claude` once to sign in, or set a Groq/Anthropic key in .env."
        )
    cmd = [exe, "-p", "--output-format", "text", "--tools", "", "--no-session-persistence",
           "--system-prompt", system]
    if model:
        cmd += ["--model", model]
    timeout = _cli_timeout()
    try:
        proc = _run_cli(cmd, user, timeout)
    except subprocess.TimeoutExpired as exc:
        raise LLMError(
            f"`claude -p` did not answer within {timeout:.0f} seconds. "
            "Try again, or raise CLAUDE_CLI_TIMEOUT in .env."
        ) from exc
    except FileNotFoundError as exc:
        raise CLIUnavailableError("The `claude` command could not be started.") from exc
    out, err = (proc.stdout or "").strip(), (proc.stderr or "").strip()
    if proc.returncode != 0:
        detail = (err or out)[:400]
        if any(h in detail.lower() for h in _SIGNED_OUT_HINTS):
            raise CLIUnavailableError(
                "Claude Code is not signed in. Run `claude` in a terminal and sign in "
                f"(or `claude auth login`), then try again. Details: {detail}"
            )
        raise LLMError(f"`claude -p` failed (exit {proc.returncode}): {detail or 'no output'}")
    if not out:
        raise LLMError("`claude -p` returned no text." + (f" stderr: {err[:400]}" if err else ""))
    return out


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


_CALLERS = {CLAUDE_CLI: "_call_claude_cli", "groq": "_call_groq", "claude": "_call_claude"}


def complete(
    system: str,
    user: str,
    *,
    agent: str,
    provider: str | None = None,
    max_tokens: int = 8000,
    audit: AuditLog | None = None,
    purpose: str | None = None,
) -> LLMResult:
    """Send one system+user prompt to the chosen provider and return the text."""
    audit = audit or AuditLog(my_workspace().audit_path)
    prov = get_provider(provider)
    model = get_model(prov)
    record = {
        "agent": agent,
        "provider": prov,
        "model": model or "default",
        "input_chars": len(system) + len(user),
    }
    if purpose:
        record["purpose"] = purpose
    try:
        # Looked up by name at call time so tests can monkeypatch the callers.
        text = globals()[_CALLERS[prov]](model, system, user, max_tokens)
    except Exception as exc:
        audit.log(AGENT_CALL, **record, ok=False, error=f"{type(exc).__name__}: {exc}")
        raise
    audit.log(AGENT_CALL, **record, ok=True, output_chars=len(text))
    return LLMResult(text=text, provider=prov, model=model)
