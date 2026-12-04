"""Export and wrap-up for one job: the final PDF, its checks, and finalizing.

The PDF is built from the working resume (your import plus the edits you
accepted in a Max draft) with reportlab:

- one column, selectable text, Helvetica only (a standard PDF font, never
  embedded), US Letter; no tables, images, icons, headers, footers or text boxes
- order: name, one contact line, summary, skills, work experience, projects,
  education, certifications, publications (any other section last, so nothing
  is dropped)
- the contact line uses your saved "Header location" answer, replacing the
  location the resume shows
- section headings and a role's first line are kept with what follows them, so
  they never sit alone at the bottom of a page

Length: the target comes from your saved "Target length" answer. If the PDF is
longer, font size and spacing shrink in small steps down to 9.5 pt. If it still
does not fit, nothing is cut: the longest sections are reported and you go back
to the Max tab to cut.

Final checks, in code, before any download is offered:
1. the fact gate on every line of the final text;
2. the text extracted back out of the PDF contains every line of the working
   resume, word for word;
3. the page count is within the target;
4. only standard, non-embedded fonts are used.
Every check result, every build and every saved file is written to the audit log.
"""
from __future__ import annotations

import io
import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from src.common import audit as A
from src.common.audit import AuditLog
from src.common.paths import Workspace
from src.common.profile import ProfileStore, connect
from src.common.prompt_parser import parse_prompt
from src.max import drafts as dr
from src.max import gate
from src.max import resume_doc as rd

SECTION_ORDER = ("summary", "skills", "experience", "projects", "education", "certifications", "publications",
                 "other")
STANDARD_FONTS = {
    "Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Helvetica-BoldOblique",
    "Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic",
    "Courier", "Courier-Bold", "Courier-Oblique", "Courier-BoldOblique", "Symbol", "ZapfDingbats",
}
FLOOR_PT = 9.5
# (font size, line height factor, space before a heading, space after a role) - shrinking in small steps.
STEPS = [(11.0, 1.25, 9, 5), (10.5, 1.22, 8, 4), (10.0, 1.2, 7, 3.5), (9.5, 1.18, 6, 3)]
DEFAULT_TARGET = {"min": 1, "max": 2, "text": "1-2 pages", "source": ""}

_LOCATION = re.compile(r"^[A-Z][A-Za-z .'-]+,\s*(?:[A-Z]{2}|[A-Z][a-z]+(?: [A-Z][a-z]+)?)(?:\s+\d{5})?$")
_TARGET_TOPIC = re.compile(r"target (?:resume )?length|resume length|page target", re.I)
_LOCATION_TOPIC = re.compile(r"header location", re.I)
_WORD_NUMBERS = {"one": 1, "two": 2, "three": 3}


# ------------------------------------------------------------------ saved answers
def _answer(store: ProfileStore, rx: re.Pattern) -> dict | None:
    return next((a for a in store.other_answers() if rx.search(a["topic"])), None)


def target_length(store: ProfileStore) -> dict:
    a = _answer(store, _TARGET_TOPIC)
    if not a:
        return dict(DEFAULT_TARGET)
    text = a["answer"].lower()
    nums = [int(n) for n in re.findall(r"\d+", text)] or [v for w, v in _WORD_NUMBERS.items()
                                                        if re.search(rf"\b{w}\b", text)]
    if not nums:
        return {**DEFAULT_TARGET, "source": a["topic"], "text": a["answer"]}
    return {"min": min(nums), "max": max(nums), "text": a["answer"], "source": a["topic"]}


def header_location(store: ProfileStore) -> str | None:
    a = _answer(store, _LOCATION_TOPIC)
    if not a:
        return None
    return re.sub(r"\s*\([^)]*\)\s*$", "", a["answer"]).strip() or None


def backfill_inputs(ws: Workspace) -> list[str]:
    """Add Target length / Header location from the latest stored prompt copy when the
    profile lacks them (profiles imported before Stage 5). Only adds; never replaces."""
    store = ProfileStore(ws.db_path)
    have = [a["topic"] for a in store.other_answers()]
    missing = [rx for rx in (_TARGET_TOPIC, _LOCATION_TOPIC) if not any(rx.search(t) for t in have)]
    copies = sorted(ws.prompts_dir.glob("*_prompt.txt")) if ws.prompts_dir.exists() else []
    if not missing or not copies:
        return []
    parsed = parse_prompt(copies[-1].read_text(encoding="utf-8"))
    added = []
    for rx in missing:
        hit = next(((t, a) for t, a in parsed.other_answers if rx.search(t)), None)
        if hit:
            store.set_other_answer(*hit)
            added.append(hit[0])
    if added:
        AuditLog(ws.audit_path).log(A.INPUTS_BACKFILLED, source=copies[-1].name, topics=added)
    return added


