"""Stage 4: Max's suggestions, the fact gate, decisions and drafts (model mocked, sample data only)."""
import json

import pytest

from src.common import intake, llm
from src.common.audit import AuditLog
from src.common.jobs import JobStore
from src.common.paths import my_workspace
from src.common.profile import ProfileStore
from src.common.resumes import ResumeStore
from src.max import drafts as dr
from src.max import gate
from src.max import resume_doc as rd
from tests.helpers import sample_resume_text
from tests.test_cassidy_analyze import valid_result

HEADER = "IT Support Specialist, Brightwater Logistics (invented company)    06/2024 - Present"
TICKETS = "Triage and close help-desk tickets from warehouse staff."
PY = "Write Python scripts that clean CSV exports from the shipment system."
SQL = "Write SQL queries that join shipment tables for weekly reports."
WALKIN = "Answered walk-in and phone requests from students and staff."
ROUTED = "Logged and routed tickets in the campus ticketing system."
PROJECT = "Built a small Python app to track lab equipment; kept the code in Git."
DEGREE = "A.S. Information Technology, Lakeside Community College (invented), 2024"


def s(type_, section, targets, proposed, *, entry="", evidence=None, reason="Fits the job.",
      requirement="Hands-on Python scripting", number_wanted="", weaker=""):
    return {"type": type_, "section": section, "target_lines": targets, "target_entry": entry, "proposed": proposed,
            "requirement": requirement, "evidence": evidence or {"source": "resume", "text": targets[0] if targets
                                                                 else PY},
            "reason": reason, "number_wanted": number_wanted, "weaker_than_keyword": weaker}


def py_answer(what="scheduled a nightly report"):
    return {"source": "saved answer", "skill": "Python", "where": "Brightwater Logistics", "what": what,
            "text": "Python (Brightwater Logistics, class project): wrote scripts that clean CSV exports; "
                    "scheduled a nightly report"}


def reply() -> dict:
    return {
        "key_terms": ["Python", "SQL", "Docker", "Linux", "ticketing system", "Terraform",
                      "Jira Service Management", "on-call rotation", "label printers", "Bash"],
        "suggestions": [
            # 0 rewrite, passes
            s("rewrite", "experience", [PY], "Write Python scripts that clean CSV exports for weekly reports.",
              number_wanted="How many CSV exports do the scripts clean each week?"),
            # 1 studied-only skill
            s("rewrite", "experience", [SQL], "Write SQL queries and package reports as Docker containers.",
              requirement="Experience building and running Docker containers"),
            # 2 invented number
            s("rewrite", "experience", [TICKETS], "Triage and close 40 help-desk tickets a week from warehouse staff.",
              requirement="Experience with a ticketing system"),
            # 3 hands-on skill under the wrong role
            s("add", "experience", [], "Wrote SQL joins across shipment tables.", entry="Lakeside Community College",
              evidence={"source": "saved answer", "skill": "SQL queries", "where": "Brightwater Logistics",
                        "what": "wrote joins across shipment tables",
                        "text": "SQL queries (Brightwater Logistics): wrote joins across shipment tables"},
              requirement="Working knowledge of SQL"),
            # 4 add under the right role, from the picked What
            s("add", "experience", [], "Schedule a nightly report with Python.", entry="Brightwater Logistics",
              evidence=py_answer()),
            # 5 cut an unrelated bullet, passes
            s("cut", "experience", [WALKIN], "", reason="Least related to the job."),
            # 6 cut an employer/title/date line
            s("cut", "experience", [HEADER], "", reason="Old role."),
            # 7 cut a skills item a bullet mentions
            s("cut", "skills", ["Git"], "", reason="Not in the post."),
            # 8 merge two bullets, passes
            s("merge", "experience", [PY, SQL],
              "Write Python scripts and SQL queries that clean CSV exports and join shipment tables.",
              requirement="Working knowledge of SQL"),
            # 9 reorder, passes
            s("reorder", "experience", [SQL, PY], "", entry="Brightwater Logistics"),
            # 10 cut the degree
            s("cut", "experience", [DEGREE], "", reason="Not needed."),
            # 11 skills-list-only entry in a bullet
            s("add", "experience", [], "Set up label printers for warehouse staff.", entry="Brightwater Logistics",
              evidence={"source": "saved answer", "skill": "label printers", "text": "label printers"},
              requirement="Experience supporting barcode scanners or label printers"),
            # 12 skills-list-only entry in the skills section: allowed
            s("add", "skills", [], "label printers", evidence={"source": "saved answer", "skill": "label printers",
                                                               "text": "label printers"},
              requirement="Experience supporting barcode scanners or label printers"),
            # 13 a line that is not in the resume
            s("rewrite", "experience", ["Managed the whole IT department."], "Ran the IT department."),
        ],
    }


