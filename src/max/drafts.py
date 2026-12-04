"""Drafts: Max's suggestions for one job and your decision on each.

A draft belongs to one job and one resume version. It stores every suggestion
with its status (pending, blocked, accepted, edited, rejected, restored), the
text you accepted, and the numbers you typed. The working resume is never
stored as the truth: it is rebuilt every time from the imported resume text
plus the accepted and edited suggestions, in the order you accepted them. The
imported resume (file and stored text) is never modified.

Every action here re-runs the fact gate where text could reach the resume,
writes the decision and the gate result to the audit log, and saves the draft.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from src.common import audit as A
from src.common import intake
from src.common.audit import AuditLog
from src.common.jobs import JobStore
from src.common.paths import Workspace
from src.common.profile import ProfileStore, connect
from src.common.resumes import ResumeStore
from src.max import gate
from src.max import resume_doc as rd
from src.max import suggest

PENDING, BLOCKED, ACCEPTED, EDITED, REJECTED, RESTORED = (
    "pending", "blocked", "accepted", "edited", "rejected", "restored")
APPLIED = (ACCEPTED, EDITED)

ON_RESUME = "on the resume"
AVAILABLE = "available from saved answers, not yet used"
STUDIED = "studied only"
GAP = "gap"

SCHEMA = """
CREATE TABLE IF NOT EXISTS max_drafts (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL,
    resume_id INTEGER NOT NULL,
    analysis_id INTEGER,
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    data TEXT NOT NULL,
    working_text TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class DraftError(RuntimeError):
    pass


class DraftStore:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        with connect(self.db_path) as conn:
            conn.executescript(SCHEMA)

    def create(self, *, job_id: int, resume_id: int, analysis_id: int | None, provider: str, model: str,
               data: dict, working_text: str) -> int:
        conn = connect(self.db_path)
        try:
            with conn:
                cur = conn.execute(
                    "INSERT INTO max_drafts (job_id, resume_id, analysis_id, provider, model, created_at, updated_at, "
                    "data, working_text) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (job_id, resume_id, analysis_id, provider, model or "", _now(), _now(), json.dumps(data),
                     working_text))
                return int(cur.lastrowid)
        finally:
            conn.close()

    def save(self, draft: dict, working_text: str) -> None:
        conn = connect(self.db_path)
        try:
            with conn:
                conn.execute("UPDATE max_drafts SET data = ?, working_text = ?, updated_at = ? WHERE id = ?",
                             (json.dumps(draft["data"]), working_text, _now(), draft["id"]))
        finally:
            conn.close()

    def _decode(self, row) -> dict:
        d = dict(row)
        d["data"] = json.loads(d["data"])
        return d

    def get(self, draft_id: int) -> dict | None:
        conn = connect(self.db_path)
        try:
            row = conn.execute("SELECT * FROM max_drafts WHERE id = ?", (draft_id,)).fetchone()
        finally:
            conn.close()
        return self._decode(row) if row else None

    def for_job(self, job_id: int) -> list[dict]:
        conn = connect(self.db_path)
        try:
            rows = conn.execute("SELECT * FROM max_drafts WHERE job_id = ? ORDER BY id DESC", (job_id,)).fetchall()
        finally:
            conn.close()
        return [self._decode(r) for r in rows]