# ------------------------------------------------------------------ final text
@dataclass
class Line:
    kind: str                  # name, contact, heading, entry_header, bullet, summary, skills, fixed
    text: str
    section: str = ""
    entry: str | None = None
    first: bool = False        # first header line of a role or project


@dataclass
class Final:
    name: str
    lines: list[Line]
    replaced_location: str | None = None       # the location in the resume that the header location replaced
    preamble: list[str] = field(default_factory=list)

    def text(self) -> str:
        out, prev = [], None
        for ln in self.lines:
            if ln.kind == "heading" and out:
                out.append("")
            out.append(f"- {ln.text}" if ln.kind == "bullet" else ln.text)
            prev = ln
        return "\n".join(out) + "\n"


_SEPARATOR = re.compile(r"\s+/\s+|\s*[|•·]\s*|\s{2,}")


def _segments(line: str) -> list[str]:
    return [p.strip() for p in _SEPARATOR.split(line) if p.strip()]


def _unglue(segment: str) -> tuple[str, str]:
    """Split a name that text extraction glued to an email: 'Jordan Riverajordan.rivera@x.com'
    -> ('Jordan Rivera', 'jordan.rivera@x.com'). The cut is where the email's local part repeats
    the end of the name. Returns (segment, "") when there is no glued email."""
    m = re.search(r"(\S+)@\S+$", segment)
    if not m or " " not in segment[:m.start()].strip() and not re.match(r"[A-Z]", segment):
        return segment, ""
    token_start = m.start(1)
    token = segment[token_start:]
    for k in range(len(token) - 1, 1, -1):
        head, tail = token[:k], token[k:]
        if head.isalpha() and head[0].isupper() and tail[:1].islower() \
                and head.lower() in tail.split("@")[0].lower():
            return (segment[:token_start] + head).strip(), tail
    if segment[:token_start].strip():
        return segment[:token_start].strip(), token
    return segment, ""


def header_parts(preamble: list[str]) -> tuple[str, list[str], str]:
    """(name, contact segments, separator) from the lines above the first heading."""
    if not preamble:
        return "", [], " | "
    first = _segments(preamble[0])
    name, rest = (first[0], first[1:]) if first else ("", [])
    name, email = _unglue(name)
    segs = ([email] if email else []) + rest + [p for ln in preamble[1:] for p in _segments(ln)]
    sep_match = _SEPARATOR.search("\n".join(preamble))
    sep = " | "
    if sep_match and sep_match.group(0).strip() in ("/", "•", "·"):
        sep = f" {sep_match.group(0).strip()} "
    return name, segs, sep


def build_final(doc: rd.ResumeDoc, location: str | None) -> Final:
    nodes = doc.live()
    pre = [n.text for n in nodes if n.section == "preamble" and n.kind == "fixed"]
    name, segs, sep = header_parts(pre)
    replaced = None
    if location:
        idx = next((i for i, s in enumerate(segs) if _LOCATION.match(s) and "@" not in s), None)
        if idx is None:
            segs.insert(0, location)
        else:
            replaced = segs[idx] if segs[idx] != location else None
            segs[idx] = location
    lines = [Line("name", name)] if name else []
    if segs:
        lines.append(Line("contact", sep.join(segs)))

    groups: dict[str, list[tuple[rd.Node, list[rd.Node]]]] = {k: [] for k in SECTION_ORDER}
    current = None
    for n in nodes:
        if n.kind == "heading":
            current = (n, [])
            groups.setdefault(n.section, []).append(current)
        elif current is not None and n.kind != "blank":
            current[1].append(n)
    for kind in SECTION_ORDER:
        for heading, body in groups.get(kind, []):
            if not body:
                continue
            lines.append(Line("heading", heading.text, kind))
            seen: set[str] = set()
            for n in body:
                if n.kind == "skills":
                    text = (n.label + n.sep.join(n.items)).strip()
                    if text:
                        lines.append(Line("skills", text, kind))
                elif n.kind == "entry_header":
                    lines.append(Line("entry_header", n.text, kind, n.entry, first=n.entry not in seen))
                    seen.add(n.entry)
                elif n.kind in ("bullet", "summary", "fixed"):
                    lines.append(Line(n.kind, n.text, kind, n.entry))
    return Final(name=name, lines=lines, replaced_location=replaced, preamble=pre)


