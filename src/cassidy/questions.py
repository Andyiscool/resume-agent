"""Cassidy's "Check with me" questions and what happens to the answers.

Generation (one model call, then rules enforced in code)
- The model proposes questions from the saved analysis: one per gap skill,
  per hidden requirement about the user's own experience, and per unclear
  skill, plus non-skill questions (on call, location, ...) and open questions.
- Code then: splits any question that joins two skills; drops skills already
  in a profile list or under other answers, and skills the resume already
  shows; builds the wording ("What is your experience with X?"); checks the
  "What" choices claim no number, result or scale; builds the "Where" options
  from roles and projects found in the resume; orders the questions by
  importance with open questions last.

Saving (all in code)
- Hands-on -> hands-on list with where/what exactly as picked (blank =
  skills list only); Studied only / Will learn / No -> those lists. A skill
  is moved, never duplicated.
- Non-skill and open answers -> other answers; job-specific ones carry the
  company name and date.
- Skipped skill questions count as "no" for this job only and are not saved.
  Skipped open (and non-skill) questions go to not-given-yet.
- The Stage 2 checks are re-run with the new answers.
- One interview sentence per Studied-only answer and one cover-letter
  sentence per Will-learn answer; each is verified against the resume and
  saved answers and dropped if it uses anything else.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path

import jsonschema

from src.cassidy import analyze as az
from src.common.audit import AuditLog
from src.common.profile import ProfileStore, connect, same_skill
from src.common.prompt_export import export_prompt

QUESTIONS_ASKED = "questions_asked"
ANSWERS_SAVED = "answer_saved"
SENTENCE_CHECK = "sentence_check"

LEVEL_A = "A. Hands-on (I used it in a job or project)"
LEVEL_B = "B. Studied only (course or certification prep, or learning it now)"
LEVEL_C = "C. Will learn"
LEVEL_D = "D. No"
LEVEL_OPTIONS = (LEVEL_A, LEVEL_B, LEVEL_C, LEVEL_D)
LEVEL_TO_LIST = {LEVEL_A: "hands_on", LEVEL_B: "studied_only", LEVEL_C: "will_learn", LEVEL_D: "no_skills"}

WHERE_PERSONAL = "Personal or self-study project"
WHERE_ELSE = "Somewhere else"
WHAT_ELSE = "Something else"

GENERIC_WHAT = ["Followed a guide or tutorial to try it", "Used it for a small task", "Used it regularly"]

# A "What" choice may not claim a result, a number or a scale.
_CLAIM = re.compile(
    r"\d|%|\$|\b(one|two|three|four|five|six|seven|eight|nine|ten|dozens?|hundreds?|thousands?|millions?)\b|"
    r"\b(increas|reduc|improv|sav|cut|boost|grew|grow|doubl|tripl|optimi[sz]|accelerat)\w*|"
    r"\b(large|enterprise|company-?wide|organi[sz]ation-?wide|global|production-?scale|at scale|"
    r"high-?traffic|mission-?critical|led|lead|managed a team|mentor\w*|architect\w*|expert)\b",
    re.I,
)

# ------------------------------------------------------------------ schema
_str = {"type": "string"}
QUESTION_SCHEMA: dict = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["resume_roles", "questions"],
    "properties": {
        "resume_roles": {"type": "array", "items": _str},
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["kind", "subject", "requirement", "importance"],
                "properties": {
                    "kind": {"enum": ["skill", "choice", "open"]},
                    "subject": _str,
                    "example": _str,
                    "question": _str,
                    "choices": {"type": "array", "items": _str},
                    "what_choices": {"type": "array", "items": _str},
                    "where_order": {"type": "array", "items": _str},
                    "requirement": _str,
                    "importance": {"type": "integer", "minimum": 1, "maximum": 5},
                    "job_specific": {"type": "boolean"},
                },
            },
        },
    },
}

SENTENCE_SCHEMA: dict = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["sentences"],
    "properties": {
        "sentences": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["skill", "kind", "sentence", "facts_used"],
                "properties": {
                    "skill": _str,
                    "kind": {"enum": ["interview", "cover_letter"]},
                    "sentence": _str,
                    "facts_used": {"type": "array", "items": _str},
                },
            },
        },
    },
}


def _validator(schema: dict):
    def run(obj: dict) -> list[str]:
        v = jsonschema.Draft202012Validator(schema)
        errs = sorted(v.iter_errors(obj), key=lambda e: list(e.path))
        return [f"{'/'.join(str(p) for p in e.path) or '(root)'}: {e.message}" for e in errs[:15]]
    return run


QUESTION_ROLE = """You are Cassidy, a career advisor, preparing one "Check with me" form for the user.