# ------------------------------------------------------------------ context
class Session:
    """Everything needed to work on one draft: the resume, facts and audit log."""

    def __init__(self, ws: Workspace, draft: dict):
        self.ws, self.draft = ws, draft
        self.store = DraftStore(ws.db_path)
        self.profile = ProfileStore(ws.db_path)
        self.log = AuditLog(ws.audit_path)
        self.resume = ResumeStore(ws.db_path, ws.resumes_dir).get(draft["resume_id"])
        if self.resume is None:
            raise DraftError("The resume version this draft was made from no longer exists.")
        self.job = JobStore(ws.db_path).get(draft["job_id"]) or {"text": "", "id": draft["job_id"]}
        self.role_names = intake.resume_roles(ws, self.resume)["names"]
        self.refresh_facts()

    def refresh_facts(self) -> None:
        self.facts = gate.build_facts(self.profile, self.resume["text"], job_text=self.job["text"],
                                      key_terms=self.draft["data"]["key_terms"], role_names=self.role_names)

    @property
    def suggestions(self) -> list[dict]:
        return self.draft["data"]["suggestions"]

    def sug(self, sug_id: str) -> dict:
        s = next((x for x in self.suggestions if x["id"] == sug_id), None)
        if s is None:
            raise DraftError(f"No suggestion {sug_id} in this draft.")
        return s

    # ------------------------------------------------------------ working resume
    def working(self, exclude: str | None = None) -> tuple[rd.ResumeDoc, list[dict]]:
        """Original + applied suggestions in the order accepted. Returns (doc, conflicts)."""
        doc = self.facts.original.copy()
        conflicts = []
        applied = sorted((s for s in self.suggestions if s["status"] in APPLIED and s["id"] != exclude),
                         key=lambda s: s.get("seq", 0))
        for s in applied:
            text = s["final_text"] if s["final_text"] is not None else s["proposed"]
            ops, reasons = gate.ops_for(s, text, doc)
            trial = doc.copy()
            try:
                if reasons:
                    raise rd.EditConflict("; ".join(reasons))
                for op in ops:
                    trial.apply(op)
            except (rd.EditConflict, rd.ProtectedLineError) as exc:
                conflicts.append({"suggestion": s["id"], "reason": str(exc)})
                continue
            doc = trial
        if gate.protected_signature(doc) != gate.protected_signature(self.facts.original):
            raise DraftError("A protected line changed while rebuilding the draft.")  # never expected
        return doc, conflicts

    def working_text(self) -> str:
        return self.working()[0].render()

    def save(self, action: str) -> None:
        text = self.working_text()
        self.store.save(self.draft, text)
        counts = {st: sum(s["status"] == st for s in self.suggestions)
                  for st in (PENDING, BLOCKED, ACCEPTED, EDITED, REJECTED, RESTORED)}
        self.log.log(A.MAX_DRAFT_SAVED, draft_id=self.draft["id"], job_id=self.draft["job_id"], action=action,
                     counts=counts, working_chars=len(text))

    def _decision(self, sug: dict, action: str, **extra) -> None:
        sug["history"].append({"at": _now(), "action": action, **{k: v for k, v in extra.items() if k != "gate"}})
        self.log.log(A.MAX_DECISION, draft_id=self.draft["id"], job_id=self.draft["job_id"], suggestion=sug["id"],
                     action=action, status=sug["status"], **extra)

    def _gate(self, sug: dict, working: rd.ResumeDoc, text: str | None, stage: str) -> dict:
        result = gate.check(sug, working, self.facts, text)
        self.log.log(A.MAX_GATE, draft_id=self.draft["id"], job_id=self.draft["job_id"], suggestion=sug["id"],
                     stage=stage, text=text if text is not None else sug["proposed"], ok=result["ok"],
                     reasons=result["reasons"], warnings=result["warnings"])
        return result

    def _next_seq(self) -> int:
        self.draft["data"]["seq"] = self.draft["data"].get("seq", 0) + 1
        return self.draft["data"]["seq"]

    # ------------------------------------------------------------ decisions
    def accept(self, sug_id: str, *, save: bool = True) -> dict:
        """Run the gate again on the current working resume; apply only if it passes."""
        sug = self.sug(sug_id)
        if sug["status"] in APPLIED:
            return sug["gate"]
        working, _ = self.working(exclude=sug_id)
        result = self._gate(sug, working, None, "before apply")
        sug["gate"] = {k: result[k] for k in ("ok", "reasons", "warnings")}
        if not result["ok"]:
            sug["status"] = BLOCKED
            self._decision(sug, "accept refused", reasons=result["reasons"])
        else:
            previous = sug["status"]
            sug["status"], sug["final_text"], sug["seq"] = ACCEPTED, None, self._next_seq()
            _, conflicts = self.working()
            if any(c["suggestion"] == sug_id for c in conflicts):
                sug["status"] = previous
                sug.pop("seq")
                raise DraftError("The edit could not be applied to the working resume.")
            self._decision(sug, "accept", text=sug["proposed"])
        if save:
            self.save(f"accept {sug_id}")
        return sug["gate"]

    def edit(self, sug_id: str, text: str) -> dict:
        """Check your version with the gate; it is applied only if it passes."""
        sug = self.sug(sug_id)
        text = text.strip()
        if sug["type"] not in gate.TEXT_TYPES:
            raise DraftError(f"A {sug['type']} has no text to edit.")
        working, _ = self.working(exclude=sug_id)
        result = self._gate(sug, working, text, "edited")
        if result["ok"]:
            sug["status"], sug["final_text"], sug["seq"] = EDITED, text, self._next_seq()
            sug["gate"] = {k: result[k] for k in ("ok", "reasons", "warnings")}
            sug.pop("edit_attempt", None)
            self._decision(sug, "edit", text=text, original=sug["proposed"])
        else:
            sug["edit_attempt"] = {"text": text, "reasons": result["reasons"]}
            self._decision(sug, "edit refused", text=text, reasons=result["reasons"])
        self.save(f"edit {sug_id}")
        return result

    def reject(self, sug_id: str) -> None:
        sug = self.sug(sug_id)
        sug["status"] = REJECTED
        sug.pop("seq", None)
        self._decision(sug, "reject")
        self.save(f"reject {sug_id}")

    def undo(self, sug_id: str) -> None:
        """Take back an accept, edit or reject; the suggestion is pending again."""
        sug = self.sug(sug_id)
        before = sug["status"]
        sug["status"] = PENDING if sug["gate"]["ok"] else BLOCKED
        sug["final_text"] = None
        sug.pop("seq", None)
        self._decision(sug, "undo", was=before)
        self.save(f"undo {sug_id}")

    def restore(self, sug_id: str) -> None:
        """Bring back the lines a cut or merge removed."""
        sug = self.sug(sug_id)
        if sug["type"] not in (gate.CUT, gate.MERGE) or sug["status"] not in APPLIED:
            raise DraftError("Only an applied cut or merge can be restored.")
        sug["status"] = RESTORED
        sug.pop("seq", None)
        self._decision(sug, "restore", lines=[t["text"] for t in sug["targets"]])
        self.save(f"restore {sug_id}")

    def accept_all(self) -> dict:
        """Accept every pending suggestion that passes the gate now, in order."""
        done, refused = [], []
        for sug in self.suggestions:
            if sug["status"] == PENDING and sug["gate"]["ok"]:
                (done if self.accept(sug["id"], save=False)["ok"] else refused).append(sug["id"])
        self.log.log(A.MAX_DECISION, draft_id=self.draft["id"], job_id=self.draft["job_id"], action="accept all",
                     accepted=done, refused=refused)
        self.save("accept all")
        return {"accepted": done, "refused": refused}

    def recheck(self) -> dict:
        """Run the gate again on every pending and blocked suggestion (after your profile changed)."""
        self.refresh_facts()
        working, _ = self.working()
        moved = []
        for sug in self.suggestions:
            if sug["status"] not in (PENDING, BLOCKED):
                continue
            result = self._gate(sug, working, None, "recheck")
            new = PENDING if result["ok"] else BLOCKED
            if new != sug["status"]:
                moved.append({"suggestion": sug["id"], "from": sug["status"], "to": new})
            sug["status"] = new
            sug["gate"] = {k: result[k] for k in ("ok", "reasons", "warnings")}
        self.save("recheck")
        return {"moved": moved}

    def save_figure(self, sug_id: str, value: str) -> str:
        """Save a number you typed to your profile (other answers) so the gate allows it."""
        sug = self.sug(sug_id)
        value = " ".join(value.split())
        if not value:
            raise DraftError("Type the number first.")
        line = line_of(sug)
        topic = f"Number for '{line[:70]}'"
        action = self.profile.set_other_answer(topic, value)
        self.draft["data"].setdefault("figures", {})[sug_id] = value
        self.log.log(A.MAX_FIGURE_SAVED, draft_id=self.draft["id"], job_id=self.draft["job_id"], suggestion=sug_id,
                     topic=topic, value=value, action=action)
        self.refresh_facts()
        self.save(f"figure {sug_id}")
        return topic

    # ------------------------------------------------------------ views
    def removed(self) -> list[dict]:
        """Lines cut or merged away in the working resume, each with its reason."""
        _, conflicts = self.working()
        bad = {c["suggestion"] for c in conflicts}
        out = []
        for s in sorted((s for s in self.suggestions if s["status"] in APPLIED and s["id"] not in bad),
                        key=lambda s: s.get("seq", 0)):
            if s["type"] == gate.CUT:
                out.append({"suggestion": s["id"], "line": s["targets"][0]["text"], "section": s["section"],
                            "entry": s["entry_name"], "why": s["reason"], "kind": "cut"})
            elif s["type"] == gate.MERGE:
                merged = s["final_text"] if s["final_text"] is not None else s["proposed"]
                for t in s["targets"]:
                    out.append({"suggestion": s["id"], "line": t["text"], "section": s["section"],
                                "entry": s["entry_name"], "why": f"Merged into: {merged}", "kind": "merge"})
        return out

    def numbers_wanted(self) -> list[dict]:
        figures = self.draft["data"].get("figures", {})
        return [{"suggestion": s["id"], "line": line_of(s), "question": s["number_wanted"],
                 "value": figures.get(s["id"], "")}
                for s in self.suggestions if s["number_wanted"] and s["status"] != REJECTED]

    def coverage(self) -> list[dict]:
        return keyword_coverage(self.draft["data"]["key_terms"], self.working()[0], self.facts)