def _fake_model(monkeypatch, replies):
    calls = []

    def fake(model, system, user, max_tokens):
        calls.append({"system": system, "user": user})
        return replies[len(calls) - 1]

    monkeypatch.setattr(llm, "_call_claude_cli", fake)
    return calls


@pytest.fixture
def made(monkeypatch):
    ws = my_workspace()
    intake.load_sample(ws)
    job = JobStore(ws.db_path).list(confirmed_only=True)[0]
    calls = _fake_model(monkeypatch, [json.dumps(valid_result()), json.dumps(reply())])
    intake.run_analysis(ws, job["id"])
    draft = dr.create_draft(ws, job["id"])
    return ws, draft, calls


def by_order(draft):
    return {x["model_order"]: x for x in draft["data"]["suggestions"]}


def session(ws, draft):
    return dr.open_session(ws, draft["id"])


# ------------------------------------------------------------------ resume structure
def test_parse_round_trips_and_finds_roles():
    text = sample_resume_text().strip()
    doc = rd.parse(text)
    assert doc.render() == text
    names = [e.name for e in doc.entries.values()]
    assert names == ["Brightwater Logistics", "Lakeside Community College", "Inventory Tracker"]
    assert doc.entries["e0"].current and not doc.entries["e1"].current
    kinds = {n.text: n.kind for n in doc.nodes if n.text}
    assert kinds[HEADER] == "entry_header" and kinds[DEGREE] == "fixed" and kinds[PY] == "bullet"


def test_protected_lines_refuse_every_edit():
    doc = rd.parse(sample_resume_text().strip())
    header = next(n for n in doc.nodes if n.text == HEADER)
    degree = next(n for n in doc.nodes if n.text == DEGREE)
    for node in (header, degree):
        for op in ({"op": "remove", "node": node.id}, {"op": "replace", "node": node.id, "text": "x"}):
            with pytest.raises(rd.ProtectedLineError):
                doc.apply(op)
    assert doc.render() == sample_resume_text().strip()


# ------------------------------------------------------------------ the fact gate
def test_model_call_uses_rules_and_structure(made):
    ws, draft, calls = made
    system, user = calls[1]["system"], calls[1]["user"]
    assert system.startswith("RULES\n1. Use only facts from the resume")
    assert "You are Max" in system
    assert 'ROLE "Brightwater Logistics" (current role: present tense)' in user
    assert "Docker (studied-only)" in user and "[skills list only: never in a bullet]" in user
    assert [e for e in AuditLog(ws.audit_path).read() if e["kind"] == "agent_call"][-1]["agent"] == "max"


def test_studied_only_skill_in_a_proposed_line_is_blocked(made):
    _, draft, _ = made
    sug = by_order(draft)[1]
    assert sug["status"] == "blocked"
    assert any("'Docker' is on your studied-only list" in r for r in sug["gate"]["reasons"])


def test_invented_number_is_blocked(made):
    _, draft, _ = made
    sug = by_order(draft)[2]
    assert sug["status"] == "blocked"
    assert any("'40' is not a number" in r for r in sug["gate"]["reasons"])


def test_hands_on_skill_under_the_wrong_role_is_blocked(made):
    _, draft, _ = made
    sug = by_order(draft)[3]
    assert sug["status"] == "blocked"
    reasons = " ".join(sug["gate"]["reasons"])
    assert "not at Lakeside Community College" in reasons


def test_add_from_hands_on_answer_under_its_where_passes(made):
    _, draft, _ = made
    good = by_order(draft)[4]
    assert good["status"] == "pending", good["gate"]
    list_only = by_order(draft)[11]
    assert list_only["status"] == "blocked"
    assert any("skills list only" in r for r in list_only["gate"]["reasons"])
    assert by_order(draft)[12]["status"] == "pending"            # skills list only -> skills section is fine