Follow the user's RULES above. Using only the ANALYSIS, RESUME and PROFILE below, propose questions:
- kind "skill": one for each skill, tool or framework behind a gap (partial or no match), each hidden
  requirement about the user's own experience, and any skill where it is unclear whether the user has it.
  Exactly ONE skill per question: never join two with "or", "/" or a comma; split them instead.
  "subject" is the plain skill name; "example" is a short example of what counts (e.g. "writing a Dockerfile
  and running a container"). "what_choices": two to four short, modest, realistic things someone might have
  done with that skill, from basic to more involved. They must not claim a result, a number or a scale.
  "where_order": the names from WHERE OPTIONS, most likely first.
- Do not ask about anything already in the PROFILE lists or other answers, or that the RESUME already shows.
- kind "choice": a non-skill question (on call, location, travel, schedule, team size...) with "question"
  (one line) and 2-5 fitting "choices". Set job_specific true when the answer only applies to this job
  (such as relocating for it).
- kind "open": only where choices cannot answer; "question" is one line.
- "requirement": the requirement the question is for. "importance": 5 = matters most for the role.
- "resume_roles": job titles and project names exactly as written in the RESUME.

Reply with one JSON object only, no prose and no code fences, matching this JSON schema:
"""

SENTENCE_ROLE = """You are Cassidy, a career advisor. Write short sentences the user can say or write.

Follow the user's RULES above. For each skill under STUDIED ONLY write one interview sentence (kind
"interview") naming what the user studied and the closest thing they have done. For each skill under WILL
LEARN write one cover-letter sentence (kind "cover_letter") saying they will learn it, tied to the closest
thing they have done. Use ONLY facts in the RESUME and SAVED ANSWERS: no new employers, tools, numbers or
results. In "facts_used", copy each fact you used word for word from the RESUME or SAVED ANSWERS.