def line_of(sug: dict) -> str:
    if sug.get("final_text"):
        return sug["final_text"]
    if sug["proposed"]:
        return sug["proposed"]
    return sug["targets"][0]["text"] if sug["targets"] else ""


def keyword_coverage(terms: list[str], working: rd.ResumeDoc, facts: gate.Facts) -> list[dict]:
    """Each key term: on the resume, available from saved answers, studied only, or a gap.
    A term is only ever "on the resume" when the fact gate allows it there."""
    text = working.render()
    rows = []
    for term in terms:
        hits = facts.blocked_hits(term)
        if hits:
            table = hits[0][1]
            rows.append({"term": term, "status": STUDIED if table == "studied_only" else GAP,
                         "detail": f"on your {gate.LIST_LABEL[table]} list; never on the resume"})
            continue
        allowed = not gate.check_text(term, "skills", None, facts)
        hands = facts.hands_for(term)
        if allowed and gate.mentions(term, text):
            rows.append({"term": term, "status": ON_RESUME, "detail": ""})
        elif allowed and hands:
            h = hands[0]
            detail = "skills list only" if ProfileStore.is_skills_list_only(h) else \
                f"{h['skill']}: {h['where_used']}; {h['what_did']}"
            rows.append({"term": term, "status": AVAILABLE, "detail": detail})
        elif allowed and gate.mentions(term, facts.resume_text):
            rows.append({"term": term, "status": GAP, "detail": "in your imported resume, but cut from this draft"})
        else:
            rows.append({"term": term, "status": GAP, "detail": "not in your resume or saved answers"})
    return rows