# ------------------------------------------------------------------ PDF
def _styles(size: float, leading: float, before: float, after: float):
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.styles import ParagraphStyle

    base = ParagraphStyle("body", fontName="Helvetica", fontSize=size, leading=size * leading)
    return {
        "name": ParagraphStyle("name", parent=base, fontName="Helvetica-Bold", fontSize=size + 7,
                               leading=(size + 7) * 1.2, alignment=TA_CENTER, spaceAfter=2),
        "contact": ParagraphStyle("contact", parent=base, alignment=TA_CENTER, spaceAfter=before * 0.4),
        "heading": ParagraphStyle("heading", parent=base, fontName="Helvetica-Bold", fontSize=size + 1.5,
                                  leading=(size + 1.5) * 1.2, spaceBefore=before, spaceAfter=2, keepWithNext=1),
        "entry_first": ParagraphStyle("entry_first", parent=base, fontName="Helvetica-Bold", spaceBefore=after,
                                      keepWithNext=1),
        "entry_more": ParagraphStyle("entry_more", parent=base, keepWithNext=1),
        "bullet": ParagraphStyle("bullet", parent=base, leftIndent=12, bulletIndent=2),
        "body": base,
    }


def _markup(text: str) -> str:
    # Keep the gaps between parts of a header line (e.g. "Title, Company    06/2024 - Present").
    return re.sub(r" {2,}", lambda m: "&nbsp;" * 3 + " ", escape(text))


def render_pdf(final: Final, step: tuple = STEPS[0]) -> bytes:
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    st = _styles(*step)
    story = []
    for ln in final.lines:
        if ln.kind == "bullet":
            story.append(Paragraph(_markup(ln.text), st["bullet"], bulletText="•"))
        elif ln.kind == "entry_header":
            story.append(Paragraph(_markup(ln.text), st["entry_first" if ln.first else "entry_more"]))
        else:
            story.append(Paragraph(_markup(ln.text), st.get(ln.kind, st["body"])))
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, leftMargin=0.6 * inch, rightMargin=0.6 * inch,
                            topMargin=0.55 * inch, bottomMargin=0.55 * inch,
                            title=f"{final.name} Resume".strip(), author=final.name, subject="Resume")
    doc.build(story)
    return buf.getvalue()


def page_count(pdf: bytes) -> int:
    from pypdf import PdfReader

    return len(PdfReader(io.BytesIO(pdf)).pages)


def fit(final: Final, max_pages: int) -> dict:
    """Shrink in small steps until the PDF fits; never cut content."""
    tried = []
    for step in STEPS:
        pdf = render_pdf(final, step)
        pages = page_count(pdf)
        tried.append({"font_pt": step[0], "pages": pages})
        if pages <= max_pages:
            return {"pdf": pdf, "pages": pages, "font_pt": step[0], "fits": True, "tried": tried}
    return {"pdf": pdf, "pages": pages, "font_pt": step[0], "fits": False, "tried": tried}


def longest_sections(final: Final) -> list[dict]:
    sizes: dict[str, dict] = {}
    for ln in final.lines:
        if ln.section and ln.kind != "heading":
            s = sizes.setdefault(ln.section, {"section": rd.SECTION_LABEL.get(ln.section, ln.section),
                                              "lines": 0, "characters": 0})
            s["lines"] += 1
            s["characters"] += len(ln.text)
    total = sum(s["characters"] for s in sizes.values()) or 1
    out = sorted(sizes.values(), key=lambda s: -s["characters"])
    for s in out:
        s["share"] = f"{round(100 * s['characters'] / total)}%"
    return out


# ------------------------------------------------------------------ checks
def _flat(s: str) -> str:
    s = s.replace("•", " ").replace("\xa0", " ")
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s).strip()


def extract_text(pdf: bytes) -> list[str]:
    from pypdf import PdfReader

    return [p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages]


def fonts_used(pdf: bytes) -> tuple[set[str], set[str]]:
    """(base font names, names of fonts that embed a font file)."""
    from pypdf import PdfReader

    names, embedded = set(), set()
    for page in PdfReader(io.BytesIO(pdf)).pages:
        fonts = (page.get("/Resources") or {}).get("/Font") or {}
        for ref in fonts.values():
            f = ref.get_object()
            name = str(f.get("/BaseFont", "")).lstrip("/")
            names.add(name)
            desc = f.get("/FontDescriptor")
            if desc is not None and any(k in desc.get_object() for k in ("/FontFile", "/FontFile2", "/FontFile3")):
                embedded.add(name)
    return names, embedded


