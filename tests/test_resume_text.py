import io

import pytest

from src.common import intake
from src.common.audit import AuditLog
from src.common.paths import my_workspace
from src.common.resume_text import ExtractionError, extract_text
from src.common.resumes import ResumeStore
from tests.helpers import SAMPLE_RESUME, sample_resume_text

LINES = [line for line in sample_resume_text().splitlines() if line.strip()]


def make_docx() -> bytes:
    from docx import Document

    doc = Document()
    for line in LINES:
        doc.add_paragraph(line)
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Certifications", "None listed"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def make_pdf() -> bytes:
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    y = 750
    for line in LINES:
        c.drawString(50, y, line)
        y -= 16
    c.save()
    return buf.getvalue()


def test_txt():
    text = extract_text("sample_resume.txt", SAMPLE_RESUME.read_bytes())
    assert text.startswith("JORDAN RIVERA") and "Brightwater Logistics" in text


def test_txt_bom_and_cp1252():
    assert extract_text("a.txt", "﻿Hello\r\nWorld".encode("utf-8")) == "Hello\nWorld"
    assert extract_text("a.txt", "caf\xe9".encode("cp1252")) == "café"


def test_docx_includes_tables():
    text = extract_text("r.docx", make_docx())
    assert "JORDAN RIVERA" in text and "IT Support Specialist" in text
    assert "Certifications | None listed" in text


def test_pdf():
    text = extract_text("r.PDF", make_pdf())
    assert "JORDAN RIVERA" in text and "Brightwater Logistics" in text


def test_unsupported_and_corrupt():
    with pytest.raises(ExtractionError):
        extract_text("r.rtf", b"x")
    with pytest.raises(ExtractionError):
        extract_text("r.pdf", b"not a pdf")
    with pytest.raises(ExtractionError):
        extract_text("r.docx", b"not a docx")


def test_versions_and_active(tmp_path):
    store = ResumeStore(tmp_path / "p.db", tmp_path / "resumes")
    assert store.list() == [] and store.active() is None
    first = store.add("My Resume.txt", SAMPLE_RESUME.read_bytes())
    second = store.add("My Resume.docx", make_docx())
    assert first["stored_name"].endswith("_My_Resume.txt")
    assert store.path_of(first).read_bytes() == SAMPLE_RESUME.read_bytes()
    assert store.path_of(first) != store.path_of(second)
    assert [r["id"] for r in store.list()] == [second["id"], first["id"]]
    assert store.active() is None  # nothing becomes active without being chosen
    store.set_active(first["id"])
    store.set_active(second["id"])
    assert store.active()["id"] == second["id"]
    assert sum(r["is_active"] for r in store.list()) == 1


def test_unreadable_file_is_not_saved(tmp_path):
    store = ResumeStore(tmp_path / "p.db", tmp_path / "resumes")
    with pytest.raises(ExtractionError):
        store.add("bad.pdf", b"garbage")
    assert store.list() == [] and not (tmp_path / "resumes").exists()


def test_intake_import_resume_audits():
    ws = my_workspace()
    rec = intake.import_resume(ws, "sample_resume.txt", SAMPLE_RESUME.read_bytes())
    intake.set_active_resume(ws, rec["id"])
    kinds = [e["kind"] for e in AuditLog(ws.audit_path).read()]
    assert kinds == ["import_resume", "resume_roles_found", "set_active_resume"]
