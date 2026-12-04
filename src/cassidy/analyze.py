"""Cassidy's job analysis.

Flow
1. Build the prompt: the stored RULES text from the prompt file is the system
   instruction; the confirmed job text, the active resume text and the
   profile store go in the user message.
2. Ask the model for JSON, validate it against :data:`SCHEMA`, retry once
   with the validation error on invalid output, then raise
   :class:`AnalysisError`.
3. Run deterministic checks in code (:func:`apply_checks`), never by the model:
   - every quoted resume line must appear verbatim in the resume text,
     otherwise the quote is dropped and the row is marked "unverified";
   - a skill on the studied-only or will-learn list can never be rated a
     match: the row becomes "studied only" / "will learn"; a "no" skill
     becomes "no match";
   - a hands-on skill (or a saved answer such as "Driver's license") counts as
     support even if the resume file does not mention it, labelled "from saved
     answers"; a strong/partial rating with no verified support becomes "no match";
   - "years asked vs. years shown" is stated plainly when the post asks for more;
   - evidence lines for hidden requirements and culture points are checked
     against the stated source text.
4. Every model call and every check result goes to the audit log.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import jsonschema

from src.common import llm
from src.common.audit import ANALYSIS_CHECK, AuditLog
from src.common.profile import ProfileStore

AGENT = "cassidy"

STRONG, PARTIAL, NO_MATCH = "strong", "partial", "no match"
STUDIED_ONLY, WILL_LEARN = "studied only", "will learn"
MODEL_RATINGS = (STRONG, PARTIAL, NO_MATCH)
MATCH_RATINGS = (STRONG, PARTIAL)

SRC_RESUME = "resume"
SRC_SAVED = "from saved answers"
SRC_UNVERIFIED = "unverified"
SRC_NONE = "none"

FACT_SOURCES = ("job post", "website", "not stated")

_str = {"type": "string"}
_fact = {
    "type": "object",
    "required": ["value", "source"],
    "properties": {"value": _str, "source": {"enum": list(FACT_SOURCES)}},
    "additionalProperties": False,
}

SCHEMA: dict = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["stated_requirements", "bonus_items", "hidden_requirements", "day_to_day", "team",
                 "culture", "requirements_table", "top_overlaps", "gaps"],
    "properties": {
        "stated_requirements": {
            "type": "object", "additionalProperties": False, "required": ["top", "remaining"],
            "properties": {
                "top": {"type": "array", "minItems": 1, "maxItems": 8, "items": _str},
                "remaining": _str,
            },
        },
        "bonus_items": {"type": "array", "items": _str},
        "hidden_requirements": {
            "type": "array",
            "items": {
                "type": "object", "additionalProperties": False,
                "required": ["requirement", "implied_by"],
                "properties": {"requirement": _str, "implied_by": _str},
            },
        },
        "day_to_day": {"type": "array", "minItems": 1, "maxItems": 6, "items": _str},
        "team": {
            "type": "object", "additionalProperties": False,
            "required": ["reports_to", "works_with", "size", "tools"],
            "properties": {k: _fact for k in ("reports_to", "works_with", "size", "tools")},
        },
        "culture": {
            "type": "array",
            "items": {
                "type": "object", "additionalProperties": False,
                "required": ["point", "source", "evidence"],
                "properties": {"point": _str, "source": {"enum": ["job post", "website"]}, "evidence": _str},
            },
        },
        "requirements_table": {
            "type": "array", "minItems": 1,
            "items": {
                "type": "object", "additionalProperties": False,
                "required": ["requirement", "skills", "resume_quote", "rating", "years_asked", "years_shown"],
                "properties": {
                    "requirement": _str,
                    "skills": {"type": "array", "items": _str},
                    "resume_quote": _str,
                    "rating": {"enum": list(MODEL_RATINGS)},
                    "years_asked": {"type": ["number", "null"]},
                    "years_shown": {"type": ["number", "null"]},
                    "note": _str,
                },
            },
        },
        "top_overlaps": {"type": "array", "maxItems": 5, "items": _str},
        "gaps": {
            "type": "array",
            "items": {
                "type": "object", "additionalProperties": False,
                "required": ["requirement", "closest_experience", "how_it_transfers"],
                "properties": {"requirement": _str, "closest_experience": _str, "how_it_transfers": _str},
            },
        },
    },
}

ROLE = """You are Cassidy, a career advisor. You analyse one job post against one resume.

