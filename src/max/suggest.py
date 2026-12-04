"""Max's suggestions: one model call, then everything else in code.

1. The model gets the job post, Cassidy's checked analysis, the active resume
   (split into sections, roles, projects and their lines), and the profile
   (hands-on skills with Where and What, the never-on-resume lists, other
   answers). Your stored RULES text is the start of its system prompt, followed
   by Max's writing rules.
2. It must reply with JSON matching :data:`SCHEMA`; an invalid reply is retried
   once with the errors.
3. Code then resolves each target line to the exact line in the resume (no
   match means the suggestion is blocked), puts suggestions that support the
   five strongest overlaps first, keeps only key terms that appear in the job
   post, and runs the fact gate (:mod:`src.max.gate`) on every suggestion.
4. Every suggestion and every gate result is written to the audit log.
"""
from __future__ import annotations

import json
import re

import jsonschema

from src.cassidy import analyze as az
from src.common.audit import MAX_GATE, MAX_SUGGESTION, AuditLog
from src.common.profile import ProfileStore
from src.max import gate
from src.max import resume_doc as rd

AGENT = "max"
SECTIONS = ("summary", "skills", "experience", "projects")

_str = {"type": "string"}
SCHEMA: dict = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["suggestions", "key_terms"],
    "properties": {
        "key_terms": {"type": "array", "items": _str},
        "suggestions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["type", "section", "target_lines", "target_entry", "proposed", "requirement",
                             "evidence", "reason"],
                "properties": {
                    "type": {"enum": list(gate.TYPES)},
                    "section": {"enum": list(SECTIONS)},
                    "target_lines": {"type": "array", "items": _str},
                    "target_entry": _str,
                    "proposed": _str,
                    "requirement": _str,
                    "evidence": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["source", "text"],
                        "properties": {
                            "source": {"enum": ["resume", "saved answer"]},
                            "text": _str,
                            "skill": _str,
                            "where": _str,
                            "what": _str,
                        },
                    },
                    "reason": _str,
                    "weaker_than_keyword": _str,
                    "number_wanted": _str,
                },
            },
        },
    },
}

ROLE = """You are Max, a resume editor. You suggest line-by-line edits to the user's own resume for one job.
The user decides on every edit; you never change the resume yourself.

Follow the user's RULES above. Max's writing rules:
- Use only facts from the RESUME or the SAVED ANSWERS. Never invent employers, titles, dates, tools, metrics or
  outcomes.
- Start each bullet with a strong past-tense verb (present tense for a current role). One or two lines per
  bullet. No filler adjectives.
- Mirror the job post's wording only where it is true for the user, and never copy whole phrases from it.
- If what the user described is weaker than the job's keyword, write what they described and explain the
  difference in "weaker_than_keyword".
- If a bullet would be stronger with a number the user has not given, do not guess it: leave the number out
  and ask for it in "number_wanted" (one short question).

What to suggest:
- First, edits that bring out the FIVE STRONGEST OVERLAPS, and "reorder" suggestions that put the bullets
  behind them first in their role.
- For each HANDS-ON skill with a Where and a What, you may "add" a bullet, but only under a role or project
  named in its Where, using only what is in its What. Never add a bullet for a skill marked "skills list only".
- "cut" or "merge" redundant bullets. Shorten roles unrelated to the job to one or two bullets.
- "cut" skills-list items this job does not use and no bullet mentions.
Never: remove or change an employer, title, date or project-name line; touch education, certifications or
publications; leave a role without a bullet that shows a result if it had one. Never use anything listed under
NEVER ON THE RESUME.

Fields:
- type: rewrite | add | merge | cut | reorder.
- section: summary | skills | experience | projects.
- target_lines: lines copied character for character from the RESUME (a skills item is one entry of a skills
  line). rewrite and cut: exactly one. merge: two or more from the same role. reorder: the lines to put first,
  in their new order. add: [].
- target_entry: the role or project name exactly as shown after ROLE / PROJECT (required for add and reorder).
- proposed: the new line (rewrite, add, merge); "" for cut and reorder. For a skills item, just the item.
- requirement: the job requirement this supports, in the job post's words.
- evidence: source "resume" with the resume line copied exactly in "text", or source "saved answer" with the
  skill, the where and the what copied from SAVED ANSWERS (and the full saved line in "text").
- reason: one line.
- key_terms: the job post's key terms (skills, tools and duties), each copied exactly from the post.

Reply with one JSON object only, no prose and no code fences, matching this JSON schema:
"""