# ------------------------------------------------------------------ creating
def create_draft(ws: Workspace, job_id: int, *, provider: str | None = None) -> dict:
    """Ask Max for suggestions on the job's latest analysis, gate them and save a new draft."""
    job, resume, analysis = intake._context(ws, job_id)
    log = AuditLog(ws.audit_path)
    profile = ProfileStore(ws.db_path)
    roles = intake.resume_roles(ws, resume)["names"]
    made = suggest.generate(job, analysis, resume["text"], profile, role_names=roles, audit=log, provider=provider)
    data = {"suggestions": made["suggestions"], "key_terms": made["key_terms"], "figures": {}, "seq": 0}
    store = DraftStore(ws.db_path)
    draft_id = store.create(job_id=job_id, resume_id=resume["id"], analysis_id=analysis["id"],
                            provider=made["provider"], model=made["model"], data=data, working_text=resume["text"])
    facts = gate.build_facts(profile, resume["text"], job_text=job["text"], key_terms=made["key_terms"],
                             role_names=roles)
    suggest.gate_suggestions(data["suggestions"], facts, audit=log, job_id=job_id, draft_id=draft_id)
    draft = store.get(draft_id)
    draft["data"] = data
    session = Session(ws, draft)
    session.save("created")
    return store.get(draft_id)


def open_session(ws: Workspace, draft_id: int) -> Session:
    draft = DraftStore(ws.db_path).get(draft_id)
    if draft is None:
        raise DraftError("That draft no longer exists.")
    return Session(ws, draft)