def test_structure_limits(made):
    _, draft, _ = made
    o = by_order(draft)
    assert o[6]["status"] == "blocked" and any("never changed or removed" in r for r in o[6]["gate"]["reasons"])
    assert o[10]["status"] == "blocked" and any("kept as written" in r for r in o[10]["gate"]["reasons"])
    assert o[7]["status"] == "blocked" and any("mentions 'Git'" in r for r in o[7]["gate"]["reasons"])
    assert o[13]["status"] == "blocked" and any("not a line in your resume" in r for r in o[13]["gate"]["reasons"])
    for k in (0, 5, 8, 9):
        assert o[k]["status"] == "pending", (k, o[k]["gate"])


def test_gate_on_names_titles_outcomes_and_copied_phrases(made):
    ws, draft, _ = made
    ses = session(ws, draft)
    sug = by_order(ses.draft)[0]

    def reasons(text):
        return " ".join(gate.check(sug, ses.facts.original, ses.facts, text)["reasons"])

    assert "'Acme' is not in your resume" in reasons("Write Python scripts for Acme exports.")
    assert "job title" in reasons("Write Python scripts as team lead.")
    assert "claims a result" in reasons("Write Python scripts that reduced manual work.")
    assert "copies a phrase" in reasons("Write Python scripts to automate account setup and nightly data checks.")
    assert "'three' is not a number" in reasons("Write three Python scripts that clean CSV exports.")
    assert reasons("Write Python scripts that clean CSV exports for weekly reports.") == ""


def test_every_hands_on_placement_rule_reads_the_where():
    ws = my_workspace()
    intake.load_sample(ws)
    facts = gate.build_facts(ProfileStore(ws.db_path), sample_resume_text())
    lakeside = facts.original.entries["e1"]
    tracker = facts.original.entries["e2"]
    # Linux is hands-on only at "home lab": no role or project may carry it.
    assert any("hands-on at home lab" in r for r in gate.check_text("Set up Linux file servers.", "bullet",
                                                                     tracker, facts))
    # Python's Where includes "class project", which is the Inventory Tracker's header.
    assert gate.check_text("Wrote Python scripts.", "bullet", tracker, facts) == []
    assert gate.check_text("Wrote Python scripts.", "bullet", lakeside, facts)
    # Studied-only aliases are caught too.
    assert gate.check_text("Captured traffic with Wireshark.", "bullet", lakeside, facts)


# ------------------------------------------------------------------ decisions
def test_edited_suggestion_is_rechecked(made):
    ws, draft, _ = made
    ses = session(ws, draft)
    sid = by_order(ses.draft)[0]["id"]
    bad = ses.edit(sid, "Write Python scripts that clean 300 CSV exports with Docker.")
    assert not bad["ok"] and ses.sug(sid)["status"] == "pending"
    assert any("Docker" in r for r in bad["reasons"]) and any("'300'" in r for r in bad["reasons"])
    assert "300" not in ses.working_text()
    good = ses.edit(sid, "Write Python scripts that clean CSV exports from the shipment system each night.")
    assert good["ok"] and ses.sug(sid)["status"] == "edited"
    assert "each night" in ses.working_text()
    stages = [e["stage"] for e in AuditLog(ws.audit_path).read() if e["kind"] == "max_gate"
              and e["suggestion"] == sid]
    assert stages == ["shown", "edited", "edited"]


def test_rejecting_everything_leaves_the_import_unchanged(made):
    ws, draft, _ = made
    ses = session(ws, draft)
    resume = ResumeStore(ws.db_path, ws.resumes_dir).get(draft["resume_id"])
    raw = ResumeStore(ws.db_path, ws.resumes_dir).path_of(resume).read_bytes()
    for sug in ses.suggestions:
        ses.reject(sug["id"])
    assert ses.working_text() == resume["text"]
    again = dr.open_session(ws, draft["id"])                         # saved and reloaded
    assert again.working_text() == resume["text"]
    assert all(x["status"] == "rejected" for x in again.suggestions)
    assert dr.DraftStore(ws.db_path).get(draft["id"])["working_text"] == resume["text"]
    assert ResumeStore(ws.db_path, ws.resumes_dir).get(resume["id"])["text"] == resume["text"]
    assert ResumeStore(ws.db_path, ws.resumes_dir).path_of(resume).read_bytes() == raw


def test_accepting_never_touches_the_import_and_preview_updates(made):
    ws, draft, _ = made
    ses = session(ws, draft)
    o = by_order(ses.draft)
    before = ResumeStore(ws.db_path, ws.resumes_dir).get(draft["resume_id"])["text"]
    assert ses.working_text() == before                              # nothing changes until you accept
    ses.accept(o[9]["id"])                                           # reorder: SQL first
    text = ses.working_text()
    assert text.index(SQL) < text.index(PY)
    ses.accept(o[4]["id"])
    assert "- Schedule a nightly report with Python." in ses.working_text()
    assert ResumeStore(ws.db_path, ws.resumes_dir).get(draft["resume_id"])["text"] == before


