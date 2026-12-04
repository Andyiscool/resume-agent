"""Where the app keeps its files.

Everything private lives under one data directory (``data/`` by default,
git-ignored). Set ``RESUME_AGENT_DATA_DIR`` to point somewhere else; the
test suite does this so it never touches ``data/``.

Two workspaces share that directory:
- "mine": your own resume versions, prompt import, database and audit log,
  directly under ``data/``.
- "sample": the invented sample data, under ``data/sample_workspace/``, so
  loading the sample never overwrites your own profile.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLE_DIR = REPO_ROOT / "sample"


def default_data_dir() -> Path:
    override = os.environ.get("RESUME_AGENT_DATA_DIR")
    return Path(override) if override else REPO_ROOT / "data"


@dataclass(frozen=True)
class Workspace:
    name: str
    root: Path

    @property
    def db_path(self) -> Path:
        return self.root / "profile.db"

    @property
    def resumes_dir(self) -> Path:
        return self.root / "resumes"

    @property
    def prompts_dir(self) -> Path:
        return self.root / "prompts"

    @property
    def exports_dir(self) -> Path:
        return self.root / "exports"

    @property
    def audit_path(self) -> Path:
        return self.root / "audit.jsonl"


def my_workspace() -> Workspace:
    return Workspace("mine", default_data_dir())


def sample_workspace() -> Workspace:
    return Workspace("sample", default_data_dir() / "sample_workspace")
