"""Stage 5: the final PDF, its checks, finalizing a job and the Jobs list (sample data, model mocked)."""
import io
import json
import re

import pytest

from src.common import intake
from src.common.audit import AuditLog
from src.common.job_overview import ANALYZED, EDITING, FINALIZED, delete_job, overview
from src.common.jobs import JobStore
from src.common.paths import SAMPLE_DIR, my_workspace
from src.common.profile import ProfileStore
from src.common.prompt_parser import parse_prompt
from src.max import drafts as dr
from src.max import export as ex
from src.max import gate
from src.max import resume_doc as rd
from tests.helpers import sample_prompt_text, sample_resume_text
from tests.test_cassidy_analyze import valid_result
from tests.test_max import _fake_model, by_order, reply

NO_SUGGESTIONS = json.dumps({"suggestions": [], "key_terms": ["Python"]})


def _setup(monkeypatch, suggestions=None):
    ws = my_workspace()
    intake.load_sample(ws)
    job = JobStore(ws.db_path).list(confirmed_only=True)[0]
    _fake_model(monkeypatch, [json.dumps(valid_result()), suggestions or json.dumps(reply())])
    intake.run_analysis(ws, job["id"])
    return ws, job, dr.create_draft(ws, job["id"])


@pytest.fixture
def ready(monkeypatch):
    ws, job, draft = _setup(monkeypatch)
    ses = dr.open_session(ws, draft["id"])
    ses.accept_all()
    return ws, job, draft, ses


def check(result, name):
    return next(c for c in result.checks if c["check"] == name)


# ------------------------------------------------------------------ the PDF
def test_pdf_has_selectable_text_and_only_standard_fonts(ready):
    ws, _, draft, _ = ready
    result = ex.build(ws, draft["id"])
    assert result.ok, result.checks
    names, embedded = ex.fonts_used(result.pdf)
    assert names <= {"Helvetica", "Helvetica-Bold"} and not embedded
    assert "Write SQL queries" in ex.extract_text(result.pdf)[0]
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(result.pdf))
    box = reader.pages[0].mediabox
    assert (round(float(box.width)), round(float(box.height))) == (612, 792)        # US Letter
    assert all("/XObject" not in (p.get("/Resources") or {}) for p in reader.pages)  # no images


def test_pdf_text_matches_the_working_resume_line_for_line(ready):
    ws, _, draft, ses = ready
    result = ex.build(ws, draft["id"])
    flat = ex._flat(" ".join(ex.extract_text(result.pdf)))
    pos = -1
    for line in result.final.lines:                       # every line, in order, word for word
        at = flat.find(ex._flat(line.text), pos + 1)
        assert at > pos, line.text
        pos = at
    working = ses.working()[0]
    for n in working.live():
        if n.kind in ("bullet", "summary", "entry_header", "fixed") and n.section != "preamble":
            assert ex._flat(n.text) in flat
    assert check(result, "PDF text matches the working resume")["ok"]


def test_order_and_header_location(ready):
    ws, _, draft, _ = ready
    final = ex.build(ws, draft["id"]).final
    kinds = [ln.section for ln in final.lines if ln.kind == "heading"]
    assert kinds == ["summary", "skills", "experience", "projects", "education"]
    assert final.lines[0].text == "JORDAN RIVERA"
    contact = final.lines[1].text
    assert contact.startswith("Riverton, OR") and "Springfield" not in contact   # saved answer wins
    assert final.replaced_location == "Springfield, OR"


def test_headings_and_role_first_lines_keep_with_next():
    st = ex._styles(*ex.STEPS[0])
    assert st["heading"].keepWithNext and st["entry_first"].keepWithNext and st["entry_more"].keepWithNext


def test_too_long_resume_is_reported_not_cut(monkeypatch):
    ws = my_workspace()
    intake.load_sample(ws)
    extra = "\n".join(f"- Logged and routed ticket batch {i} in the campus ticketing system for staff and students "
                      f"across every building on the campus, every day of the term." for i in range(1, 90))
    long_text = sample_resume_text().replace(
        "- Logged and routed tickets in the campus ticketing system.",
        "- Logged and routed tickets in the campus ticketing system.\n" + extra)
    rec = intake.import_resume(ws, "long_resume.txt", long_text.encode())
    intake.set_active_resume(ws, rec["id"])
    job = JobStore(ws.db_path).list(confirmed_only=True)[0]
    _fake_model(monkeypatch, [json.dumps(valid_result()), NO_SUGGESTIONS])
    intake.run_analysis(ws, job["id"])
    draft = dr.create_draft(ws, job["id"])
    result = ex.build(ws, draft["id"])
    assert not result.fits and not result.ok and result.font_pt == ex.FLOOR_PT
    assert not check(result, "Page count within target")["ok"]
    assert result.longest[0]["section"] == "Experience"
    assert result.files == {} and not ex.export_dir(ws, job["id"]).exists()
    flat = ex._flat(" ".join(ex.extract_text(result.pdf)))            # nothing was cut
    assert all(ex._flat(f"Logged and routed ticket batch {i} ") in flat for i in range(1, 90))
    built = [e for e in AuditLog(ws.audit_path).read() if e["kind"] == "export_built"][-1]
    assert [t["font_pt"] for t in built["tried"]] == [11.0, 10.5, 10.0, 9.5] and not built["fits"]