def _validator(obj: dict) -> list[str]:
    v = jsonschema.Draft202012Validator(SCHEMA)
    errs = sorted(v.iter_errors(obj), key=lambda e: list(e.path))
    return [f"{'/'.join(str(p) for p in e.path) or '(root)'}: {e.message}" for e in errs[:15]]


def build_system(rules: str) -> str:
    return f"RULES\n{rules.strip()}\n\n{ROLE}{json.dumps(SCHEMA, separators=(',', ':'))}"


def profile_block(store: ProfileStore) -> str:
    def bullets(items):
        items = list(items)
        return "\n".join(f"- {i}" for i in items) if items else "- (none)"

    hands = []
    for h in store.hands_on():
        line = f"{h['skill']} (where: {h['where_used'] or 'not given'}; what: {h['what_did'] or 'not given'})"
        if ProfileStore.is_skills_list_only(h):
            line += " [skills list only: never in a bullet]"
        hands.append(line)
    never = [f"{s} ({gate.LIST_LABEL[t]})" for t in ("studied_only", "will_learn", "no_skills")
             for s in store.skills(t)]
    return "\n\n".join([
        "HANDS-ON\n" + bullets(hands),
        "NEVER ON THE RESUME\n" + bullets(never),
        "OTHER ANSWERS\n" + bullets(f"{a['topic']}: {a['answer']}" for a in store.other_answers()),
        "NOTES ON PAST TEAMS\n" + bullets(f"{n['workplace']}: {n['note']}" for n in store.team_notes()),
        "NOT GIVEN YET (do not guess these)\n" + bullets(n["item"] for n in store.not_given_yet()),
    ])


def analysis_summary(result: dict) -> str:
    top = "\n".join(f"{i}. {o}" for i, o in enumerate(result.get("top_overlaps", []), 1)) or "(none)"
    rows = "\n".join(
        f"- [{r['rating']}] {r['requirement']}"
        + (f" | support: {r.get('resume_quote') or r.get('saved_answer')}"
           if r.get("resume_quote") or r.get("saved_answer") else "")
        for r in result.get("requirements_table", []))
    gaps = "\n".join(f"- {g['requirement']}: closest {g['closest_experience']}"
                     for g in result.get("gaps", [])) or "- (none)"
    return f"FIVE STRONGEST OVERLAPS\n{top}\n\nREQUIREMENTS\n{rows}\n\nGAPS\n{gaps}"


def build_user(job: dict, analysis: dict, doc: rd.ResumeDoc, store: ProfileStore) -> str:
    return "\n\n".join([
        f"JOB POST (title: {job.get('title') or 'not stated'}; company: {job.get('company') or 'not stated'})"
        f"\n<<<\n{job['text']}\n>>>",
        f"ANALYSIS (checked)\n<<<\n{analysis_summary(analysis)}\n>>>",
        f"RESUME\n<<<\n{rd.resume_listing(doc)}\n>>>",
        f"SAVED ANSWERS\n<<<\n{profile_block(store)}\n>>>",
    ])