Reply with one JSON object only, no prose and no code fences, matching this JSON schema:
"""


# ------------------------------------------------------------------ resume roles
_HEADING_ROLE = re.compile(r"^(professional |work |relevant )?(experience|employment|work history|projects?|"
                           r"volunteer\w*|leadership|internships?)\b", re.I)
_DATE_TAIL = re.compile(
    r"\s*[,|–-]?\s*(\(?\b(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{4}|"
    r"\b\d{1,2}/\d{2,4}|\b(19|20)\d{2}\b|\bpresent\b|\bcurrent\b).*$", re.I)


def resume_roles(text: str) -> list[str]:
    """Role and project lines under experience/project headings, dates removed."""
    roles, in_section = [], False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        letters = re.sub(r"[^A-Za-z]", "", line)
        is_heading = (letters.isupper() and len(line) < 40) or (len(line) < 40 and line.endswith(":"))
        if is_heading or _HEADING_ROLE.match(line) and len(line) < 40:
            in_section = bool(_HEADING_ROLE.match(line.rstrip(":")))
            continue
        if not in_section or re.match(r"^[-*•▪◦]\s*", line) or len(line) > 110:
            continue
        name = re.split(r"\s{2,}|\t", line)[0]
        name = _DATE_TAIL.sub("", name).strip(" ,|–-")
        if name and name not in roles and len(name.split()) >= 2:
            roles.append(name)
    return roles


# ------------------------------------------------------------------ building questions
def split_joined(subject: str) -> list[str]:
    """'Docker or Kubernetes' -> ['Docker', 'Kubernetes']; 'CI/CD' stays whole."""
    parts = re.split(r"\s+(?:and/or|or)\s+|\s*,\s*|\s*;\s*", subject.strip())
    out = []
    for p in parts:
        bits = p.split("/")
        if len(bits) > 1 and all(len(b.strip()) >= 4 for b in bits):
            out.extend(b.strip() for b in bits)
        else:
            out.append(p.strip())
    return [re.sub(r"^(?:and|or)\s+", "", o).strip() for o in out if o.strip()]


def _profile_names(store: ProfileStore) -> list[str]:
    names = [h["skill"] for h in store.hands_on()]
    for fn in (store.studied_only, store.will_learn, store.no_skills):
        names += fn()
    return names


def already_known(skill: str, store: ProfileStore, resume_text: str) -> str | None:
    """Why ``skill`` must not be asked, or None."""
    aliases = az.skill_aliases(skill)
    for name in _profile_names(store):
        theirs = az.skill_aliases(name)
        if same_skill(name, skill) or any(a.lower() == t.lower() for a in aliases for t in theirs):
            return f"already in your profile as '{name}'"
    for a in store.other_answers():
        if a["topic"] and any(az._mentions(al, a["topic"]) for al in aliases):
            return f"already answered under '{a['topic']}'"
    if any(az._mentions(al, resume_text) for al in aliases):
        return "your resume already shows it"
    return None


def _topic_answered(topic: str, store: ProfileStore) -> bool:
    t = topic.strip().lower()
    return any(a["topic"] and (a["topic"].lower() == t or az._mentions(a["topic"], topic)
                               or az._mentions(topic, a["topic"])) for a in store.other_answers())


def _one_line(s: str, limit: int = 200) -> str:
    return re.sub(r"\s+", " ", s or "").strip()[:limit]


def modest_choices(choices: list[str]) -> tuple[list[str], list[str]]:
    """Keep 2-4 choices that claim no number, result or scale; else use generic ones."""
    kept, dropped = [], []
    for c in choices:
        c = _one_line(c, 90).rstrip(".")
        if not c or c.lower() == WHAT_ELSE.lower():
            continue
        (dropped if _CLAIM.search(c) else kept).append(c)
    kept = list(dict.fromkeys(kept))[:4]
    if len(kept) < 2:
        kept = GENERIC_WHAT[:]
    return kept, dropped


def build_questions(proposed: dict, *, store: ProfileStore, resume_text: str) -> tuple[list[dict], dict]:
    """Turn the model's proposal into the final, ordered question list."""
    roles = resume_roles(resume_text)
    for r in proposed.get("resume_roles", []):
        r = _one_line(r, 110)
        if r and r not in roles and az.quote_in_text(r, resume_text):
            roles.append(r)
    report = {"skipped": [], "split": [], "dropped_choices": [], "roles": roles}
    seen: list[str] = []
    out: list[dict] = []
    for idx, q in enumerate(proposed["questions"]):
        kind = q["kind"]
        base = {"requirement": _one_line(q["requirement"], 300), "importance": q["importance"], "order": idx,
                "job_specific": bool(q.get("job_specific"))}
        if kind == "skill":
            parts = split_joined(q["subject"])
            if len(parts) > 1:
                report["split"].append({"from": q["subject"], "to": parts})
            for skill in parts:
                skill = _one_line(skill, 60)
                why = already_known(skill, store, resume_text)
                if any(same_skill(skill, s) for s in seen):
                    why = "asked once already"
                if why:
                    report["skipped"].append({"subject": skill, "reason": why})
                    continue
                seen.append(skill)
                others = [p for p in parts if p != skill]
                choices = [c for c in q.get("what_choices", [])
                           if not any(az._mentions(o, c) for o in others)]
                what, dropped = modest_choices(choices)
                report["dropped_choices"] += dropped
                order = [r for r in q.get("where_order", []) if r in roles]
                example = _one_line(q.get("example", ""), 120).rstrip(".")
                if any(az._mentions(o, example) for o in others):
                    example = ""
                text = f"What is your experience with {skill}?"
                out.append({**base, "kind": "skill", "subject": skill, "example": example, "text": text,
                            "where_options": [*order, *(r for r in roles if r not in order),
                                              WHERE_PERSONAL, WHERE_ELSE],
                            "what_options": [*what, WHAT_ELSE]})
        else:
            topic = _one_line(q["subject"], 80)
            if _topic_answered(topic, store):
                report["skipped"].append({"subject": topic, "reason": "already in your other answers"})
                continue
            text = _one_line(q.get("question") or topic)
            choices = [_one_line(c, 120) for c in q.get("choices", []) if _one_line(c)]
            if kind == "choice" and len(choices) >= 2:
                out.append({**base, "kind": "choice", "subject": topic, "text": text,
                            "choices": list(dict.fromkeys(choices))[:6]})
            else:
                out.append({**base, "kind": "open", "subject": topic, "text": text})

    out.sort(key=lambda q: (q["kind"] == "open", -q["importance"], q["order"]))
    for n, q in enumerate(out, 1):
        q["id"] = f"q{n}"
        q["number"] = n
    return out, report


