"""Import actions used by the app: each one saves, stores and audits."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime

from src.common import audit, jobs
from src.common import resume_roles as rr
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
    resume_roles(ws, record)  # extract the employer and project names once, in code
    return record


def resume_roles(ws: Workspace, resume: dict, *, use_model: bool = False, provider: str | None = None) -> dict:
    """The stored employer/project names for ``resume``; extracted once.

    Code extraction first; the model is asked only when code finds nothing and
    ``use_model`` is set, and only names that appear in the resume are kept.
    """
    store = rr.RoleStore(ws.db_path)
    found = store.get(resume["id"])
    if found and (found["names"] or found["source"] != rr.SOURCE_NONE or not use_model):
        return found
    log = AuditLog(ws.audit_path)
    if found is None:
        names = rr.extract_roles(resume["text"])
        found = store.set(resume["id"], names, rr.SOURCE_CODE if names else rr.SOURCE_NONE)
        log.log(audit.ROLES_FOUND, resume_id=resume["id"], source=found["source"], names=names)
    if not found["names"] and use_model:
        names = rr.model_fallback(resume["text"], audit=log, provider=provider)
        found = store.set(resume["id"], names, rr.SOURCE_MODEL if names else rr.SOURCE_NONE)
        log.log(audit.ROLES_FOUND, resume_id=resume["id"], source=rr.SOURCE_MODEL, names=names)
    return found


def save_resume_roles(ws: Workspace, resume_id: int, names: list[str]) -> tuple[dict, list[str]]:
    """Save names edited on the Intake tab (renamed, removed or added)."""
    clean, notes = rr.normalize_edits(names)
    store = rr.RoleStore(ws.db_path)
    before = (store.get(resume_id) or {}).get("names", [])
    saved = store.set(resume_id, clean, rr.SOURCE_EDITED)
    AuditLog(ws.audit_path).log(audit.ROLES_EDITED, resume_id=resume_id, before=before, after=clean, notes=notes)
    return saved, notes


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


# ------------------------------------------------------------------ Check with me (Stage 3)
RECHECK_PROVIDER = "recheck"


def _context(ws: Workspace, job_id: int):
    from src.cassidy.analyze import AnalysisError

    job = jobs.JobStore(ws.db_path).get(job_id)
    if job is None or not job["confirmed_at"]:
        raise AnalysisError("Confirm the job on the Intake tab first.")
    resume = ResumeStore(ws.db_path, ws.resumes_dir).active()
    if resume is None:
        raise AnalysisError("No active resume. Import one on the Intake tab first.")
    analysis = jobs.JobStore(ws.db_path).latest_analysis(job_id, resume["id"])
    if analysis is None:
        raise AnalysisError("Run Cassidy's analysis for this job first.")
    return job, resume, analysis


def prepare_questions(ws: Workspace, job_id: int, *, provider: str | None = None) -> dict:
    """Generate and save one set of questions for the job's latest analysis."""
    from src.cassidy import questions as qs

    job, resume, analysis = _context(ws, job_id)
    log = AuditLog(ws.audit_path)
    roles = resume_roles(ws, resume, use_model=True, provider=provider)["names"]
    questions, report = qs.generate_questions(job, analysis, resume["text"], ProfileStore(ws.db_path),
                                              roles=roles, audit=log, provider=provider)
    store = qs.QuestionStore(ws.db_path)
    set_id = store.add(job_id, analysis["id"], questions, report)
    log.log(audit.QUESTIONS_ASKED, set_id=set_id, job_id=job_id, analysis_id=analysis["id"], total=len(questions),
            questions=[{"id": q["id"], "kind": q["kind"], "subject": q["subject"], "text": q["text"]}
                       for q in questions],
            skipped=report["skipped"], split=report["split"], dropped_choices=report["dropped_choices"])
    return store.get(set_id)


