"""Append-only audit log.

One JSON object per line. The module only ever opens the file in append
mode and offers no way to edit or delete entries. Every import, every agent
(LLM) call and every saved answer is recorded here.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Event kinds used across the app.
IMPORT_PROMPT = "import_prompt"
IMPORT_RESUME = "import_resume"
SET_ACTIVE_RESUME = "set_active_resume"
AGENT_CALL = "agent_call"
ANSWER_SAVED = "answer_saved"
JOB_FETCH = "job_fetch"
JOB_SAVED = "job_saved"
JOB_CONFIRMED = "job_confirmed"
ANALYSIS_CHECK = "analysis_check"
ANALYSIS_SAVED = "analysis_saved"
ANALYSIS_ERROR = "analysis_error"
QUESTIONS_ASKED = "questions_asked"
ANSWERS_SUBMITTED = "answers_submitted"
EXPORT_PROMPT = "export_prompt"
ROLES_FOUND = "resume_roles_found"
ROLES_EDITED = "resume_roles_edited"
MAX_SUGGESTION = "max_suggestion"        # one per suggestion Max proposes
MAX_GATE = "max_gate"                    # every fact-gate result (shown, edited, before applying)
MAX_DECISION = "max_decision"            # accept / edit / reject / restore / undo / accept all
MAX_DRAFT_SAVED = "max_draft_saved"
MAX_FIGURE_SAVED = "max_figure_saved"    # a number typed for "Numbers Max would like"
EXPORT_CHECK = "export_check"            # each final check before download
EXPORT_BUILT = "export_built"            # one PDF build: pages, font size, target, ok
EXPORT_FILE = "export_file"              # a final file written under exports/<job id>/
JOB_FINALIZED = "job_finalized"
JOB_DELETED = "job_deleted"
PROFILE_META = "profile_meta_updated"    # e.g. the "last updated" note
INPUTS_BACKFILLED = "inputs_backfilled"  # target length / header location read from the stored prompt copy


class AuditLog:
    def __init__(self, path: Path | str):
        self.path = Path(path)

    def log(self, kind: str, **details: Any) -> dict:
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "kind": kind,
            **details,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        return entry

    def read(self, limit: int | None = None) -> list[dict]:
        """Return entries oldest first (or the last ``limit`` entries)."""
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        entries = [json.loads(line) for line in lines if line.strip()]
        return entries[-limit:] if limit else entries
