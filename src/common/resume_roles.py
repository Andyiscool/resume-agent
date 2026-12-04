"""Employer and project names found in a resume, stored per resume version.

These names are the only "Where" choices in Cassidy's questions, so they
must be short names, never bullets, titles, dates, locations or tech lists.

- Work experience: the employer name only. Each entry is anchored on its
  date line ("06/2024 - Present", "Jan 2023 – Present", "2021-2022"); the
  employer is the first part of that line (or of the line just above it)
  that is not a job title, a location, an employment type or a date.
- Projects: the project name only, i.e. each project heading up to the first
  dash, pipe, colon or "(". Wrapped bullet lines are not headings.

Extraction is done in code from the resume's structure. The model is only a
fallback when code finds nothing, and every name it returns must appear in
the resume. The list is stored with the resume version (extracted once) and
can be edited on the Intake tab.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from src.common.profile import connect

MAX_NAME = 40
SOURCE_CODE, SOURCE_MODEL, SOURCE_EDITED, SOURCE_NONE = "code", "model", "edited", "none"

BULLET = re.compile(r"^\s*[-*•●○◦▪▫■□►▶➢➤✓✔·‣⁃–—]\s*")
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_POINT = rf"(?:{_MONTH}\s*,?\s*(?:19|20)\d{{2}}|\d{{1,2}}/(?:19|20)?\d{{2}}|(?:19|20)\d{{2}})"
_END = rf"(?:{_POINT}|present|current|now|ongoing)"
DATE_RANGE = re.compile(rf"\(?\s*{_POINT}\s*(?:[-–—]+|to|until)\s*{_END}\s*\)?", re.I)
DATE_ANY = re.compile(rf"\(?\s*(?:{_POINT}|\bpresent\b)\s*\)?", re.I)

_SECTION_EXPERIENCE = re.compile(
    r"^(?:professional |work |relevant |industry |research |employment |career )?"
    r"(?:experience|employment(?: history)?|work history|internships?)$", re.I)
_SECTION_PROJECTS = re.compile(r"^(?:personal |academic |selected |technical |side |key |relevant )?projects?$", re.I)
_SECTION_OTHER = re.compile(
    r"^(?:professional |technical |core |career )?(?:summary|profile|objective|skills|competencies|education|"
    r"certifications?|certificates|licenses(?: and certifications)?|awards|honors|publications|languages|"
    r"interests|activities|leadership|volunteer(?:ing| experience| work)?|coursework|relevant coursework|"
    r"references|achievements|training|affiliations|skills and certifications|technical skills)$", re.I)

TITLE_WORDS = re.compile(
    r"\b(engineer|engineering intern|intern|internship|specialist|analyst|developer|manager|assistant|"
    r"technician|consultant|associate|lead|director|administrator|admin|coordinator|scientist|designer|"
    r"architect|officer|representative|tester|programmer|researcher|fellow|tutor|instructor|teacher|"
    r"advisor|agent|operator|supervisor|president|founder|co-founder|cto|ceo|vp|head|staff|clerk|"
    r"volunteer|trainee|apprentice|contractor|freelancer|member|owner|principal|sre|devops)s?\b", re.I)
EMPLOYMENT_TYPES = re.compile(
    r"^(contract|contractor|freelance|full[- ]?time|part[- ]?time|internship|temporary|temp|seasonal|"
    r"remote|hybrid|on[- ]?site|in[- ]?person|self[- ]employed)$", re.I)
COMPANY_SUFFIX = re.compile(r"^(inc|inc\.|llc|l\.l\.c\.|ltd|ltd\.|corp|corp\.|co|co\.|plc|gmbh|pty|lp|llp)$", re.I)
_STATES = (
    "alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|hawaii|idaho|"
    "illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|"
    "mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|new mexico|new york|"
    "north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|south carolina|"
    "south dakota|tennessee|texas|utah|vermont|virginia|washington|west virginia|wisconsin|wyoming|"
    "district of columbia|usa|us|united states|canada|uk|united kingdom|india|china|germany|remote"
)
STATE = re.compile(rf"^(?:{_STATES}|[A-Z]{{2}})(?:\s+\d{{5}})?$", re.I)
_STATE_CODE = re.compile(r"^[A-Z]{2}$")
_CONNECTORS = re.compile(r"(?:,|;|\b(?:and|or|for|of|to|with|in|on|the|a|an|via|by|from|using|into|at|as))$", re.I)


# ------------------------------------------------------------------ helpers
def _split_top(text: str) -> list[str]:
    """Split on ; | , and spaced dashes, but not inside parentheses."""
    parts, depth, buf, i = [], 0, [], 0
    while i < len(text):
        ch = text[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if depth == 0 and (ch in ";|," or (ch in "-–—" and text[i - 1:i] == " " and text[i + 1:i + 2] == " ")):
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    out = []
    for p in parts:
        out += [x for x in re.split(r"\s{2,}|\t|\s+at\s+", p)]
    return [p.strip(" ()") if p.strip().startswith("(") and p.strip().endswith(")") else p.strip()
            for p in out if p.strip(" ()")]


def clean_name(name: str) -> str:
    """Make a name safe to show and store: no bullet, no lowercase note in
    brackets, no trailing punctuation, at most 40 characters (cut at a word)."""
    name = BULLET.sub("", name or "")
    name = re.sub(r"\s*\(([^()]*)\)", lambda m: "" if not re.search(r"[A-Z]", m.group(1)) else m.group(0), name)
    name = re.sub(r"[;:|]", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" ,.-–—")
    if len(name) > MAX_NAME:
        cut = name[:MAX_NAME + 1].rsplit(" ", 1)[0] if " " in name[:MAX_NAME + 1] else name[:MAX_NAME]
        name = cut.strip(" ,.-–—(")
        if name.count("(") > name.count(")"):
            name = name[:name.rfind("(")].strip()
    return name


def is_valid_name(name: str) -> bool:
    return bool(name) and len(name) <= MAX_NAME and not BULLET.match(name) and not DATE_ANY.search(name) \
        and not TITLE_WORDS.fullmatch(name.strip())


def _is_heading(line: str) -> str | None:
    s = line.strip().rstrip(":").strip()
    if _SECTION_EXPERIENCE.match(s):
        return "experience"
    if _SECTION_PROJECTS.match(s):
        return "projects"
    if _SECTION_OTHER.match(s):
        return "other"
    return None


def _pick_employer(text: str) -> str:
    segs = _split_top(text)
    location = set()
    for i, seg in enumerate(segs):
        if STATE.match(seg) and (len(seg) > 2 or _STATE_CODE.match(seg)):
            location.add(i)
            if i > 0 and len(segs[i - 1].split()) <= 3 and not TITLE_WORDS.search(segs[i - 1]):
                location.add(i - 1)  # the city before a state
    for i, seg in enumerate(segs):
        if i in location or not seg or EMPLOYMENT_TYPES.match(seg) or COMPANY_SUFFIX.match(seg):
            continue
        if TITLE_WORDS.search(seg) or DATE_ANY.fullmatch(seg) or not re.search(r"[A-Za-z]", seg):
            continue
        return clean_name(seg)
    return ""


def _project_name(line: str) -> str:
    head = re.split(r"\s[-–—|]\s|\s*\||:\s|\s*\(", line, maxsplit=1)[0]
    return clean_name(head)


def _looks_like_project_heading(line: str, after_bullet: str) -> bool:
    """``after_bullet`` is the previous line when it was a bullet or a wrapped
    bullet line, else "" (then this line cannot be a wrapped bullet)."""
    s = line.strip()
    if not s or BULLET.match(s) or s[0].islower() or s[0] in ",;.)":
        return False
    if after_bullet and _CONNECTORS.search(after_bullet.rstrip()):
        return False  # the bullet above runs on into this line
    has_separator = bool(re.search(r"\s[-–—|]\s|\s*\||\(", s))
    name = _project_name(s)
    words = name.split()
    if len(words) == 1 and not has_separator:
        # A bare one-word line must look like a name (e.g. "CryptoGuardAI"), not a fragment like "HPC" or "365".
        return len(name) >= 6 and bool(re.search(r"[a-z][A-Z]", name))
    if s.count(",") >= 2 and not has_separator:
        return False  # a list or a sentence, not a heading
    return 1 <= len(words) <= 8


# ------------------------------------------------------------------ extraction
def extract_roles(text: str) -> list[str]:
    """Employer names, then project names, from the resume text (code only)."""
    lines = [ln.rstrip() for ln in text.replace("\r", "\n").splitlines()]
    section = None
    employers: list[str] = []
    projects: list[str] = []
    in_bullet = False      # the previous line was a bullet or a wrapped bullet line
    prev = ""
    for idx, raw in enumerate(lines):
        line = raw.strip()
        if not line:
            continue
        heading = _is_heading(line)
        if heading:
            section, in_bullet, prev = heading, False, line
            continue
        is_bullet = bool(BULLET.match(line))
        if section == "experience" and not is_bullet and DATE_RANGE.search(line):
            employer = _pick_employer(DATE_RANGE.sub(" ", line))
            if not employer and prev and not BULLET.match(prev) and not DATE_RANGE.search(prev) \
                    and not _is_heading(prev):
                employer = _pick_employer(prev)
            if employer and is_valid_name(employer) and employer not in employers:
                employers.append(employer)
            in_bullet = False
        elif section == "projects" and not is_bullet and _looks_like_project_heading(line, prev if in_bullet else ""):
            name = _project_name(line)
            if is_valid_name(name) and name not in projects:
                projects.append(name)
            in_bullet = False
        else:
            in_bullet = is_bullet or in_bullet
        prev = line
    return employers + [p for p in projects if p not in employers]


def verify_names(names: list[str], resume_text: str) -> list[str]:
    """Keep names that appear in the resume (used for the model fallback)."""
    flat = re.sub(r"\s+", " ", resume_text).lower()
    out = []
    for n in names:
        n = clean_name(n)
        if is_valid_name(n) and n.lower() in flat and n not in out:
            out.append(n)
    return out


def normalize_edits(names: list[str]) -> tuple[list[str], list[str]]:
    """Clean names typed on the Intake tab. Returns (names, notes about changes)."""
    out, notes = [], []
    for raw in names:
        raw = (raw or "").strip()
        if not raw:
            continue
        n = clean_name(raw)
        if n != raw:
            notes.append(f"'{raw}' saved as '{n}'" if n else f"'{raw}' removed")
        if n and n not in out:
            out.append(n)
    return out, notes


# ------------------------------------------------------------------ store
SCHEMA = """
CREATE TABLE IF NOT EXISTS resume_roles (
    resume_id INTEGER PRIMARY KEY,
    names TEXT NOT NULL,
    source TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class RoleStore:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        with connect(self.db_path) as conn:
            conn.executescript(SCHEMA)

    def get(self, resume_id: int) -> dict | None:
        conn = connect(self.db_path)
        try:
            row = conn.execute("SELECT * FROM resume_roles WHERE resume_id = ?", (resume_id,)).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        d = dict(row)
        d["names"] = json.loads(d["names"])
        return d

    def set(self, resume_id: int, names: list[str], source: str) -> dict:
        conn = connect(self.db_path)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO resume_roles (resume_id, names, source, updated_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(resume_id) DO UPDATE SET names = excluded.names, source = excluded.source, "
                    "updated_at = excluded.updated_at",
                    (resume_id, json.dumps(names), source, datetime.now().isoformat(timespec="seconds")))
        finally:
            conn.close()
        return self.get(resume_id)


# ------------------------------------------------------------------ model fallback
FALLBACK_SYSTEM = (
    "List the employer names and project names in this resume. For each job give the employer name only "
    "(no job title, dates or location). For each project give its name only (no description or tech list). "
    'Copy each name exactly as written. Reply with JSON only: {"names": ["..."]}'
)


def model_fallback(resume_text: str, *, audit, provider: str | None = None) -> list[str]:
    from src.common import llm

    reply = llm.complete(FALLBACK_SYSTEM, resume_text, agent="intake", provider=provider, audit=audit,
                         purpose="resume roles fallback")
    m = re.search(r"\{.*\}", reply.text, re.S)
    try:
        names = json.loads(m.group(0)).get("names", []) if m else []
    except (json.JSONDecodeError, AttributeError):
        names = []
    return verify_names([n for n in names if isinstance(n, str)], resume_text)
