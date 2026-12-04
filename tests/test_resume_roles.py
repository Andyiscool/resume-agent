"""Employer and project names for the "Where" choices (invented resumes only)."""
import json

import pytest

from src.cassidy import questions as qs
from src.common import intake, llm
from src.common import resume_roles as rr
from src.common.audit import AuditLog
from src.common.jobs import JobStore
from src.common.paths import my_workspace
from src.common.profile import ProfileStore
from src.common.resumes import ResumeStore
from tests.helpers import sample_resume_text
from tests.test_cassidy_analyze import valid_result
from tests.test_questions import proposal

# An invented resume laid out like a typical PDF export: "●" bullets that wrap
# onto the next line, the employer on its own line above "Title; Location; (dates)",
# project headings with a dash, a pipe and a tech-stack list, and short fragments
# from wrapped bullets ("GPU", "2019") that must not become names.
PDF_STYLE = """CASEY MORGAN
casey@example.com
PROFESSIONAL SUMMARY
Support engineer who builds small tools.
TECHNICAL SKILLS
● Languages: Python, Bash, SQL, Go, scripting for
automation, testing
● Tools: Docker, Git, Linux
EDUCATION
Riverbend State University, Riverbend, OR - B.S. Computer Science (2022)
WORK EXPERIENCE
Pinecrest Analytics, Inc.
Support Engineer; Contract, Ashford, Oregon; (11/2024 - Present)
● Triaged support tickets and wrote runbooks for the on-call rotation and escalation paths for
security models
● Built dashboards for
GPU
Harbor & Finch (Coastline.io)
Data Specialist; Freelance, Remote; (Jan 2023 – Oct 2024)
● Reviewed annotations for consistency
Quarry Robotics
IT Intern; Millbrook, Washington; (06/2022 - 09/2022)
● Reimaged laptops and moved user data to Microsoft
2019
PROJECTS
Lanternfish – Log Triage Toolkit | Python, SQLite, Streamlit, Docker
● Wrote parsers that turn raw logs into tickets, with tests on sample data for
T1001, T1002, and T1003 (Example Techniques)
● Added a dashboard
Mailroom Automation - Sorter
● Sorted email with rules
PacketPilotAI
● Classified traffic
Very Long Project Name About Detecting Misplaced Warehouse Pallets Automatically
● Trained a model
CERTIFICATIONS
Example Cert (Issued 07/2025)
"""


def test_sample_resume_names():
    assert rr.extract_roles(sample_resume_text()) == [
        "Brightwater Logistics", "Lakeside Community College", "Inventory Tracker"]


def test_pdf_style_resume_names():
    assert rr.extract_roles(PDF_STYLE) == [
        "Pinecrest Analytics", "Harbor & Finch (Coastline.io)", "Quarry Robotics",
        "Lanternfish", "Mailroom Automation", "PacketPilotAI",
        "Very Long Project Name About Detecting",
    ]


@pytest.mark.parametrize("text", [sample_resume_text(), PDF_STYLE])
def test_names_are_only_short_names(text):
    for name in rr.extract_roles(text):
        assert len(name) <= rr.MAX_NAME
        assert not rr.BULLET.match(name) and "●" not in name and "•" not in name
        assert not rr.DATE_ANY.search(name)                     # no dates
        assert not rr.TITLE_WORDS.search(name)                  # no job titles
        assert not any(sep in name for sep in (";", "|", " – ", " - "))   # no locations or tech lists


def test_one_line_title_employer_format():
    text = "EXPERIENCE\nJunior Analyst, Example Freight Co (invented)    03/2021 - 05/2022\n- Did things\n" \
           "Volunteer Tutor at Westside Library  2019 - 2020\n"
    assert rr.extract_roles(text) == ["Example Freight Co", "Westside Library"]


def test_clean_name_caps_and_strips():
    assert rr.clean_name("● Inventory Tracker (class project)") == "Inventory Tracker"
    assert rr.clean_name("Scale Something (Outlier.ai)") == "Scale Something (Outlier.ai)"
    long = rr.clean_name("Airport Mishandled Luggage Detection System Extra")
    assert len(long) <= 40 and not long.endswith(" ")


# ------------------------------------------------------------------ Where choices
def _ws_with_sample():
    ws = my_workspace()
    intake.load_sample(ws)
    return ws, ResumeStore(ws.db_path, ws.resumes_dir).active()


def _fake_model(monkeypatch, replies):
    calls = []

    def fake(model, system, user, max_tokens):
        calls.append({"system": system, "user": user})
        return replies[len(calls) - 1]

    monkeypatch.setattr(llm, "_call_claude_cli", fake)
    return calls