def submit_answers(ws: Workspace, set_id: int, answers: dict, *, provider: str | None = None) -> dict:
    """Save the answers, re-run the match checks and write the sentences."""
    from src.cassidy import analyze as az
    from src.cassidy import questions as qs

    qstore = qs.QuestionStore(ws.db_path)
    qset = qstore.get(set_id)
    if qset is None:
        raise az.AnalysisError("That question set no longer exists.")
    if qset["submitted_at"]:
        raise az.AnalysisError("These answers were already saved.")
    job, resume, analysis = _context(ws, qset["job_id"])
    log = AuditLog(ws.audit_path)
    profile = ProfileStore(ws.db_path)

    result = qs.apply_answers(qset["questions"], answers, profile, job)
    for item in result["saved"]:
        log.log(audit.ANSWER_SAVED, set_id=set_id, job_id=job["id"], **item)
    log.log(audit.ANSWERS_SUBMITTED, set_id=set_id, job_id=job["id"], total=len(qset["questions"]),
            saved=len(result["saved"]), skipped_skills=result["skipped_skills"], not_given=result["not_given"])

    # Re-run the Stage 2 checks with the new answers.
    strong = {i["skill"] for i in result["saved"]
              if i.get("level") == "hands_on" and not i.get("skills_list_only")}
    job_no = list(dict.fromkeys([*qstore.skipped_for_job(job["id"]), *result["skipped_skills"]]))
    asked = {q["id"]: q for q in qset["questions"] if q["kind"] == "skill"}
    req_skills = {asked[i["question"]]["requirement"]: i["skill"] for i in result["saved"]
                  if i.get("question") in asked and "level" in i}
    req_skills.update({q["requirement"]: q["subject"] for q in asked.values()
                       if q["subject"] in result["skipped_skills"]})
    checked, rep = az.apply_checks(az.model_output_of(analysis["result"]), resume_text=resume["text"],
                                   job_text=job["text"], website_text=job.get("website_text", ""),
                                   store=profile, job_no=job_no, strong_skills=strong,
                                   requirement_skills=req_skills)
    changes = az.rating_changes(analysis["result"], checked)
    rows = [r["requirement"] for r in checked["requirements_table"]]
    changes["other_answered"] = [
        {"requirement": asked[i["question"]]["requirement"], "skill": i["skill"], "level": i["level"],
         "skills_list_only": i.get("skills_list_only", False)}
        for i in result["saved"]
        if i.get("question") in asked and "level" in i
        and not any(az.same_requirement(asked[i["question"]]["requirement"], r) for r in rows)
    ]
    report = {**rep.as_dict(), "job_only_no": job_no}
    log.log(audit.ANALYSIS_CHECK, check="deterministic", purpose="after answers", job_id=job["id"], ok=True,
            moved_to_strong=[c["requirement"] for c in changes["moved_to_strong"]], **report)
    jstore = jobs.JobStore(ws.db_path)
    aid = jstore.save_analysis(job_id=job["id"], resume_id=resume["id"], provider=RECHECK_PROVIDER,
                               model=analysis["model"], result=checked, checks=report)
    log.log(audit.ANALYSIS_SAVED, analysis_id=aid, job_id=job["id"], resume_id=resume["id"],
            provider=RECHECK_PROVIDER, attempts=0)

    studied = [i["skill"] for i in result["saved"] if i.get("level") == "studied_only"]
    will = [i["skill"] for i in result["saved"] if i.get("level") == "will_learn"]
    sentence_error = ""
    try:
        sentences = qs.generate_sentences(studied, will, resume["text"], profile, audit=log, provider=provider,
                                          job_id=job["id"])
    except (az.AnalysisError, RuntimeError, ValueError) as exc:
        # The answers are saved either way; only the optional sentences failed.
        sentences, sentence_error = {"kept": [], "dropped": []}, str(exc)
        log.log(audit.ANALYSIS_ERROR, job_id=job["id"], purpose="sentences", error=str(exc)[:500])

    outcome = {**result, "changes": changes, "recheck_analysis_id": aid, "sentences": sentences,
               "sentence_error": sentence_error, "skipped_skills": result["skipped_skills"]}
    qstore.submit(set_id, answers, outcome)
    return qstore.get(set_id)


def export_prompt_text(ws: Workspace) -> str:
    from src.common.prompt_export import export_prompt

    store = ProfileStore(ws.db_path)
    text = export_prompt(store)
    AuditLog(ws.audit_path).log(audit.EXPORT_PROMPT, chars=len(text), counts=store.counts())
    return text
