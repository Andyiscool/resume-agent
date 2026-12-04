"""Every job you have worked on, its status, and deleting a job.

Status, from furthest along:
- finalized            you downloaded the final PDF
- edits in progress    a Max draft exists
- questions answered   Cassidy's "Check with me" form was saved
- analyzed             Cassidy's analysis exists
- saved                confirmed, not analyzed yet

Deleting a job removes the job, its analyses, question sets, Max drafts, the
finalized record and its files under exports/<job id>/. Your profile lists and
saved answers are not touched: they are not per job.
"""
from __future__ import annotations

import shutil

from src.common import audit as A
from src.common.audit import AuditLog
from src.common.jobs import JobStore
from src.common.paths import Workspace
from src.common.profile import connect

FINALIZED, EDITING, ANSWERED, ANALYZED, SAVED = (
    "finalized", "edits in progress", "questions answered", "analyzed", "saved")


def _stores(ws: Workspace):
    from src.cassidy.questions import QuestionStore
    from src.max.drafts import DraftStore
    from src.max.export import FinalStore

    return JobStore(ws.db_path), QuestionStore(ws.db_path), DraftStore(ws.db_path), FinalStore(ws.db_path)


def overview(ws: Workspace) -> list[dict]:
    from src.max.export import export_dir

    jobs, questions, drafts, finals = _stores(ws)
    rows = []
    for job in jobs.list(confirmed_only=True):
        analysis = jobs.latest_analysis(job["id"])
        qset = questions.latest(job["id"])
        job_drafts = drafts.for_job(job["id"])
        final = finals.get(job["id"])
        folder = export_dir(ws, job["id"])
        files = sorted(p for p in folder.iterdir() if p.is_file()) if folder.exists() else []
        if final:
            status = FINALIZED
        elif job_drafts:
            status = EDITING
        elif qset and qset["submitted_at"]:
            status = ANSWERED
        elif analysis:
            status = ANALYZED
        else:
            status = SAVED
        rows.append({"id": job["id"], "company": job["company"], "role": job["title"],
                     "date": job["saved_at"][:10], "status": status,
                     "analysis_id": analysis["id"] if analysis else None,
                     "draft_ids": [d["id"] for d in job_drafts], "final": final, "files": files})
    return rows


def delete_job(ws: Workspace, job_id: int) -> dict:
    """Delete a job and everything made for it (not your profile)."""
    from src.max.export import export_dir

    _stores(ws)  # make sure every table exists
    counts = {}
    conn = connect(ws.db_path)
    try:
        with conn:
            for table in ("analyses", "question_sets", "max_drafts", "job_finals"):
                counts[table] = conn.execute(f"DELETE FROM {table} WHERE job_id = ?", (job_id,)).rowcount
            counts["jobs"] = conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,)).rowcount
    finally:
        conn.close()
    folder = export_dir(ws, job_id)
    files = [p.name for p in folder.iterdir()] if folder.exists() else []
    if folder.exists():
        shutil.rmtree(folder)
    AuditLog(ws.audit_path).log(A.JOB_DELETED, job_id=job_id, counts=counts, files=files)
    return {**counts, "files": len(files)}