# ------------------------------------------------------------------ store
SCHEMA = """
CREATE TABLE IF NOT EXISTS question_sets (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL,
    analysis_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    questions TEXT NOT NULL,
    report TEXT NOT NULL,
    submitted_at TEXT,
    answers TEXT,
    outcome TEXT
);
"""


class QuestionStore:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        with connect(self.db_path) as conn:
            conn.executescript(SCHEMA)

    def add(self, job_id: int, analysis_id: int, questions: list[dict], report: dict) -> int:
        conn = connect(self.db_path)
        try:
            with conn:
                cur = conn.execute(
                    "INSERT INTO question_sets (job_id, analysis_id, created_at, questions, report) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (job_id, analysis_id, datetime.now().isoformat(timespec="seconds"),
                     json.dumps(questions), json.dumps(report)))
                return int(cur.lastrowid)
        finally:
            conn.close()

    def submit(self, set_id: int, answers: dict, outcome: dict) -> None:
        conn = connect(self.db_path)
        try:
            with conn:
                conn.execute("UPDATE question_sets SET submitted_at = ?, answers = ?, outcome = ? WHERE id = ?",
                             (datetime.now().isoformat(timespec="seconds"), json.dumps(answers),
                              json.dumps(outcome), set_id))
        finally:
            conn.close()

    def _decode(self, row) -> dict:
        d = dict(row)
        for k in ("questions", "report", "answers", "outcome"):
            d[k] = json.loads(d[k]) if d[k] else None
        return d

    def get(self, set_id: int) -> dict | None:
        conn = connect(self.db_path)
        try:
            row = conn.execute("SELECT * FROM question_sets WHERE id = ?", (set_id,)).fetchone()
        finally:
            conn.close()
        return self._decode(row) if row else None

    def latest(self, job_id: int) -> dict | None:
        conn = connect(self.db_path)
        try:
            row = conn.execute("SELECT * FROM question_sets WHERE job_id = ? ORDER BY id DESC LIMIT 1",
                               (job_id,)).fetchone()
        finally:
            conn.close()
        return self._decode(row) if row else None

    def skipped_for_job(self, job_id: int) -> list[str]:
        """Skills skipped on this job's forms: "no" for this job only."""
        conn = connect(self.db_path)
        try:
            rows = conn.execute("SELECT outcome FROM question_sets WHERE job_id = ? AND outcome IS NOT NULL",
                                (job_id,)).fetchall()
        finally:
            conn.close()
        out: list[str] = []
        for r in rows:
            out += json.loads(r["outcome"]).get("skipped_skills", [])
        return list(dict.fromkeys(out))