# ------------------------------------------------------------------ file names
def test_file_name_is_sanitized():
    name = ex.file_name("JORDAN RIVERA", "Northfield Parcel Co. (invented)", "IT Ops / Analyst — Tier 2, Café")
    assert name == "Jordan_Rivera_Resume_Northfield_Parcel_Co_invented_IT_Ops_Analyst_Tier_2_Cafe.pdf"
    assert re.fullmatch(r"[A-Za-z0-9_-]+\.pdf", name)
    assert ex.file_name("Jo-Ann  O'Neil", "A&B: <Labs>", "../../etc") == "Jo-Ann_O_Neil_Resume_A_B_Labs_etc.pdf"


def test_company_can_be_left_out_of_the_file_name(ready):
    ws, _, draft, _ = ready
    assert ex.file_name("JORDAN RIVERA", "Northfield", "Analyst", leave_company_out=True) == "Jordan_Rivera_Resume.pdf"
    result = ex.build(ws, draft["id"], leave_company_out=True)
    assert result.file_name == "Jordan_Rivera_Resume.pdf"
    assert result.files["pdf"].endswith("/Jordan_Rivera_Resume.pdf")


def test_name_comes_from_the_resume_header():
    name, segs, sep = ex.header_parts(["Jordan Riverajordan.rivera@example.com / (555) 010-0142 / Springfield, OR"])
    assert name == "Jordan Rivera" and segs[0] == "jordan.rivera@example.com" and sep == " / "


# ------------------------------------------------------------------ the checks
def test_failed_fact_gate_blocks_the_download(ready):
    ws, job, draft, _ = ready
    ProfileStore(ws.db_path).set_skill("Python", "studied_only")    # now Python may not be on the resume
    result = ex.build(ws, draft["id"])
    gate_check = check(result, "Fact gate on every line")
    assert not gate_check["ok"] and "Python" in gate_check["detail"]
    assert not result.ok and result.files == {}
    assert not ex.export_dir(ws, job["id"]).exists()
    with pytest.raises(dr.DraftError):
        ex.finalize(ws, result)
    logged = [e for e in AuditLog(ws.audit_path).read() if e["kind"] == "export_check"]
    assert {e["check"]: e["ok"] for e in logged[-4:]}["Fact gate on every line"] is False


def test_text_check_catches_a_missing_line(ready):
    ws, _, draft, ses = ready
    result = ex.build(ws, draft["id"])
    working = ses.working()[0]
    shorter = ex.Final(result.final.name, result.final.lines[:-1], result.final.replaced_location,
                       result.final.preamble)
    pdf = ex.render_pdf(shorter)
    out = ex.text_matches(result.final, working, pdf)
    assert result.final.lines[-1].text in out["missing"]


# ------------------------------------------------------------------ finalizing and the jobs list
def test_finalize_updates_last_updated_and_keeps_lists(ready):
    ws, job, draft, _ = ready
    store = ProfileStore(ws.db_path)
    before = store.snapshot()
    assert overview(ws)[0]["status"] == EDITING
    result = ex.build(ws, draft["id"])
    out = ex.finalize(ws, result)
    assert re.fullmatch(r"\d{2}/\d{4}, after the Northfield Parcel Co\. .* IT Operations Analyst resume\.",
                        out["note"])
    after = store.snapshot()
    assert after["meta"]["template_last_updated"] == out["note"]
    assert {k: v for k, v in after.items() if k != "meta"} == {k: v for k, v in before.items() if k != "meta"}
    assert "Last updated: " + out["note"] in intake.export_prompt_text(ws)
    row = overview(ws)[0]
    assert row["status"] == FINALIZED and {p.suffix for p in row["files"]} == {".pdf", ".txt", ".docx"}
    kinds = [e["kind"] for e in AuditLog(ws.audit_path).read()]
    assert kinds.count("export_check") == 4 and kinds.count("export_file") == 3
    assert "job_finalized" in kinds and "profile_meta_updated" in kinds


def test_job_summary_has_every_part(ready):
    ws, job, draft, _ = ready
    text, path = ex.save_job_summary(ws, draft["id"])
    for part in ("ROLE BREAKDOWN", "REQUIREMENTS (after your answers)", "REMOVED FROM THE RESUME",
                 "KEYWORD COVERAGE", "INTERVIEW AND COVER-LETTER SENTENCES"):
        assert part in text
    assert "Answered walk-in and phone requests" in text            # the accepted cut
    assert path.parent == ex.export_dir(ws, job["id"]) and path.read_text() == text


