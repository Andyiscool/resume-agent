"""Import actions used by the app: each one saves, stores and audits."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime

from src.common import audit, jobs
from src.common.audit import AuditLog
from src.common.paths import SAMPLE_DIR, Workspace
from src.common.profile import ProfileStore
from src.common.prompt_parser import ParsedPrompt, parse_prompt
from src.common.resumes import ResumeStore

SAMPLE_PROMPT = SAMPLE_DIR / "sample_prompt.txt"
SAMPLE_RESUME = SAMPLE_DIR / "sample_resume.txt"
SAMPLE_JOB = SAMPLE_DIR / "sample_job.txt"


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
    job_text = jobs.clean_text(SAMPLE_JOB.read_text(encoding="utf-8"))
    sha = hashlib.sha256(job_text.encode("utf-8")).hexdigest()
    if not any(j["sha256"] == sha for j in jobs.JobStore(ws.db_path).list()):
        read = read_job(ws, pasted=job_text)
        confirm_job(ws, read.job["id"], **read.header)


# ------------------------------------------------------------------ jobs
@dataclass
class JobRead:
    job: dict | None              # saved job record, or None when nothing usable was read
    header: dict                  # title / company / location as read from the post
    errors: list[str]             # why the URL could not be used (ask the user to paste)
    warnings: list[str]           # non-blocking problems (e.g. website fetch failed)


def read_job(ws: Workspace, *, url: str = "", website_url: str = "", pasted: str = "") -> JobRead:
    """Read a job from pasted text (preferred when given) or by fetching ``url``.

    The job is saved (unconfirmed) with its source and date. Nothing is ever
    filled in from search results or memory: if the fetch fails, the caller
    must ask for pasted text.
    """
    log = AuditLog(ws.audit_path)
    errors: list[str] = []
    warnings: list[str] = []
    page = None
    url, website_url, pasted = url.strip(), website_url.strip(), pasted.strip()

    if pasted:
        text, source = pasted, jobs.SOURCE_PASTED
        if len(jobs.clean_text(pasted)) < 200:
            warnings.append("The pasted text is very short. Make sure it is the whole job post.")
    elif url:
        try:
            page = jobs.fetch_page(url)
        except jobs.FetchError as exc:
            log.log(audit.JOB_FETCH, url=url, what="job post", ok=False, error=str(exc))
            return JobRead(None, {}, [str(exc)], warnings)
        log.log(audit.JOB_FETCH, url=url, what="job post", ok=True, chars=len(page.text))
        text, source = page.text, jobs.SOURCE_URL
    else:
        return JobRead(None, {}, ["Give the job post URL or paste the job text."], warnings)

    website_text = ""
    if website_url:
        try:
            website_text = jobs.fetch_page(website_url, min_chars=jobs.MIN_WEBSITE_CHARS,
                                           what="company website").text
            log.log(audit.JOB_FETCH, url=website_url, what="company website", ok=True, chars=len(website_text))
        except jobs.FetchError as exc:
            log.log(audit.JOB_FETCH, url=website_url, what="company website", ok=False, error=str(exc))
            warnings.append(f"Company website not used: {exc}")

    header = jobs.read_header(text, page)
    job = jobs.JobStore(ws.db_path).add(
        text=text, source=source, source_url=url, website_url=website_url if website_text else "",
        website_text=website_text, **header,
    )
    log.log(audit.JOB_SAVED, job_id=job["id"], source=source, url=url, website=bool(website_text),
            chars=len(job["text"]), **header)
    return JobRead(job, header, errors, warnings)


def confirm_job(ws: Workspace, job_id: int, *, title: str, company: str, location: str) -> dict:
    job = jobs.JobStore(ws.db_path).confirm(job_id, title=title, company=company, location=location)
    AuditLog(ws.audit_path).log(audit.JOB_CONFIRMED, job_id=job_id, title=title, company=company,
                                location=location)
    return job


def run_analysis(ws: Workspace, job_id: int, *, provider: str | None = None) -> dict:
    """Run Cassidy's analysis on a confirmed job and the active resume; save it."""
    from src.cassidy.analyze import AnalysisError

    try:
        return _run_analysis(ws, job_id, provider=provider)
    except Exception as exc:
        # Model-call failures are already logged by llm.complete; this also
        # records failures that happen before any model call.
        AuditLog(ws.audit_path).log(audit.ANALYSIS_ERROR, job_id=job_id, provider=provider,
                                    error=f"{type(exc).__name__}: {exc}"[:500])
        if not isinstance(exc, (AnalysisError, ValueError, RuntimeError)):
            raise AnalysisError(f"Unexpected error: {type(exc).__name__}: {exc}") from exc
        raise


def _run_analysis(ws: Workspace, job_id: int, *, provider: str | None = None) -> dict:
    from src.cassidy.analyze import AnalysisError, analyze

    store = jobs.JobStore(ws.db_path)
    job = store.get(job_id)
    if job is None or not job["confirmed_at"]:
        raise AnalysisError("Confirm the job on the Intake tab first.")
    resume = ResumeStore(ws.db_path, ws.resumes_dir).active()
    if resume is None:
        raise AnalysisError("No active resume. Import one on the Intake tab first.")
    log = AuditLog(ws.audit_path)
    run = analyze(job, resume["text"], ProfileStore(ws.db_path), audit=log, provider=provider, job_id=job_id)
    aid = store.save_analysis(job_id=job_id, resume_id=resume["id"], provider=run.provider, model=run.model,
                              result=run.result, checks=run.checks)
    log.log(audit.ANALYSIS_SAVED, analysis_id=aid, job_id=job_id, resume_id=resume["id"],
            provider=run.provider, attempts=run.attempts)
    return store.latest_analysis(job_id, resume["id"])