# ------------------------------------------------------------------ normalising
def _tokens(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9+#]+", s.lower()) if len(w) > 2}


def overlap_rank(requirement: str, overlaps: list[str]) -> int:
    """Index of the strongest overlap this requirement supports (99 when none)."""
    tr = _tokens(requirement)
    for i, o in enumerate(overlaps):
        to = _tokens(o)
        if az.same_requirement(o, requirement) or (tr and to and len(tr & to) / min(len(tr), len(to)) >= 0.5):
            return i
    return 99


def key_terms(proposed: list[str], analysis: dict, job_text: str) -> list[str]:
    """Key terms from the model and the analysis, kept only when they are in the job post."""
    rows = analysis.get("requirements_table", [])
    cands = [*proposed, *(s for r in rows for s in r.get("skills", []))]
    out: list[str] = []
    for t in cands:
        t = re.sub(r"\s+", " ", t or "").strip().strip(".,;:")
        if not t or len(t) > 60 or t.lower() in (x.lower() for x in out):
            continue
        if gate.mentions(t, job_text) or az.quote_in_text(t, job_text):
            out.append(t)
    return out[:40]


def normalize(obj: dict, doc: rd.ResumeDoc, analysis: dict) -> list[dict]:
    """Turn the model's reply into suggestion records with resolved targets."""
    overlaps = analysis.get("top_overlaps", [])[:5]
    out: list[dict] = []
    for idx, s in enumerate(obj["suggestions"]):
        used: set = set()
        targets = []
        for line in s.get("target_lines", []):
            hit = doc.find_line(line, used)
            if hit:
                node, item = hit
                used.add((node.id, item))
                targets.append({"node": node.id, "item": item, "text": item if item is not None else node.text})
            else:
                targets.append({"node": None, "item": None, "text": line.strip()})
        section = s["section"]
        first = doc.node(targets[0]["node"]) if targets and targets[0]["node"] else None
        if first is not None and first.editable:
            section = "skills" if first.kind == "skills" else "summary" if first.kind == "summary" else first.section
        entry = None
        if first is not None and first.entry:
            entry = doc.entries[first.entry]
        elif s.get("target_entry"):
            entry = doc.find_entry(s["target_entry"])
        ev = {k: (v.strip() if isinstance(v, str) else v) for k, v in s["evidence"].items()}
        out.append({
            "type": s["type"],
            "section": section,
            "entry_name": entry.name if entry else s.get("target_entry", "").strip(),
            "entry_id": entry.id if entry else None,
            "targets": targets,
            "proposed": "" if s["type"] in (gate.CUT, gate.REORDER) else s["proposed"].strip(),
            "requirement": s["requirement"].strip(),
            "evidence": ev,
            "reason": re.sub(r"\s+", " ", s["reason"]).strip(),
            "weaker_than_keyword": (s.get("weaker_than_keyword") or "").strip(),
            "number_wanted": (s.get("number_wanted") or "").strip(),
            "overlap_rank": overlap_rank(s["requirement"], overlaps),
            "model_order": idx,
        })
    out.sort(key=lambda x: (x["overlap_rank"], x["model_order"]))
    for n, sug in enumerate(out, 1):
        sug["id"] = f"s{n}"
        sug["original_proposed"] = sug["proposed"]
    return out


def gate_suggestions(suggestions: list[dict], facts: gate.Facts, *, audit: AuditLog, job_id: int | None,
                     draft_id: int | None = None) -> None:
    """Run the gate on each new suggestion before it is shown; log both."""
    for sug in suggestions:
        audit.log(MAX_SUGGESTION, job_id=job_id, draft_id=draft_id, suggestion=sug["id"], type=sug["type"],
                  section=sug["section"], entry=sug["entry_name"], targets=[t["text"] for t in sug["targets"]],
                  proposed=sug["proposed"], requirement=sug["requirement"], evidence=sug["evidence"],
                  reason=sug["reason"])
        result = gate.check(sug, facts.original, facts)
        sug["gate"] = {k: result[k] for k in ("ok", "reasons", "warnings")}
        sug["status"] = "pending" if result["ok"] else "blocked"
        sug["final_text"] = None
        sug["history"] = []
        audit.log(MAX_GATE, job_id=job_id, draft_id=draft_id, suggestion=sug["id"], stage="shown",
                  ok=result["ok"], reasons=result["reasons"], warnings=result["warnings"])


def generate(job: dict, analysis: dict, resume_text: str, store: ProfileStore, *, role_names: list[str],
             audit: AuditLog, provider: str | None = None) -> dict:
    """Ask Max for suggestions and return {"suggestions", "key_terms", "provider", "model"} (not yet gated)."""
    rules = store.sections().get("RULES", "").strip()
    if not rules:
        raise az.AnalysisError("No RULES section is stored. Import your prompt file on the Profile tab first.")
    doc = rd.parse(resume_text, role_names)
    system = build_system(rules)
    user = build_user(job, analysis["result"], doc, store)
    obj, reply, _ = az.ask_json(system, user, _validator, audit=audit, provider=provider, purpose="suggestions",
                                log={"job_id": job.get("id")}, agent=AGENT)
    return {"suggestions": normalize(obj, doc, analysis["result"]),
            "key_terms": key_terms(obj["key_terms"], analysis["result"], job["text"]),
            "provider": reply.provider, "model": reply.model}