# ------------------------------------------------------------------ generation
def analysis_block(result: dict) -> str:
    rows = "\n".join(
        f"- [{r['rating']}] {r['requirement']}"
        + (f" | support: {r.get('resume_quote') or r.get('saved_answer')}"
           if r.get("resume_quote") or r.get("saved_answer") else "")
        for r in result["requirements_table"])
    hidden = "\n".join(f"- {h['requirement']} (implied by: {h['implied_by']})"
                       for h in result["hidden_requirements"]) or "- (none)"
    gaps = "\n".join(f"- {g['requirement']}: closest {g['closest_experience']}" for g in result["gaps"]) or "- (none)"
    return f"Requirements:\n{rows}\n\nHidden requirements:\n{hidden}\n\nGaps:\n{gaps}"


def generate_questions(job: dict, analysis: dict, resume_text: str, store: ProfileStore, *,
                       audit: AuditLog, provider: str | None = None) -> tuple[list[dict], dict]:
    rules = store.sections().get("RULES", "").strip()
    if not rules:
        raise az.AnalysisError("No RULES section is stored. Import your prompt file on the Profile tab first.")
    roles = resume_roles(resume_text)
    system = f"RULES\n{rules}\n\n{QUESTION_ROLE}{json.dumps(QUESTION_SCHEMA, separators=(',', ':'))}"
    user = "\n\n".join([
        f"JOB: {job.get('title') or 'not stated'} at {job.get('company') or 'not stated'}",
        f"ANALYSIS\n<<<\n{analysis_block(analysis['result'])}\n>>>",
        "WHERE OPTIONS\n" + ("\n".join(f"- {r}" for r in roles) or "- (none found)"),
        f"RESUME\n<<<\n{resume_text}\n>>>",
        f"PROFILE\n<<<\n{az._profile_block(store)}\n>>>",
    ])
    proposed, _, _ = az.ask_json(system, user, _validator(QUESTION_SCHEMA), audit=audit, provider=provider,
                                 purpose="questions", log={"job_id": job["id"]})
    return build_questions(proposed, store=store, resume_text=resume_text)


# ------------------------------------------------------------------ answers
def _picked(values: list[str] | None, other_label: str, other_text: str) -> list[str]:
    out = [v for v in (values or []) if v != other_label]
    if other_label in (values or []) and other_text.strip():
        out.append(_one_line(other_text, 120))
    return out


def apply_answers(questions: list[dict], answers: dict, store: ProfileStore, job: dict) -> dict:
    """Save answers to the profile store. Returns what was saved, skipped and moved."""
    today = date.today().isoformat()
    company = job.get("company") or job.get("title") or f"job #{job['id']}"
    saved, skipped_skills, not_given = [], [], []
    for q in questions:
        a = answers.get(q["id"]) or {}
        if q["kind"] == "skill":
            level = a.get("level")
            if level not in LEVEL_TO_LIST:
                skipped_skills.append(q["subject"])
                continue
            target = LEVEL_TO_LIST[level]
            where = what = []
            if target == "hands_on":
                where = _picked(a.get("where"), WHERE_ELSE, a.get("where_other", ""))
                what = _picked(a.get("what"), WHAT_ELSE, a.get("what_other", ""))
            change = store.set_skill(q["subject"], target, where, what)
            change.update(question=q["id"], where=where, what=what,
                          skills_list_only=target == "hands_on" and (not where or not what))
            saved.append(change)
        else:
            value = (a.get("choice") if q["kind"] == "choice" else a.get("text")) or ""
            value = _one_line(value, 300)
            topic = q["subject"] + (f" ({company}, {today})" if q.get("job_specific") else "")
            if not value:
                ctx = f"{company}, {today}" if q.get("job_specific") else "Not given yet"
                if store.add_not_given(q["subject"], ctx):
                    not_given.append(q["subject"])
                continue
            action = store.set_other_answer(topic, value)
            saved.append({"question": q["id"], "topic": topic, "answer": value, "action": action})
    return {"saved": saved, "skipped_skills": skipped_skills, "not_given": not_given}