def test_employer_title_or_date_can_never_be_removed(made):
    ws, draft, _ = made
    ses = session(ws, draft)
    header = by_order(ses.draft)[6]
    refused = ses.accept(header["id"])
    assert not refused["ok"] and ses.sug(header["id"])["status"] == "blocked"
    # Accept every other suggestion that passed, including cuts and merges: the protected lines stay.
    ses.accept_all()
    text = ses.working_text()
    for line in (HEADER, "Help Desk Assistant, Lakeside Community College (invented)    09/2022 - 05/2024",
                 "Inventory Tracker (class project)", DEGREE):
        assert line in text
    # Even a hand-made suggestion that sneaks past the model cannot remove one.
    sneaky = {"id": "x1", "type": "cut", "section": "experience", "entry_id": "e0", "entry_name": "",
              "targets": [{"node": next(n.id for n in ses.facts.original.nodes if n.text == HEADER),
                           "item": None, "text": HEADER}], "proposed": "", "evidence": {"source": "resume",
                                                                                         "text": HEADER}}
    assert not gate.check(sneaky, ses.working()[0], ses.facts)["ok"]


def test_cutting_the_last_bullet_or_last_result_is_refused():
    ws = my_workspace()
    intake.load_sample(ws)
    text = sample_resume_text().replace(
        "- Logged and routed tickets in the campus ticketing system.",
        "- Logged and routed tickets in the campus ticketing system, which helped staff find answers faster.")
    facts = gate.build_facts(ProfileStore(ws.db_path), text)
    doc = facts.original
    tracker = next(n for n in doc.nodes if n.text == PROJECT)
    result_line = next(n for n in doc.nodes if n.text.startswith("Logged and routed"))
    cut = {"id": "c1", "type": "cut", "section": "projects", "entry_id": None, "entry_name": "",
           "targets": [{"node": tracker.id, "item": None, "text": tracker.text}], "proposed": "",
           "evidence": {"source": "resume", "text": tracker.text}}
    assert any("no bullets" in r for r in gate.check(cut, doc, facts)["reasons"])
    cut2 = {**cut, "targets": [{"node": result_line.id, "item": None, "text": result_line.text}],
            "evidence": {"source": "resume", "text": result_line.text}}
    assert any("result" in r for r in gate.check(cut2, doc, facts)["reasons"])


def test_restore_brings_a_cut_line_back(made):
    ws, draft, _ = made
    ses = session(ws, draft)
    cut = by_order(ses.draft)[5]
    ses.accept(cut["id"])
    assert WALKIN not in ses.working_text()
    removed = ses.removed()
    assert [r["line"] for r in removed] == [WALKIN] and removed[0]["why"] == "Least related to the job."
    ses.restore(cut["id"])
    assert WALKIN in ses.working_text() and ses.removed() == []
    assert ses.working_text() == ResumeStore(ws.db_path, ws.resumes_dir).get(draft["resume_id"])["text"]
    # Restoring a merge brings both lines back.
    merge = by_order(ses.draft)[8]
    ses.accept(merge["id"])
    assert PY not in ses.working_text() and SQL not in ses.working_text()
    assert {r["line"] for r in ses.removed()} == {PY, SQL}
    ses.restore(merge["id"])
    assert PY in ses.working_text() and SQL in ses.working_text()


def test_accept_rechecks_against_the_working_resume(made):
    ws, draft, _ = made
    ses = session(ws, draft)
    o = by_order(ses.draft)
    ses.accept(o[8]["id"])                       # merge removes the Python and SQL lines
    refused = ses.accept(o[0]["id"])             # the rewrite targets a line that is gone now
    assert not refused["ok"] and ses.sug(o[0]["id"])["status"] == "blocked"
    assert any("already changed" in r or "no longer" in r for r in refused["reasons"])