def test_names_are_stored_with_the_resume_version_once():
    ws, resume = _ws_with_sample()
    found = intake.resume_roles(ws, resume)
    assert found["names"] == ["Brightwater Logistics", "Lakeside Community College", "Inventory Tracker"]
    assert found["source"] == "code"
    kinds = [e["kind"] for e in AuditLog(ws.audit_path).read()]
    assert kinds.count("resume_roles_found") == 1
    intake.resume_roles(ws, resume)
    assert [e["kind"] for e in AuditLog(ws.audit_path).read()].count("resume_roles_found") == 1


def test_where_choices_contain_only_names(monkeypatch):
    ws, _ = _ws_with_sample()
    job = JobStore(ws.db_path).list(confirmed_only=True)[0]
    prop = proposal()
    for q in prop["questions"]:   # the model tries to slip bullets and long text in
        if q["kind"] == "skill":
            q["where_order"] = ["- Triage and close help-desk tickets from warehouse staff.",
                                "IT Support Specialist, Brightwater Logistics (invented company)    06/2024",
                                "Lakeside Community College"]
    _fake_model(monkeypatch, [json.dumps(valid_result()), json.dumps(prop)])
    intake.run_analysis(ws, job["id"])
    qset = intake.prepare_questions(ws, job["id"])
    stored = intake.resume_roles(ws, ResumeStore(ws.db_path, ws.resumes_dir).active())["names"]
    for q in qset["questions"]:
        if q["kind"] != "skill":
            continue
        assert q["where_options"] == [*["Lakeside Community College"],
                                      *[n for n in stored if n != "Lakeside Community College"],
                                      qs.WHERE_PERSONAL, qs.WHERE_ELSE]
        for choice in q["where_options"]:
            assert len(choice) <= 40 and not rr.BULLET.match(choice) and not rr.DATE_ANY.search(choice)


def test_edited_name_appears_in_next_question_set(monkeypatch):
    ws, resume = _ws_with_sample()
    job = JobStore(ws.db_path).list(confirmed_only=True)[0]
    saved, notes = intake.save_resume_roles(
        ws, resume["id"], ["Brightwater", "", "Inventory Tracker", "Home Lab Server Build", "● Lakeside"])
    assert saved["names"] == ["Brightwater", "Inventory Tracker", "Home Lab Server Build", "Lakeside"]
    assert saved["source"] == "edited" and notes == ["'● Lakeside' saved as 'Lakeside'"]
    assert AuditLog(ws.audit_path).read()[-1]["kind"] == "resume_roles_edited"
    _fake_model(monkeypatch, [json.dumps(valid_result()), json.dumps(proposal())])
    intake.run_analysis(ws, job["id"])
    qset = intake.prepare_questions(ws, job["id"])
    bash = next(q for q in qset["questions"] if q["subject"] == "Bash")
    # The model ranks "Inventory Tracker" most likely for Bash; the rest follow in stored order.
    assert bash["where_options"] == ["Inventory Tracker", "Brightwater", "Home Lab Server Build", "Lakeside",
                                     qs.WHERE_PERSONAL, qs.WHERE_ELSE]
    assert "Lakeside Community College" not in bash["where_options"]       # removed on the Intake tab


def test_hands_on_answer_stores_names_exactly_as_shown(tmp_path):
    from src.common.prompt_parser import parse_prompt
    from tests.helpers import sample_prompt_text
    store = ProfileStore(tmp_path / "p.db")
    store.replace_import(parse_prompt(sample_prompt_text()), "s", sample_prompt_text())
    roles = ["Harbor & Finch (Coastline.io)", "Lanternfish"]
    questions, _ = qs.build_questions(proposal(), store=store, resume_text=sample_resume_text(), roles=roles)
    bash = next(q for q in questions if q["subject"] == "Bash")
    qs.apply_answers(questions, {bash["id"]: {"level": qs.LEVEL_A, "where": roles + [qs.WHERE_PERSONAL],
                                              "what": ["Wrote a short shell script"]}}, store, {"id": 1})
    entry = next(h for h in store.hands_on() if h["skill"] == "Bash")
    assert entry["where_used"] == "Harbor & Finch (Coastline.io), Lanternfish, Personal or self-study project"


def test_model_fallback_only_when_code_finds_nothing(monkeypatch):
    ws = my_workspace()
    text = "Casey Morgan\nI worked at Pinecrest Analytics on support and built Lanternfish.\n"
    record = intake.import_resume(ws, "plain.txt", text.encode())
    assert intake.resume_roles(ws, record)["source"] == "none"
    calls = _fake_model(monkeypatch, ['{"names": ["Pinecrest Analytics", "Lanternfish", "Invented Corp"]}'])
    found = intake.resume_roles(ws, record, use_model=True)
    assert found["names"] == ["Pinecrest Analytics", "Lanternfish"]     # names not in the resume are dropped
    assert found["source"] == "model" and len(calls) == 1
    intake.resume_roles(ws, record, use_model=True)                      # stored: not asked again
    assert len(calls) == 1