# ------------------------------------------------------------------ sentences
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9+#.&'-]*")


def verify_sentence(item: dict, *, corpus: str) -> list[str]:
    """Problems with one generated sentence; empty means it only uses known facts."""
    problems = []
    sentence = item["sentence"].strip()
    if not any(az._mentions(a, sentence) for a in az.skill_aliases(item["skill"])):
        problems.append("does not name the skill")
    facts = [f for f in item["facts_used"] if f.strip()]
    if not facts:
        problems.append("no facts listed")
    for f in facts:
        if not az.quote_in_text(f, corpus):
            problems.append(f"fact not in resume or saved answers: {f}")
    fact_text = " ".join(facts)
    for num in re.findall(r"\d+(?:[.,]\d+)?", sentence):
        if num not in fact_text:
            problems.append(f"number not in the facts: {num}")
    allowed = f"{corpus} {item['skill']}"
    for i, m in enumerate(_WORD.finditer(sentence)):
        w = m.group(0).rstrip(".'")
        prev = sentence[:m.start()].rstrip()
        sentence_start = i == 0 or prev.endswith((".", "!", "?", ":", '"'))
        if w[:1].isupper() and not sentence_start and w not in ("I", "I'm", "I've", "I'll", "I'd"):
            if not re.search(rf"(?<!\w){re.escape(w)}(?!\w)", allowed):
                problems.append(f"name not in resume or saved answers: {w}")
    return problems


def generate_sentences(studied: list[str], will: list[str], resume_text: str, store: ProfileStore, *,
                       audit: AuditLog, provider: str | None = None, job_id: int | None = None) -> dict:
    """Generate, verify in code and keep only sentences that pass."""
    if not studied and not will:
        return {"kept": [], "dropped": []}
    rules = store.sections().get("RULES", "").strip()
    saved_answers = export_prompt(store)
    system = f"RULES\n{rules}\n\n{SENTENCE_ROLE}{json.dumps(SENTENCE_SCHEMA, separators=(',', ':'))}"
    user = "\n\n".join([
        "STUDIED ONLY\n" + ("\n".join(f"- {s}" for s in studied) or "- (none)"),
        "WILL LEARN\n" + ("\n".join(f"- {s}" for s in will) or "- (none)"),
        f"RESUME\n<<<\n{resume_text}\n>>>",
        f"SAVED ANSWERS\n<<<\n{saved_answers}\n>>>",
    ])
    obj, _, _ = az.ask_json(system, user, _validator(SENTENCE_SCHEMA), audit=audit, provider=provider,
                            purpose="sentences", log={"job_id": job_id})
    corpus = f"{resume_text}\n{saved_answers}"
    wanted = {**{s.lower(): ("interview", s) for s in studied}, **{s.lower(): ("cover_letter", s) for s in will}}
    kept, dropped, done = [], [], set()
    for item in obj["sentences"]:
        key = next((k for k in wanted if same_skill(k, item["skill"])), None)
        problems = verify_sentence(item, corpus=corpus)
        if key is None:
            problems.append("not one of the skills asked for")
        elif wanted[key][0] != item["kind"]:
            problems.append(f"should be a {wanted[key][0]} sentence")
        elif key in done:
            problems.append("a second sentence for the same skill")
        entry = {"skill": wanted[key][1] if key else item["skill"], "kind": item["kind"],
                 "sentence": _one_line(item["sentence"], 400), "facts_used": item["facts_used"]}
        if problems:
            dropped.append({**entry, "problems": problems})
        else:
            kept.append(entry)
            done.add(key)
        audit.log(SENTENCE_CHECK, job_id=job_id, skill=entry["skill"], sentence_kind=item["kind"], ok=not problems,
                  problems=problems)
    return {"kept": kept, "dropped": dropped}