def test_numbers_max_would_like_are_saved_and_then_usable(made):
    ws, draft, _ = made
    ses = session(ws, draft)
    wanted = ses.numbers_wanted()
    assert [w["question"] for w in wanted] == ["How many CSV exports do the scripts clean each week?"]
    sid = wanted[0]["suggestion"]
    assert not ses.edit(sid, "Write Python scripts that clean 12 CSV exports each week.")["ok"]
    topic = ses.save_figure(sid, "12 CSV exports each week")
    answers = {a["topic"]: a["answer"] for a in ProfileStore(ws.db_path).other_answers()}
    assert answers[topic] == "12 CSV exports each week"
    assert ses.edit(sid, "Write Python scripts that clean 12 CSV exports each week.")["ok"]
    assert "12 CSV exports" in ses.working_text()
    assert dr.open_session(ws, draft["id"]).numbers_wanted()[0]["value"] == "12 CSV exports each week"


def test_keyword_coverage(made):
    ws, draft, _ = made
    ses = session(ws, draft)
    terms = ses.draft["data"]["key_terms"]
    assert "Bash" not in terms                                       # not in the job post
    cov = {r["term"]: r["status"] for r in ses.coverage()}
    assert cov["Python"] == dr.ON_RESUME and cov["SQL"] == dr.ON_RESUME
    assert cov["Docker"] == dr.STUDIED
    assert cov["Terraform"] == dr.GAP and cov["Jira Service Management"] == dr.GAP
    assert cov["on-call rotation"] == dr.GAP
    assert cov["label printers"] == dr.AVAILABLE
    ses.accept(by_order(ses.draft)[12]["id"])                       # add "label printers" to the skills line
    assert {r["term"]: r["status"] for r in ses.coverage()}["label printers"] == dr.ON_RESUME
    for row in ses.coverage():                                       # never covered unless the gate allows it
        if row["status"] == dr.ON_RESUME:
            assert gate.check_text(row["term"], "skills", None, ses.facts) == []


def test_suggestions_for_the_strongest_overlaps_come_first(made):
    _, draft, _ = made
    ranks = [x["overlap_rank"] for x in draft["data"]["suggestions"]]
    assert ranks == sorted(ranks)
    assert draft["data"]["suggestions"][0]["requirement"] == "Hands-on Python scripting"


def test_everything_is_audited(made):
    ws, draft, _ = made
    ses = session(ws, draft)
    o = by_order(ses.draft)
    ses.accept(o[5]["id"])
    ses.reject(o[0]["id"])
    ses.restore(o[5]["id"])
    entries = AuditLog(ws.audit_path).read()
    kinds = [e["kind"] for e in entries]
    n = len(draft["data"]["suggestions"])
    assert kinds.count("max_suggestion") == n
    assert sum(1 for e in entries if e["kind"] == "max_gate" and e["stage"] == "shown") == n
    actions = [e["action"] for e in entries if e["kind"] == "max_decision"]
    assert actions == ["accept", "reject", "restore"]
    assert any(e["kind"] == "max_gate" and e["stage"] == "before apply" for e in entries)
    assert "max_draft_saved" in kinds


def test_drafts_are_kept_per_job(made, monkeypatch):
    ws, draft, _ = made
    ses = session(ws, draft)
    ses.accept(by_order(ses.draft)[4]["id"])
    _fake_model(monkeypatch, [json.dumps(reply())])
    second = dr.create_draft(ws, draft["job_id"])
    listed = dr.DraftStore(ws.db_path).for_job(draft["job_id"])
    assert [d["id"] for d in listed] == [second["id"], draft["id"]]
    first = dr.open_session(ws, draft["id"])
    assert by_order(first.draft)[4]["status"] == "accepted"
    assert "Schedule a nightly report" in first.working_text()
    assert dr.DraftStore(ws.db_path).for_job(draft["job_id"] + 99) == []


# ------------------------------------------------------------------ the Max tab
def test_max_tab_renders_and_buttons_go_through_the_gate(made):
    from pathlib import Path

    from streamlit.testing.v1 import AppTest

    ws, draft, _ = made
    app = Path(__file__).resolve().parents[1] / "src" / "app" / "main.py"
    at = AppTest.from_file(str(app), default_timeout=30).run()
    assert not at.exception
    assert any(b.label == "Accept all that passed (6)" for b in at.button)
    assert len([e for e in at.error if e.value.startswith("Blocked by the fact gate")]) == 8
    next(b for b in at.button if b.label.startswith("Accept all")).click().run()
    assert not at.exception
    ses = dr.open_session(ws, draft["id"])
    assert sum(x["status"] in dr.APPLIED for x in ses.suggestions) == 5    # the merge is refused on the draft
    assert any(b.label == "Restore" for b in at.button)
