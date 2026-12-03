"""Import actions used by the app: each one saves, stores and audits."""
from __future__ import annotations

import hashlib
from datetime import datetime

from src.common import audit
from src.common.audit import AuditLog
from src.common.paths import SAMPLE_DIR, Workspace
from src.common.profile import ProfileStore
from src.common.prompt_parser import ParsedPrompt, parse_prompt
from src.common.resumes import ResumeStore

SAMPLE_PROMPT = SAMPLE_DIR / "sample_prompt.txt"
SAMPLE_RESUME = SAMPLE_DIR / "sample_resume.txt"


def decode_prompt(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def import_prompt(ws: Workspace, source_name: str, text: str) -> ParsedPrompt:
    """Parse the prompt file, keep a timestamped copy, replace the profile."""
    parsed = parse_prompt(text)
    ws.prompts_dir.mkdir(parents=True, exist_ok=True)
    copy = ws.prompts_dir / f"{datetime.now():%Y%m%d-%H%M%S}_prompt.txt"
    copy.write_text(text, encoding="utf-8")
    import_id = ProfileStore(ws.db_path).replace_import(parsed, source_name, text)
    AuditLog(ws.audit_path).log(
        audit.IMPORT_PROMPT, import_id=import_id, source=source_name,
        saved_as=copy.name, counts=parsed.counts(), warnings=parsed.warnings,
    )
    return parsed


def import_resume(ws: Workspace, filename: str, data: bytes) -> dict:
    record = ResumeStore(ws.db_path, ws.resumes_dir).add(filename, data)
    AuditLog(ws.audit_path).log(
        audit.IMPORT_RESUME, resume_id=record["id"], source=filename,
        saved_as=record["stored_name"], chars=len(record["text"]),
    )
    return record


def set_active_resume(ws: Workspace, resume_id: int) -> None:
    ResumeStore(ws.db_path, ws.resumes_dir).set_active(resume_id)
    AuditLog(ws.audit_path).log(audit.SET_ACTIVE_RESUME, resume_id=resume_id)


def load_sample(ws: Workspace) -> None:
    """Load the invented sample prompt and resume into ``ws``."""
    import_prompt(ws, SAMPLE_PROMPT.name, SAMPLE_PROMPT.read_text(encoding="utf-8"))
    data = SAMPLE_RESUME.read_bytes()
    store = ResumeStore(ws.db_path, ws.resumes_dir)
    existing = store.find_by_hash(hashlib.sha256(data).hexdigest())
    record = existing or import_resume(ws, SAMPLE_RESUME.name, data)
    set_active_resume(ws, record["id"])