def gate_lines(final: Final, doc: rd.ResumeDoc, facts: gate.Facts) -> list[dict]:
    """The fact gate on every line of the final text. Returns the failures."""
    failures = []
    for ln in final.lines:
        if ln.kind == "bullet":
            ctx, entry = "bullet", doc.entries.get(ln.entry or "")
        elif ln.kind == "summary":
            ctx, entry = "summary", None
        else:
            ctx, entry = "skills", None   # names, headers and lists: facts checked, no placement rule
        reasons = gate.check_text(ln.text, ctx, entry, facts)
        if reasons:
            failures.append({"line": ln.text, "reasons": reasons})
    return failures


def text_matches(final: Final, doc: rd.ResumeDoc, pdf: bytes) -> dict:
    """Every final line, and every working-resume line, appears word for word in the PDF text."""
    pages = extract_text(pdf)
    flat = " " + _flat(" ".join(pages)) + " "
    missing = [ln.text for ln in final.lines if _flat(ln.text) and _flat(ln.text) not in flat]
    name, segs, _ = header_parts(final.preamble)
    for seg in [name, *segs]:
        if seg and seg != final.replaced_location and _flat(seg) not in flat:
            missing.append(seg)
    for n in doc.live():
        if n.kind == "blank" or n.section == "preamble":
            continue
        text = (n.label + n.sep.join(n.items)).strip() if n.kind == "skills" else n.text
        if text and _flat(text) not in flat and text not in missing:
            missing.append(text)
    return {"selectable": bool(_flat(" ".join(pages))), "missing": list(dict.fromkeys(missing))}


@dataclass
class ExportResult:
    job: dict
    draft_id: int
    name: str
    final: Final
    pdf: bytes
    pages: int
    font_pt: float
    fits: bool
    target: dict
    location: str | None
    checks: list[dict]
    longest: list[dict]
    file_name: str
    files: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return all(c["ok"] for c in self.checks)

    @property
    def text(self) -> str:
        return self.final.text()


def run_checks(final: Final, doc: rd.ResumeDoc, facts: gate.Facts, pdf: bytes, pages: int,
               target: dict) -> list[dict]:
    fails = gate_lines(final, doc, facts)
    match = text_matches(final, doc, pdf)
    names, embedded = fonts_used(pdf)
    bad_fonts = sorted((names - STANDARD_FONTS) | embedded)
    return [
        {"check": "Fact gate on every line", "ok": not fails,
         "detail": f"{len(final.lines)} lines checked" if not fails else
         "; ".join(f"“{f['line']}”: {f['reasons'][0]}" for f in fails[:5])
         + (f" (and {len(fails) - 5} more)" if len(fails) > 5 else ""), "failures": fails},
        {"check": "PDF text matches the working resume", "ok": match["selectable"] and not match["missing"],
         "detail": "every line found, word for word" if match["selectable"] and not match["missing"] else
         ("no selectable text" if not match["selectable"] else
          "missing: " + "; ".join(f"“{m}”" for m in match["missing"][:5])), "missing": match["missing"]},
        {"check": "Page count within target", "ok": pages <= target["max"],
         "detail": f"{pages} page{'s' if pages != 1 else ''}; target {target['text']}"
                   + ("" if target["source"] else " (no saved target, so the default)")},
        {"check": "Standard fonts only", "ok": bool(names) and not bad_fonts,
         "detail": ", ".join(sorted(names)) + (f"; not allowed: {', '.join(bad_fonts)}" if bad_fonts else "")},
    ]


