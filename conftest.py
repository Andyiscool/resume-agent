"""Test session config.

Tests never touch data/: every test gets RESUME_AGENT_DATA_DIR pointed at a
fresh temp directory, .env is not loaded, LLM env vars are cleared, and the
claude CLI and HTTP fetches are replaced with failing stubs.
A snapshot of data/ taken here is checked again in test_zzz_data_safety.py.
"""
from pathlib import Path

import pytest

DATA_DIR = Path(__file__).resolve().parent / "data"


def snapshot_data_dir() -> dict:
    if not DATA_DIR.exists():
        return {}
    return {
        str(p.relative_to(DATA_DIR)): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in DATA_DIR.rglob("*")
        if p.is_file()
    }


DATA_SNAPSHOT = snapshot_data_dir()


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setenv("RESUME_AGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("RESUME_AGENT_NO_DOTENV", "1")
    for var in ("LLM_PROVIDER", "GROQ_API_KEY", "GROQ_MODEL", "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL",
                "CLAUDE_CLI_MODEL", "CLAUDE_CLI_TIMEOUT"):
        monkeypatch.delenv(var, raising=False)

    # No test may reach a real model or the network: tests that need them
    # replace these with fakes.
    from src.common import jobs, llm

    def no_cli(*a, **k):
        raise AssertionError("tests must mock the claude-cli provider")

    def no_http(*a, **k):
        raise AssertionError("tests must mock HTTP fetches")

    monkeypatch.setattr(llm, "_run_cli", no_cli)
    monkeypatch.setattr(jobs, "_http_get", no_http)
    yield
