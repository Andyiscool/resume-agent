import subprocess
from types import SimpleNamespace

import pytest

from src.common import llm
from src.common.audit import AuditLog

# Captured before conftest swaps in its failing stub.
REAL_RUN_CLI = llm._run_cli


class FakeGroq:
    def __init__(self, reply="groq reply"):
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        self.reply = reply

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.reply))])


class FakeClaude:
    def __init__(self, text="claude reply", stop_reason="end_turn"):
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))
        self.text, self.stop_reason = text, stop_reason

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            stop_reason=self.stop_reason,
            content=[SimpleNamespace(type="thinking", text="ignored"), SimpleNamespace(type="text", text=self.text)],
        )


@pytest.fixture
def audit(tmp_path):
    return AuditLog(tmp_path / "audit.jsonl")


def test_default_provider_is_claude_cli():
    assert llm.get_provider() == "claude-cli"


@pytest.mark.parametrize("value,expected", [("claude", "claude"), ("CLAUDE", "claude"),
                                            ("anthropic", "claude"), ("groq", "groq"),
                                            ("claude-cli", "claude-cli"), ("cli", "claude-cli")])
def test_provider_from_env(monkeypatch, value, expected):
    monkeypatch.setenv("GROQ_API_KEY", "k")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("LLM_PROVIDER", value)
    assert llm.get_provider() == expected


@pytest.mark.parametrize("value", ["groq", "claude"])
def test_keyed_provider_without_key_falls_back_to_cli(monkeypatch, value):
    monkeypatch.setenv("LLM_PROVIDER", value)
    assert llm.get_provider() == "claude-cli"


def test_available_providers_need_keys(monkeypatch):
    assert llm.available_providers() == ["claude-cli"]
    monkeypatch.setenv("GROQ_API_KEY", "k")
    assert llm.available_providers() == ["claude-cli", "groq"]


def test_explicit_provider_overrides_env(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "claude")
    assert llm.get_provider("groq") == "groq"


def test_unknown_provider_rejected():
    with pytest.raises(ValueError):
        llm.get_provider("openai")


def test_model_defaults_and_override(monkeypatch):
    assert llm.get_model("groq") == llm.DEFAULT_MODELS["groq"]
    assert llm.get_model("claude") == llm.DEFAULT_MODELS["claude"]
    monkeypatch.setenv("GROQ_MODEL", "some-other-model")
    assert llm.get_model("groq") == "some-other-model"


def test_groq_call_mocked(monkeypatch, audit):
    fake = FakeGroq()
    seen_keys = []
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    monkeypatch.setattr(llm, "_groq_client", lambda key: seen_keys.append(key) or fake)
    monkeypatch.setattr(llm, "_claude_client", lambda key: pytest.fail("Claude must not be called"))

    result = llm.complete("sys", "hello", agent="cassidy", audit=audit)

    assert result.text == "groq reply" and result.provider == "groq"
    assert seen_keys == ["test-groq-key"]
    assert fake.calls[0]["messages"] == [{"role": "system", "content": "sys"},
                                         {"role": "user", "content": "hello"}]


def test_claude_call_mocked(monkeypatch, audit):
    fake = FakeClaude()
    monkeypatch.setenv("LLM_PROVIDER", "claude")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-claude-key")
    monkeypatch.setattr(llm, "_claude_client", lambda key: fake)
    monkeypatch.setattr(llm, "_groq_client", lambda key: pytest.fail("Groq must not be called"))

    result = llm.complete("sys", "hello", agent="max", audit=audit)

    assert result.text == "claude reply" and result.provider == "claude"
    call = fake.calls[0]
    assert call["system"] == "sys"
    assert call["messages"] == [{"role": "user", "content": "hello"}]
    assert call["model"] == llm.DEFAULT_MODELS["claude"]


def test_claude_refusal_raises(monkeypatch, audit):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setattr(llm, "_claude_client", lambda key: FakeClaude(stop_reason="refusal"))
    with pytest.raises(llm.LLMError):
        llm.complete("s", "u", agent="max", provider="claude", audit=audit)


def test_missing_key_raises_and_is_audited(audit):
    with pytest.raises(llm.MissingKeyError):
        llm.complete("s", "u", agent="cassidy", provider="groq", audit=audit)
    [entry] = audit.read()
    assert entry["kind"] == "agent_call" and entry["ok"] is False