# ------------------------------------------------------------------ file names and other formats
def _clean_part(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", s)
    return re.sub(r"_+", "_", s).strip("_-")


def person_name(name: str) -> str:
    words = [w.capitalize() if w.isupper() else w for w in (name or "").split()]
    return _clean_part("_".join(words))


def file_name(name: str, company: str, role: str, *, leave_company_out: bool = False) -> str:
    parts = [person_name(name), "Resume"]
    if not leave_company_out:
        parts += [_clean_part(company), _clean_part(role)]
    return "_".join(p for p in parts if p) + ".pdf"


def to_docx(final: Final) -> bytes:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt

    d = Document()
    d.styles["Normal"].font.name = "Arial"
    d.styles["Normal"].font.size = Pt(10.5)
    for ln in final.lines:
        if ln.kind == "bullet":
            d.add_paragraph(ln.text, style="List Bullet")
            continue
        p = d.add_paragraph()
        run = p.add_run(ln.text)
        if ln.kind == "name":
            run.bold, run.font.size = True, Pt(16)
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        elif ln.kind == "contact":
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        elif ln.kind == "heading":
            run.bold, run.font.size = True, Pt(12)
        elif ln.kind == "entry_header" and ln.first:
            run.bold = True
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ build
def build(ws: Workspace, draft_id: int, *, leave_company_out: bool = False) -> ExportResult:
    """Build the PDF from a draft's working resume, fit it, run every check, and save the
    final files under exports/<job id>/ only when every check passes."""
    backfill_inputs(ws)
    ses = dr.open_session(ws, draft_id)
    ses.refresh_facts()
    log = ses.log
    job = ses.job
    doc, _ = ses.working()
    location = header_location(ses.profile)
    target = target_length(ses.profile)
    final = build_final(doc, location)
    fitted = fit(final, target["max"])
    checks = run_checks(final, doc, ses.facts, fitted["pdf"], fitted["pages"], target)
    name = file_name(final.name, job.get("company", ""), job.get("title", ""), leave_company_out=leave_company_out)
    result = ExportResult(job=job, draft_id=draft_id, name=final.name, final=final, pdf=fitted["pdf"],
                          pages=fitted["pages"], font_pt=fitted["font_pt"], fits=fitted["fits"], target=target,
                          location=location, checks=checks,
                          longest=[] if fitted["fits"] else longest_sections(final), file_name=name)
    for c in checks:
        log.log(A.EXPORT_CHECK, job_id=job["id"], draft_id=draft_id, check=c["check"], ok=c["ok"], detail=c["detail"])
    log.log(A.EXPORT_BUILT, job_id=job["id"], draft_id=draft_id, pages=fitted["pages"], font_pt=fitted["font_pt"],
            tried=fitted["tried"], target=target["text"], fits=fitted["fits"], ok=result.ok,
            header_location=location, replaced_location=final.replaced_location, file_name=name)
    if result.ok:
        result.files = save_files(ws, result)
    return result


def export_dir(ws: Workspace, job_id: int) -> Path:
    return ws.exports_dir / str(int(job_id))


def save_files(ws: Workspace, result: ExportResult) -> dict:
    folder = export_dir(ws, result.job["id"])
    folder.mkdir(parents=True, exist_ok=True)
    stem = result.file_name[:-4]
    files = {"pdf": (folder / result.file_name, result.pdf),
             "txt": (folder / f"{stem}.txt", result.text.encode("utf-8")),
             "docx": (folder / f"{stem}.docx", to_docx(result.final))}
    log = AuditLog(ws.audit_path)
    for kind, (path, data) in files.items():
        path.write_bytes(data)
        log.log(A.EXPORT_FILE, job_id=result.job["id"], draft_id=result.draft_id, file_kind=kind, file=path.name,
                bytes=len(data))
    return {k: str(p) for k, (p, _) in files.items()}


# ------------------------------------------------------------------ job summary
def job_summary(ws: Workspace, draft_id: int) -> str:
    """One page of text: role breakdown, requirements after your answers, the Removed list,
    keyword coverage and Cassidy's interview and cover-letter sentences."""
    from src.cassidy.questions import QuestionStore
    from src.common.jobs import JobStore

    ses = dr.open_session(ws, draft_id)
    job = ses.job
    analysis = JobStore(ws.db_path).latest_analysis(job["id"], ses.draft["resume_id"]) or {"result": {}}
    r = analysis["result"]
    out = [f"JOB SUMMARY: {job.get('title') or 'untitled'} at {job.get('company') or 'not stated'}",
           f"Prepared {datetime.now():%Y-%m-%d} from draft #{draft_id}", ""]
    out += ["ROLE BREAKDOWN"]
    out += [f"- {x}" for x in r.get("stated_requirements", {}).get("top", [])]
    if r.get("bonus_items"):
        out.append("Bonus: " + "; ".join(r["bonus_items"]))
    out += [f"Hidden (inference): {h['requirement']}" for h in r.get("hidden_requirements", [])]
    if r.get("day_to_day"):
        out.append("Day to day: " + "; ".join(r["day_to_day"]))
    team = r.get("team", {})
    if team:
        out.append("Team: " + "; ".join(f"{k.replace('_', ' ')} {v['value']} ({v['source']})"
                                        for k, v in team.items()))
    out += ["", "REQUIREMENTS (after your answers)"]
    for row in r.get("requirements_table", []):
        support = row.get("resume_quote") or row.get("saved_answer") or ""
        out.append(f"- [{row['rating']}] {row['requirement']}" + (f" | {support}" if support else ""))
    out += ["", "REMOVED FROM THE RESUME"]
    out += [f"- {x['line']} ({x['why']})" for x in ses.removed()] or ["- nothing"]
    out += ["", "KEYWORD COVERAGE"]
    out += [f"- {c['term']}: {c['status']}" + (f" ({c['detail']})" if c["detail"] else "") for c in ses.coverage()] \
        or ["- no key terms"]
    qset = QuestionStore(ws.db_path).latest(job["id"])
    sentences = ((qset or {}).get("outcome") or {}).get("sentences", {}).get("kept", [])
    out += ["", "INTERVIEW AND COVER-LETTER SENTENCES"]
    out += [f"- {s['skill']} ({'interview' if s['kind'] == 'interview' else 'cover letter'}): {s['sentence']}"
            for s in sentences] or ["- none"]
    return "\n".join(out) + "\n"


def save_job_summary(ws: Workspace, draft_id: int) -> tuple[str, Path]:
    draft = dr.DraftStore(ws.db_path).get(draft_id)
    text = job_summary(ws, draft_id)
    folder = export_dir(ws, draft["job_id"])
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "job_summary.txt"
    path.write_text(text, encoding="utf-8")
    AuditLog(ws.audit_path).log(A.EXPORT_FILE, job_id=draft["job_id"], draft_id=draft_id, file_kind="job summary",
                                file=path.name, bytes=len(text.encode("utf-8")))
    return text, path


# ------------------------------------------------------------------ finalizing
FINALS_SCHEMA = """
CREATE TABLE IF NOT EXISTS job_finals (
    job_id INTEGER PRIMARY KEY,
    draft_id INTEGER NOT NULL,
    finalized_at TEXT NOT NULL,
    file_name TEXT NOT NULL,
    files TEXT NOT NULL
);
"""


class FinalStore:
    def __init__(self, db_path):
        self.db_path = Path(db_path)
        with connect(self.db_path) as conn:
            conn.executescript(FINALS_SCHEMA)

    def get(self, job_id: int) -> dict | None:
        conn = connect(self.db_path)
        try:
            row = conn.execute("SELECT * FROM job_finals WHERE job_id = ?", (job_id,)).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        d = dict(row)
        d["files"] = json.loads(d["files"])
        return d

    def set(self, job_id: int, draft_id: int, file_name: str, files: dict) -> None:
        conn = connect(self.db_path)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO job_finals (job_id, draft_id, finalized_at, file_name, files) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(job_id) DO UPDATE SET draft_id = excluded.draft_id, "
                    "finalized_at = excluded.finalized_at, file_name = excluded.file_name, files = excluded.files",
                    (job_id, draft_id, datetime.now().isoformat(timespec="seconds"), file_name, json.dumps(files)))
        finally:
            conn.close()

    def delete(self, job_id: int) -> int:
        conn = connect(self.db_path)
        try:
            with conn:
                return conn.execute("DELETE FROM job_finals WHERE job_id = ?", (job_id,)).rowcount
        finally:
            conn.close()


def last_updated_note(job: dict, when: datetime | None = None) -> str:
    when = when or datetime.now()
    what = " ".join(x for x in (job.get("company"), job.get("title")) if x) or f"job #{job['id']}"
    return f"{when:%m/%Y}, after the {what} resume."


def finalize(ws: Workspace, result: ExportResult) -> dict:
    """Called when you download the final PDF: mark the job finalized and update the
    profile's "last updated" note. Lists and answers are not reset."""
    if not result.ok:
        raise dr.DraftError("The final checks did not pass, so the job cannot be finalized.")
    job = result.job
    FinalStore(ws.db_path).set(job["id"], result.draft_id, result.file_name, result.files)
    note = last_updated_note(job)
    before = ProfileStore(ws.db_path).set_meta("template_last_updated", note)
    log = AuditLog(ws.audit_path)
    log.log(A.PROFILE_META, key="template_last_updated", before=before, after=note, job_id=job["id"])
    log.log(A.JOB_FINALIZED, job_id=job["id"], draft_id=result.draft_id, file=result.file_name)
    return {"note": note, "before": before}
