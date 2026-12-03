"""Test session config.

Tests never touch data/: every test gets RESUME_AGENT_DATA_DIR pointed at a
fresh temp directory, .env is not loaded, and LLM env vars are cleared.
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
    for var in ("LLM_PROVIDER", "GROQ_API_KEY", "GROQ_MODEL", "ANTHROPIC_API_KEY", "ANTHROPIC_MODEL"):
        monkeypatch.delenv(var, raising=False)
    yield