def test_every_call_is_audited(monkeypatch, audit):
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-secret-123")
    monkeypatch.setattr(llm, "_groq_client", lambda key: FakeGroq("abc"))
    llm.complete("s", "u", agent="cassidy", audit=audit)
    llm.complete("s", "u", agent="max", audit=audit)
    entries = audit.read()
    assert [e["agent"] for e in entries] == ["cassidy", "max"]
    assert all(e["kind"] == "agent_call" and e["ok"] and e["output_chars"] == 3 for e in entries)
    assert "gsk-secret-123" not in str(entries)  # keys are never logged


# ------------------------------------------------------------------ claude-cli
def _fake_cli(monkeypatch, *, stdout="cli reply", stderr="", returncode=0, raises=None):
    calls = []

    def run(cmd, stdin, timeout):
        calls.append({"cmd": cmd, "stdin": stdin, "timeout": timeout})
        if raises:
            raise raises
        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(llm.shutil, "which", lambda name: "/usr/local/bin/claude" if name == "claude" else None)
    monkeypatch.setattr(llm, "_run_cli", run)
    return calls


def test_cli_sends_prompt_on_stdin(monkeypatch, audit):
    calls = _fake_cli(monkeypatch, stdout="  cli reply\n", stderr="Warning: sign-in ends soon")
    result = llm.complete("SYSTEM RULES", "the user prompt", agent="cassidy", audit=audit)
    assert result.text == "cli reply" and result.provider == "claude-cli"
    [call] = calls
    assert call["stdin"] == "the user prompt"
    cmd = call["cmd"]
    assert cmd[0].endswith("claude") and "-p" in cmd
    assert cmd[cmd.index("--system-prompt") + 1] == "SYSTEM RULES"
    assert call["timeout"] == llm.DEFAULT_CLI_TIMEOUT
    [entry] = audit.read()
    assert entry["provider"] == "claude-cli" and entry["ok"]


def test_cli_model_and_timeout_from_env(monkeypatch, audit):
    monkeypatch.setenv("CLAUDE_CLI_MODEL", "sonnet")
    monkeypatch.setenv("CLAUDE_CLI_TIMEOUT", "42")
    calls = _fake_cli(monkeypatch)
    llm.complete("s", "u", agent="cassidy", audit=audit)
    cmd = calls[0]["cmd"]
    assert cmd[cmd.index("--model") + 1] == "sonnet" and calls[0]["timeout"] == 42


def test_cli_missing_command(monkeypatch, audit):
    monkeypatch.setattr(llm.shutil, "which", lambda name: None)
    with pytest.raises(llm.CLIUnavailableError, match="not found"):
        llm.complete("s", "u", agent="cassidy", audit=audit)
    assert audit.read()[0]["ok"] is False


def test_cli_not_signed_in(monkeypatch, audit):
    _fake_cli(monkeypatch, stdout="", stderr="Invalid API key · Please run /login", returncode=1)
    with pytest.raises(llm.CLIUnavailableError, match="not signed in"):
        llm.complete("s", "u", agent="cassidy", audit=audit)


def test_cli_timeout(monkeypatch, audit):
    _fake_cli(monkeypatch, raises=subprocess.TimeoutExpired(cmd="claude", timeout=1))
    with pytest.raises(llm.LLMError, match="did not answer"):
        llm.complete("s", "u", agent="cassidy", audit=audit)


def test_cli_other_failure_and_empty_output(monkeypatch, audit):
    _fake_cli(monkeypatch, stdout="", stderr="boom", returncode=2)
    with pytest.raises(llm.LLMError, match="exit 2"):
        llm.complete("s", "u", agent="cassidy", audit=audit)
    _fake_cli(monkeypatch, stdout="   ")
    with pytest.raises(llm.LLMError, match="no text"):
        llm.complete("s", "u", agent="cassidy", audit=audit)


def test_cli_strips_parent_session_env(monkeypatch):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(llm.subprocess, "run", fake_run)
    REAL_RUN_CLI(["claude", "-p"], "hi", 5)  # the real helper, with subprocess.run faked
    assert "CLAUDECODE" not in seen["env"] and seen["input"] == "hi"