def test_delete_job_removes_its_drafts_and_files_only(ready):
    ws, job, draft, _ = ready
    ex.finalize(ws, ex.build(ws, draft["id"]))
    profile = ProfileStore(ws.db_path).snapshot()
    out = delete_job(ws, job["id"])
    assert out["jobs"] == 1 and out["max_drafts"] == 1 and out["files"] == 3
    assert overview(ws) == [] and dr.DraftStore(ws.db_path).for_job(job["id"]) == []
    assert not ex.export_dir(ws, job["id"]).exists()
    assert ProfileStore(ws.db_path).snapshot() == profile
    assert AuditLog(ws.audit_path).read()[-1]["kind"] == "job_deleted"


def test_status_analyzed_before_any_draft(monkeypatch):
    ws = my_workspace()
    intake.load_sample(ws)
    job = JobStore(ws.db_path).list(confirmed_only=True)[0]
    _fake_model(monkeypatch, [json.dumps(valid_result())])
    intake.run_analysis(ws, job["id"])
    assert overview(ws)[0]["status"] == ANALYZED


# ------------------------------------------------------------------ saved inputs
def test_inputs_are_backfilled_from_the_stored_prompt_copy():
    ws = my_workspace()
    full = sample_prompt_text()
    without = "\n".join(ln for ln in full.splitlines() if not ln.startswith(("Target length", "Header location")))
    ProfileStore(ws.db_path).replace_import(parse_prompt(without), "old.txt", without)
    ws.prompts_dir.mkdir(parents=True, exist_ok=True)
    (ws.prompts_dir / "20260101-000000_prompt.txt").write_text(full, encoding="utf-8")
    assert ex.backfill_inputs(ws) == ["Target length", "Header location"]
    store = ProfileStore(ws.db_path)
    assert ex.target_length(store)["max"] == 1 and ex.header_location(store) == "Riverton, OR"
    assert ex.backfill_inputs(ws) == []                              # only ever adds once


def test_target_length_parsing(tmp_path):
    store = ProfileStore(tmp_path / "p.db")
    assert ex.target_length(store) == ex.DEFAULT_TARGET
    store.set_other_answer("Target resume length", "1-2 pages")
    assert (ex.target_length(store)["min"], ex.target_length(store)["max"]) == (1, 2)


# ------------------------------------------------------------------ wrapped lines from PDF text
def test_wrapped_lines_join_their_bullet_or_skills_line():
    text = ("SKILLS\nCloud: AWS, Linux (RHEL/Rocky), networking\nfundamentals\nLanguages: Python\n\nEXPERIENCE\n"
            "Acme Corp    01/2020 - Present\n- Deployed systems using Microsoft\n365\n- Tuned models for WAVE\nHPC\n"
            "Beta Labs    01/2019 - 12/2019\n- Did work.")
    doc = rd.parse(text, ["Acme Corp", "Beta Labs"])
    assert doc.render() == text
    assert [e.name for e in doc.entries.values()] == ["Acme Corp", "Beta Labs"]
    assert [b.text for b in doc.bullets("e0")] == ["Deployed systems using Microsoft 365", "Tuned models for WAVE HPC"]
    assert doc.skills_nodes()[0].items[-1] == "networking fundamentals"


# ------------------------------------------------------------------ the committed sample PDF
def test_sample_pdf_comes_from_the_sample_data_and_passes_the_checks():
    pdf = (SAMPLE_DIR / "sample_resume.pdf").read_bytes()
    store = ProfileStore(my_workspace().db_path)
    store.replace_import(parse_prompt(sample_prompt_text()), "sample_prompt.txt", sample_prompt_text())
    facts = gate.build_facts(store, sample_resume_text())
    final = ex.build_final(facts.original, ex.header_location(store))
    checks = ex.run_checks(final, facts.original, facts, pdf, ex.page_count(pdf), ex.target_length(store))
    assert all(c["ok"] for c in checks), checks


# ------------------------------------------------------------------ the Finish section
def test_finish_section_shows_checklist_and_downloads(ready):
    from pathlib import Path

    from streamlit.testing.v1 import AppTest

    app = Path(__file__).resolve().parents[1] / "src" / "app" / "main.py"
    at = AppTest.from_file(str(app), default_timeout=60).run()
    next(b for b in at.button if b.label == "Build final PDF").click().run()
    assert not at.exception
    text = " ".join(m.value for m in at.markdown)
    for name in ("Fact gate on every line", "PDF text matches the working resume", "Page count within target",
                 "Standard fonts only"):
        assert f"✅ **{name}**" in text
    assert any("All checks passed" in s.value for s in at.success)
    assert any(t.label == "Jobs" for t in at.tabs)