Follow the user's RULES above. In addition:
- Use only the JOB POST, COMPANY WEBSITE, RESUME and PROFILE given below. Do not add facts from memory or
  from other sources. If something is not in them, write "not stated".
- Hidden requirements are inferences: give the exact line from the job post that implies each one.
- resume_quote must be copied character for character from the RESUME (one line or part of a line), or be ""
  when nothing in the resume supports the requirement. Never paraphrase a quote.
- In "skills", list the skill or tool names the requirement is about. When a skill appears in the PROFILE,
  use the profile's exact spelling.
- Skills under "Studied only", "Will learn" or "No" in the PROFILE are not experience: never rate them strong
  or partial.
- years_asked: the years of experience the post asks for in this requirement (null if none).
  years_shown: the years the resume shows for it, worked out from its dates (null if unclear).
- culture: each point with its source ("job post" or "website") and the exact line it comes from as evidence.
- team: for each field give the value and its source; use value "not stated" and source "not stated" when the
  post and website say nothing.
- gaps: one entry for every requirement rated partial or no match, with the closest thing in the resume or
  profile and how it transfers. If there is nothing close, say so.

Reply with one JSON object only, no prose and no code fences, matching this JSON schema:
"""


class AnalysisError(RuntimeError):
    def __init__(self, message: str, raw: str = ""):
        super().__init__(message)
        self.raw = raw


# ------------------------------------------------------------------ prompt
def _profile_block(store: ProfileStore) -> str:
    def bullets(items):
        return "\n".join(f"- {i}" for i in items) or "- (none)"

    hands = [f"{h['skill']}" + (f" ({h['where_used']})" if h["where_used"] else "")
             + (f": {h['what_did']}" if h["what_did"] else "") for h in store.hands_on()]
    return "\n\n".join([
        "Hands-on (where, and what I did):\n" + bullets(hands),
        "Studied only (not experience):\n" + bullets(store.studied_only()),
        "Will learn (not experience):\n" + bullets(store.will_learn()),
        "No:\n" + bullets(store.no_skills()),
        "Notes on past teams:\n" + bullets(f"{n['workplace']}: {n['note']}" for n in store.team_notes()),
        "Other answers:\n" + bullets(f"{a['topic']}: {a['answer']}" for a in store.other_answers()),
    ])


def build_system(rules: str) -> str:
    return f"RULES\n{rules.strip()}\n\n{ROLE}{json.dumps(SCHEMA, separators=(',', ':'))}"


def build_user(job: dict, resume_text: str, store: ProfileStore) -> str:
    parts = [
        f"JOB POST (title: {job.get('title') or 'not stated'}; company: {job.get('company') or 'not stated'}; "
        f"location: {job.get('location') or 'not stated'})\n<<<\n{job['text']}\n>>>",
    ]
    if job.get("website_text"):
        parts.append(f"COMPANY WEBSITE ({job.get('website_url', '')})\n<<<\n{job['website_text'][:15000]}\n>>>")
    else:
        parts.append("COMPANY WEBSITE\n(not provided: do not use \"website\" as a source)")
    parts.append(f"RESUME\n<<<\n{resume_text}\n>>>")
    parts.append(f"PROFILE\n<<<\n{_profile_block(store)}\n>>>")
    return "\n\n".join(parts)


# ------------------------------------------------------------------ parsing
def extract_json(text: str) -> dict:
    """Pull the JSON object out of a reply (tolerates code fences / stray prose)."""
    s = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", s, re.S)
    if fence:
        s = fence.group(1).strip()
    start, end = s.find("{"), s.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object found in the reply")
    obj = json.loads(s[start:end + 1])
    if not isinstance(obj, dict):
        raise ValueError("the reply is not a JSON object")
    return obj


def validate(obj: dict) -> list[str]:
    validator = jsonschema.Draft202012Validator(SCHEMA)
    errors = sorted(validator.iter_errors(obj), key=lambda e: list(e.path))
    return [f"{'/'.join(str(p) for p in e.path) or '(root)'}: {e.message}" for e in errors[:15]]


def parse_reply(text: str) -> tuple[dict | None, list[str]]:
    try:
        obj = extract_json(text)
    except (ValueError, json.JSONDecodeError) as exc:
        return None, [f"not valid JSON: {exc}"]
    errors = validate(obj)
    return (obj, []) if not errors else (None, errors)


# ------------------------------------------------------------------ checks
def _norm(s: str) -> str:
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip()


def _strip_quote(q: str) -> str:
    q = q.strip().strip('"').strip("“”").strip()
    return re.sub(r"^[-*•]\s+", "", q)


def quote_in_text(quote: str, text: str) -> bool:
    """True when ``quote`` appears verbatim in ``text`` (whitespace and
    typographic quote/dash differences from PDF extraction are ignored)."""
    q = _norm(_strip_quote(quote))
    return bool(q) and q in _norm(text)


def skill_aliases(skill: str) -> list[str]:
    """'Network packet analysis (such as Wireshark or tcpdump)' ->
    ['Network packet analysis (such as ...)', 'Network packet analysis', 'Wireshark', 'tcpdump']."""
    out = [skill.strip()]
    base = re.sub(r"\s*\([^)]*\)", "", skill).strip()
    if base and base != skill.strip():
        out.append(base)
    for inner in re.findall(r"\(([^)]*)\)", skill):
        inner = re.sub(r"^(such as|e\.g\.,?|eg|like|incl\.?|including)\s+", "", inner.strip(), flags=re.I)
        out.extend(p.strip() for p in re.split(r",|\bor\b|\band\b|/", inner) if p.strip())
    return [a for a in dict.fromkeys(out) if a]


def _mentions(alias: str, text: str) -> bool:
    if len(alias) <= 3:  # short names like "Go" or "R": match case-sensitively as a whole word
        return re.search(rf"(?<![\w-]){re.escape(alias)}(?![\w-])", text) is not None
    return re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", text, re.I) is not None


def find_skills(skills: list[str], row: dict) -> list[str]:
    """Profile skills that this table row is about (named by the model or in the requirement text)."""
    named = {s.strip().lower() for s in row.get("skills", [])}
    hits = []
    for skill in skills:
        aliases = skill_aliases(skill)
        if any(a.lower() in named for a in aliases) or any(_mentions(a, row["requirement"]) for a in aliases):
            hits.append(skill)
    return hits


def _tokens(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9+#]+", _norm(s).lower()) if len(w) > 2}


def same_requirement(a: str, b: str) -> bool:
    """Same requirement despite small wording changes (case, punctuation, a note in brackets)."""
    na, nb = _norm(a).lower().rstrip(". "), _norm(b).lower().rstrip(". ")
    if na == nb or (min(len(na), len(nb)) > 12 and (na in nb or nb in na)):
        return True
    ta, tb = _tokens(a), _tokens(b)
    return bool(ta and tb) and len(ta & tb) / len(ta | tb) >= 0.6


@dataclass
class CheckReport:
    quotes_verified: int = 0
    quotes_unverified: list[str] = field(default_factory=list)
    blocked_ratings: list[dict] = field(default_factory=list)
    saved_answer_support: list[dict] = field(default_factory=list)
    unsupported_matches: list[dict] = field(default_factory=list)
    years_flags: list[str] = field(default_factory=list)
    evidence_not_found: list[str] = field(default_factory=list)
    dropped_website_facts: list[str] = field(default_factory=list)
    gaps_added: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def apply_checks(result: dict, *, resume_text: str, job_text: str, website_text: str,
                 store: ProfileStore, job_no: list[str] = (),
                 strong_skills: set[str] = frozenset(),
                 requirement_skills: dict[str, str] | None = None) -> tuple[dict, CheckReport]:
    """Return a checked copy of ``result`` and a report of what changed.

    ``job_no``: skills treated as "no" for this job only (skipped questions).
    ``strong_skills``: skills just confirmed hands-on with where and what; a
    requirement they support is rated strong (unless the years check objects).
    ``requirement_skills``: requirement text -> skill asked about it, so an
    answer applies to its requirement even when the wording differs.
    The unchecked model output is kept under ``model_output`` so the checks can
    be re-run later with new answers.
    """
    out = json.loads(json.dumps(result))
    out.pop("model_output", None)
    out["model_output"] = json.loads(json.dumps(out))
    rep = CheckReport()
    strong_keys = {s.lower() for s in strong_skills}
    studied, will, no = store.studied_only(), store.will_learn(), store.no_skills()
    hands = store.hands_on()
    hands_by_name = {h["skill"]: h for h in hands}
    answers = store.other_answers()

    for row in out["requirements_table"]:
        row.setdefault("note", "")
        notes = [row["note"]] if row["note"] else []
        for req, skill in (requirement_skills or {}).items():
            if same_requirement(req, row["requirement"]) and skill not in row.setdefault("skills", []):
                row["skills"].append(skill)

        # 1. quote verification
        quote = row.get("resume_quote", "").strip()
        if quote and quote_in_text(quote, resume_text):
            row["resume_quote"] = _strip_quote(quote)
            row["support_source"] = SRC_RESUME
            rep.quotes_verified += 1
        elif quote:
            rep.quotes_unverified.append(quote)
            row["resume_quote"] = ""
            row["support_source"] = SRC_UNVERIFIED
            notes.append("The quoted line is not in your resume, so it was dropped.")
        else:
            row["support_source"] = SRC_NONE

        # 2. hands-on skills from saved answers count as support
        hand_hits = find_skills(list(hands_by_name), row)
        if hand_hits and row["support_source"] != SRC_RESUME:
            h = hands_by_name[hand_hits[0]]
            row["saved_answer"] = h["skill"] + (f" ({h['where_used']})" if h["where_used"] else "") + \
                (f": {h['what_did']}" if h["what_did"] else "")
            row["support_source"] = SRC_SAVED
            if h["skill"].lower() in strong_keys and not ProfileStore.is_skills_list_only(h):
                row["rating"] = STRONG
            elif row["rating"] == NO_MATCH:
                row["rating"] = PARTIAL
            rep.saved_answer_support.append({"requirement": row["requirement"], "skill": h["skill"]})
        elif row["support_source"] != SRC_RESUME:
            answer = next((a for a in answers if a["topic"] and _mentions(a["topic"], row["requirement"])), None)
            if answer:
                row["saved_answer"] = f"{answer['topic']}: {answer['answer']}"
                row["support_source"] = SRC_SAVED
                rep.saved_answer_support.append({"requirement": row["requirement"], "answer": answer["topic"]})
            elif row["rating"] in MATCH_RATINGS:
                # Nothing verifiable supports the model's rating.
                rep.unsupported_matches.append({"requirement": row["requirement"], "from": row["rating"]})
                row["rating"] = NO_MATCH
                notes.append("Rated no match: no resume line or saved answer supports it.")

        # 3. studied-only / will-learn / no skills can never be a match
        for skills, label in ((studied, STUDIED_ONLY), (will, WILL_LEARN), (no, NO_MATCH)):
            hits = find_skills(skills, row)
            if hits:
                before = row["rating"]
                row["rating"] = label
                row["blocked_skills"] = hits
                if row["support_source"] == SRC_SAVED:
                    row["support_source"] = SRC_NONE
                    row.pop("saved_answer", None)
                notes.append(f"{', '.join(hits)} is on your '{label if label != NO_MATCH else 'no'}' list, "
                             "so it is not counted as a match.")
                rep.blocked_ratings.append({"requirement": row["requirement"], "skills": hits,
                                            "from": before, "to": label})
                break
        else:
            # Skipped on the form: "no" for this job only, unless something else supports the row.
            hits = find_skills(list(job_no), row)
            if hits and row["support_source"] not in (SRC_RESUME, SRC_SAVED):
                before = row["rating"]
                row["rating"] = NO_MATCH
                row["blocked_skills"] = hits
                notes.append(f"{', '.join(hits)} was skipped on the form, so it counts as no for this job.")
                rep.blocked_ratings.append({"requirement": row["requirement"], "skills": hits,
                                            "from": before, "to": NO_MATCH, "job_only": True})

        # 4. years asked vs. years shown
        asked, shown = row.get("years_asked"), row.get("years_shown")
        if isinstance(asked, (int, float)) and asked > 0:
            if shown is None:
                msg = f"The post asks for {asked:g}+ years; your resume does not show how many years you have."
            elif shown < asked:
                msg = f"The post asks for {asked:g}+ years; your resume shows about {shown:g}."
            else:
                msg = ""
            if msg:
                notes.append(msg)
                rep.years_flags.append(f"{row['requirement']}: {msg}")
                if row["rating"] == STRONG:
                    row["rating"] = PARTIAL
        row["note"] = " ".join(notes)

    # 5. hidden requirements and culture: evidence must be in the stated source
    for hr in out["hidden_requirements"]:
        hr["inference"] = True
        hr["line_found"] = quote_in_text(hr["implied_by"], job_text)
        if not hr["line_found"]:
            rep.evidence_not_found.append(f"hidden: {hr['implied_by']}")
    kept = []
    for c in out["culture"]:
        if c["source"] == "website" and not website_text:
            rep.dropped_website_facts.append(c["point"])
            continue
        src_text = website_text if c["source"] == "website" else job_text
        c["evidence_found"] = quote_in_text(c["evidence"], src_text)
        if not c["evidence_found"]:
            rep.evidence_not_found.append(f"culture: {c['evidence']}")
        kept.append(c)
    out["culture"] = kept
    for key, fact in out["team"].items():
        if fact["source"] == "website" and not website_text:
            rep.dropped_website_facts.append(f"team.{key}: {fact['value']}")
            out["team"][key] = {"value": "not stated", "source": "not stated"}
        elif fact["value"].strip().lower() in ("", "not stated", "unknown", "n/a"):
            out["team"][key] = {"value": "not stated", "source": "not stated"}

    # 6. every partial / no-match / blocked row needs a gap entry
    gap_reqs = {_norm(g["requirement"]).lower() for g in out["gaps"]}
    for row in out["requirements_table"]:
        if row["rating"] != STRONG and _norm(row["requirement"]).lower() not in gap_reqs:
            out["gaps"].append({
                "requirement": row["requirement"],
                "closest_experience": row.get("saved_answer") or row.get("resume_quote") or "not given by the analysis",
                "how_it_transfers": "not given by the analysis",
            })
            rep.gaps_added.append(row["requirement"])
    # Gaps for rows now rated strong are dropped; others keep their rating for display.
    ratings = {_norm(r["requirement"]).lower(): r["rating"] for r in out["requirements_table"]}
    out["gaps"] = [g for g in out["gaps"] if ratings.get(_norm(g["requirement"]).lower()) != STRONG]
    for g in out["gaps"]:
        g["rating"] = ratings.get(_norm(g["requirement"]).lower(), "")

    return out, rep


# ------------------------------------------------------------------ re-check
def model_output_of(checked: dict) -> dict:
    """The unchecked model output behind a saved analysis.

    Analyses saved before ``model_output`` existed are rebuilt from the checked
    rows: ratings changed by the checks go back to "no match" and the added
    gap placeholders are dropped, so re-running the checks never inflates them.
    """
    if "model_output" in checked:
        return json.loads(json.dumps(checked["model_output"]))
    raw = {k: json.loads(json.dumps(v)) for k, v in checked.items()}
    for row in raw["requirements_table"]:
        for key in ("support_source", "saved_answer", "blocked_skills", "note"):
            row.pop(key, None)
        if row["rating"] not in MODEL_RATINGS:
            row["rating"] = NO_MATCH
    raw["gaps"] = [{k: g[k] for k in ("requirement", "closest_experience", "how_it_transfers")}
                   for g in raw["gaps"] if g.get("how_it_transfers") != "not given by the analysis"]
    return raw


def rating_changes(before: dict, after: dict) -> dict:
    """Which requirements moved to strong, which stay gaps, and any other moves."""
    old = {_norm(r["requirement"]).lower(): r["rating"] for r in before["requirements_table"]}
    moved_to_strong, still_gaps, other_moves = [], [], []
    for r in after["requirements_table"]:
        prev = old.get(_norm(r["requirement"]).lower())
        if r["rating"] == STRONG and prev != STRONG:
            moved_to_strong.append({"requirement": r["requirement"], "from": prev})
        elif r["rating"] != STRONG:
            still_gaps.append({"requirement": r["requirement"], "rating": r["rating"], "was": prev})
            if prev and prev != r["rating"]:
                other_moves.append({"requirement": r["requirement"], "from": prev, "to": r["rating"]})
    return {"moved_to_strong": moved_to_strong, "still_gaps": still_gaps, "other_moves": other_moves}


# ------------------------------------------------------------------ model calls
def ask_json(system: str, user: str, validate_fn, *, audit: AuditLog, provider: str | None,
             purpose: str, log: dict, agent: str = AGENT) -> tuple[dict, llm.LLMResult, int]:
    """Ask for JSON, validate it, retry once with the errors, else raise AnalysisError."""
    errors: list[str] = []
    reply = None
    for attempt in (1, 2):
        prompt = user if attempt == 1 else (
            f"{user}\n\nYour previous reply was not valid. Problems:\n- " + "\n- ".join(errors)
            + "\nReply again with one JSON object only, matching the schema exactly."
        )
        reply = llm.complete(system, prompt, agent=agent, provider=provider, audit=audit,
                             purpose=f"{purpose} attempt {attempt}")
        try:
            obj = extract_json(reply.text)
            errors = validate_fn(obj)
        except (ValueError, json.JSONDecodeError) as exc:
            obj, errors = None, [f"not valid JSON: {exc}"]
        audit.log(ANALYSIS_CHECK, check="schema", purpose=purpose, attempt=attempt, ok=not errors,
                  errors=errors, **log)
        if not errors:
            return obj, reply, attempt
    raise AnalysisError(
        "The model's reply did not match the expected format after one retry:\n- " + "\n- ".join(errors),
        raw=reply.text if reply else "",
    )


# ------------------------------------------------------------------ run
@dataclass
class AnalysisRun:
    result: dict
    checks: dict
    provider: str
    model: str
    attempts: int


def analyze(job: dict, resume_text: str, store: ProfileStore, *, audit: AuditLog,
            provider: str | None = None, job_id: int | None = None) -> AnalysisRun:
    rules = store.sections().get("RULES", "").strip()
    if not rules:
        raise AnalysisError("No RULES section is stored. Import your prompt file on the Profile tab first.")
    if not resume_text.strip():
        raise AnalysisError("The active resume has no text. Import a resume on the Intake tab first.")

    system = build_system(rules)
    user = build_user(job, resume_text, store)
    obj, reply, attempts = ask_json(system, user, validate, audit=audit, provider=provider,
                                    purpose="analysis", log={"job_id": job_id})
    checked, rep = apply_checks(obj, resume_text=resume_text, job_text=job["text"],
                                website_text=job.get("website_text", ""), store=store)
    report = rep.as_dict()
    audit.log(ANALYSIS_CHECK, check="deterministic", job_id=job_id, ok=True, **report)
    return AnalysisRun(result=checked, checks=report, provider=reply.provider, model=reply.model,
                       attempts=attempts)
