import json

import pytest

from src.cassidy import questions as qs
from src.common import intake, llm
from src.common.audit import AuditLog
from src.common.jobs import JobStore
from src.common.paths import my_workspace
from src.common.profile import LEVELS, ProfileStore
from src.common.prompt_export import export_prompt
from src.common.prompt_parser import parse_prompt
from tests.helpers import sample_prompt_text, sample_resume_text
from tests.test_cassidy_analyze import row, valid_result


def proposal() -> dict:
    def skill(subject, importance=3, what=None, where=None, example="", requirement=None):
        return {"kind": "skill", "subject": subject, "example": example, "importance": importance,
                "requirement": requirement or f"Needs {subject}",
                "what_choices": what or ["Followed a tutorial", "Used it in a small project"],
                "where_order": where or []}

    return {
        "resume_roles": ["Inventory Tracker (class project)", "Made-up Role at Nowhere Inc"],
        "questions": [
            {"kind": "open", "subject": "Preferred start date", "question": "When could you start?",
             "requirement": "Start date", "importance": 5},
            skill("Docker", 5),                                   # studied only -> skipped
            skill("Python", 5),                                   # hands-on + resume -> skipped
            skill("Terraform", 2),                                # will learn -> skipped
            skill("Wireshark", 2),                                # alias of a studied-only item -> skipped
            skill("Jira or Confluence", 4, what=["Logged tickets in Jira", "Edited Confluence pages",
                                                 "Searched tickets"]),
            skill("Bash", 4, example="writing a shell script to rename files",
                  what=["Ran commands in a terminal", "Wrote a short shell script",
                        "Automated backups for 500 servers", "Cut deploy time by 40%"],
                  where=["Inventory Tracker (class project)"], requirement="Shell scripting with Bash"),
            skill("Barcode scanners", 3, requirement="Supporting barcode scanners"),
            {"kind": "choice", "subject": "On-call rotation", "question": "Can you take a turn on call?",
             "choices": ["Yes", "Yes, with notice", "No"], "requirement": "On-call", "importance": 4},
            {"kind": "choice", "subject": "Relocating", "question": "Would you relocate for this job?",
             "choices": ["Yes", "No"], "requirement": "Location", "importance": 3, "job_specific": True},
            {"kind": "choice", "subject": "Travel", "question": "Can you travel?",
             "choices": ["Yes", "No"], "requirement": "Travel", "importance": 2},   # already answered
        ],
    }


@pytest.fixture
def store(tmp_path):
    s = ProfileStore(tmp_path / "p.db")
    text = sample_prompt_text()
    s.replace_import(parse_prompt(text), "sample_prompt.txt", text)
    return s


def build(store, prop=None):
    return qs.build_questions(prop or proposal(), store=store, resume_text=sample_resume_text())


def by_subject(questions):
    return {q["subject"]: q for q in questions}


# ------------------------------------------------------------------ building
def test_already_answered_skills_are_never_asked(store):
    questions, report = build(store)
    subjects = set(by_subject(questions))
    assert not subjects & {"Docker", "Python", "Terraform", "Wireshark", "Travel"}
    reasons = {s["subject"]: s["reason"] for s in report["skipped"]}
    assert reasons["Docker"] == "already in your profile as 'Docker'"
    assert reasons["Wireshark"].startswith("already in your profile as 'Network packet analysis")
    assert reasons["Python"] == "already in your profile as 'Python'"
    assert reasons["Travel"] == "already in your other answers"


def test_answered_skill_is_not_asked_again(store):
    job = {"id": 1, "company": "Northfield Parcel Co."}
    questions, _ = build(store)
    bash = by_subject(questions)["Bash"]
    qs.apply_answers(questions, {bash["id"]: {"level": qs.LEVEL_C}}, store, job)
    again, report = build(store)
    assert "Bash" not in by_subject(again)
    assert any(s["subject"] == "Bash" for s in report["skipped"])


def test_no_question_joins_two_skills(store):
    questions, report = build(store)
    for q in questions:
        if q["kind"] == "skill":
            assert not any(sep in q["subject"] for sep in (" or ", ",", ";"))
            assert q["text"] == f"What is your experience with {q['subject']}?"
            assert " or " not in q["text"]
    assert {"Jira", "Confluence"} <= set(by_subject(questions))
    assert report["split"] == [{"from": "Jira or Confluence", "to": ["Jira", "Confluence"]}]
    # Choices that name the other skill are not carried into the split question.
    assert not any("Confluence" in c for c in by_subject(questions)["Jira"]["what_options"])


def test_skill_question_parts(store):
    questions, report = build(store)
    bash = by_subject(questions)["Bash"]
    assert qs.LEVEL_OPTIONS == ("A. Hands-on (I used it in a job or project)",
                                "B. Studied only (course or certification prep, or learning it now)",
                                "C. Will learn", "D. No")
    # Where: resume roles by name, the model's most likely first, then the two fixed options.
    assert bash["where_options"][0] == "Inventory Tracker (class project)"
    assert bash["where_options"][-2:] == [qs.WHERE_PERSONAL, qs.WHERE_ELSE]
    assert "IT Support Specialist, Brightwater Logistics (invented company)" in bash["where_options"]
    assert "Made-up Role at Nowhere Inc" not in bash["where_options"]       # not in the resume
    # What: modest choices only, plus "Something else".
    assert bash["what_options"] == ["Ran commands in a terminal", "Wrote a short shell script", qs.WHAT_ELSE]
    assert set(report["dropped_choices"]) == {"Automated backups for 500 servers", "Cut deploy time by 40%"}
    assert bash["example"] == "writing a shell script to rename files"


def test_order_and_numbering(store):
    questions, _ = build(store)
    assert [q["number"] for q in questions] == list(range(1, len(questions) + 1))
    kinds = [q["kind"] for q in questions]
    assert kinds[-1] == "open" and "open" not in kinds[:-1]          # open questions last
    imps = [q["importance"] for q in questions if q["kind"] != "open"]
    assert imps == sorted(imps, reverse=True)


# ------------------------------------------------------------------ saving
JOB = {"id": 7, "company": "Northfield Parcel Co.", "title": "IT Operations Analyst"}


def test_hands_on_without_where_or_what_is_skills_list_only(store):
    questions, _ = build(store)
    q = by_subject(questions)
    out = qs.apply_answers(questions, {
        q["Bash"]["id"]: {"level": qs.LEVEL_A, "where": [], "what": []},
        q["Jira"]["id"]: {"level": qs.LEVEL_A, "where": [qs.WHERE_PERSONAL], "what": []},
        q["Barcode scanners"]["id"]: {"level": qs.LEVEL_A, "where": [qs.WHERE_ELSE], "where_other": "Volunteer shift",
                                      "what": [qs.WHAT_ELSE], "what_other": "Paired a scanner"},
    }, store, JOB)
    hands = {h["skill"]: h for h in store.hands_on()}
    assert hands["Bash"]["where_used"] == "" and hands["Bash"]["what_did"] == ""
    assert store.is_skills_list_only(hands["Bash"]) and store.is_skills_list_only(hands["Jira"])
    assert hands["Jira"]["where_used"] == qs.WHERE_PERSONAL
    assert hands["Barcode scanners"] == {"skill": "Barcode scanners", "where_used": "Volunteer shift",
                                         "what_did": "Paired a scanner"}
    assert not store.is_skills_list_only(hands["Barcode scanners"])
    flags = {i["skill"]: i["skills_list_only"] for i in out["saved"] if "skill" in i}
    assert flags == {"Bash": True, "Jira": True, "Barcode scanners": False}


def test_skipped_questions_are_not_saved_as_no(store):
    questions, _ = build(store)
    q = by_subject(questions)
    before_no = store.no_skills()
    out = qs.apply_answers(questions, {q["Bash"]["id"]: {"level": qs.LEVEL_D}}, store, JOB)
    assert store.no_skills() == [*before_no, "Bash"]          # answered D is saved
    assert "Jira" in out["skipped_skills"] and "Confluence" in out["skipped_skills"]
    assert store.level_of("Jira") is None and store.level_of("Confluence") is None
    # Skipped open and non-skill questions go to not-given-yet.
    items = [n["item"] for n in store.not_given_yet()]
    assert {"Preferred start date", "On-call rotation", "Relocating"} <= set(items)
    # They are asked again next time.
    again, _ = build(store)
    assert {"Jira", "Confluence"} <= set(by_subject(again))


def test_upgraded_answer_leaves_skill_in_exactly_one_list(store):
    questions, _ = build(store)
    bash = by_subject(questions)["Bash"]
    qs.apply_answers(questions, {bash["id"]: {"level": qs.LEVEL_B}}, store, JOB)
    assert "Bash" in store.studied_only()
    qs.apply_answers([bash], {bash["id"]: {"level": qs.LEVEL_A, "where": ["Inventory Tracker (class project)"],
                                           "what": ["Wrote a short shell script"]}}, store, JOB)
    assert [t for t, _, _ in store.find_skill("Bash")] == ["hands_on"]
    # An existing hands-on skill is extended, not duplicated; a studied-only one moves.
    store.set_skill("Linux", "hands_on", ["Personal or self-study project"], ["Set up a web server"])
    store.set_skill("Docker", "hands_on", ["Inventory Tracker (class project)"], ["Ran a container"])
    linux = [h for h in store.hands_on() if h["skill"] == "Linux"]
    assert len(linux) == 1 and linux[0]["where_used"] == "home lab, Personal or self-study project"
    assert linux[0]["what_did"] == "set up a file server; managed user accounts; Set up a web server"
    assert "Docker" not in store.studied_only()
    for skill in ("Bash", "Linux", "Docker"):
        assert len(store.find_skill(skill)) == 1
    # A correction downwards moves it too.
    store.set_skill("Docker", "will_learn")
    assert [t for t, _, _ in store.find_skill("Docker")] == ["will_learn"]


def test_non_skill_answers_and_job_specific_topics(store):
    questions, _ = build(store)
    q = by_subject(questions)
    qs.apply_answers(questions, {
        q["On-call rotation"]["id"]: {"choice": "Yes, with notice"},
        q["Relocating"]["id"]: {"choice": "Yes"},
        q["Preferred start date"]["id"]: {"text": "Two weeks after an offer"},
    }, store, JOB)
    answers = {a["topic"]: a["answer"] for a in store.other_answers()}
    assert answers["On-call rotation"] == "Yes, with notice"
    assert answers["Preferred start date"] == "Two weeks after an offer"
    [reloc] = [t for t in answers if t.startswith("Relocating (")]
    assert reloc.startswith("Relocating (Northfield Parcel Co., 20") and answers[reloc] == "Yes"
    # Answering again rewrites rather than duplicates.
    store.set_other_answer("On-call rotation", "No")
    assert [a["answer"] for a in store.other_answers() if a["topic"] == "On-call rotation"] == ["No"]


def test_export_then_import_gives_the_same_store(store, tmp_path):
    questions, _ = build(store)
    q = by_subject(questions)
    qs.apply_answers(questions, {
        q["Bash"]["id"]: {"level": qs.LEVEL_A, "where": ["IT Support Specialist, Brightwater Logistics (invented company)"],
                          "what": ["Wrote a short shell script"]},
        q["Jira"]["id"]: {"level": qs.LEVEL_A},
        q["Confluence"]["id"]: {"level": qs.LEVEL_B},
        q["Relocating"]["id"]: {"choice": "Yes"},
    }, store, JOB)
    store.set_skill("Docker", "hands_on", [], ["Ran a container (locally)"])
    text = export_prompt(store)
    copy = ProfileStore(tmp_path / "copy.db")
    parsed = parse_prompt(text)
    copy.replace_import(parsed, "export.txt", text)
    assert parsed.warnings == []
    assert copy.snapshot() == store.snapshot()
    assert export_prompt(copy).split("\n", 1)[1] == text.split("\n", 1)[1]   # stable after a second round trip


def test_export_from_intake_is_audited():
    ws = my_workspace()
    intake.load_sample(ws)
    text = intake.export_prompt_text(ws)
    assert "Hands-on (where, and what I did):" in text and "RULES" in text
    assert AuditLog(ws.audit_path).read()[-1]["kind"] == "export_prompt"


# ------------------------------------------------------------------ sentences
def test_verify_sentence_rejects_anything_not_in_the_facts():
    corpus = sample_resume_text() + "\nStudied only (not hands-on):\n- Jira\n"
    good = {"skill": "Jira", "kind": "interview",
            "sentence": "I studied Jira, and the closest thing I have done is triaging help-desk tickets "
                        "at Brightwater Logistics.",
            "facts_used": ["Triage and close help-desk tickets from warehouse staff.",
                           "IT Support Specialist, Brightwater Logistics"]}
    assert qs.verify_sentence(good, corpus=corpus) == []
    bad = {**good, "sentence": "I studied Jira while supporting 30 servers at Acme Corp.",
           "facts_used": ["Triage and close help-desk tickets from warehouse staff."]}
    problems = qs.verify_sentence(bad, corpus=corpus)
    assert any("30" in p for p in problems) and any("Acme" in p for p in problems)
    made_up_fact = {**good, "facts_used": ["Ran the help desk for the whole company."]}
    assert any("fact not in" in p for p in qs.verify_sentence(made_up_fact, corpus=corpus))
    assert qs.verify_sentence({**good, "sentence": "I studied ticket tools."}, corpus=corpus)


# ------------------------------------------------------------------ full flow (mocked model)
def _fake_model(monkeypatch, replies):
    calls = []

    def fake(model, system, user, max_tokens):
        calls.append({"system": system, "user": user})
        return replies[len(calls) - 1]

    monkeypatch.setattr(llm, "_call_claude_cli", fake)
    return calls


def analysis_with_bash() -> dict:
    res = valid_result()
    res["requirements_table"] += [row("Shell scripting with Bash", "", "no match"),
                                  row("Experience with Jira Service Management", "", "no match")]
    return res


SENTENCES = {"sentences": [
    {"skill": "Confluence", "kind": "interview",
     "sentence": "I studied Confluence, and the closest thing I have done is logging and routing tickets at "
                 "Lakeside Community College.",
     "facts_used": ["Logged and routed tickets in the campus ticketing system.",
                    "Help Desk Assistant, Lakeside Community College"]},
    {"skill": "Barcode scanners", "kind": "cover_letter",
     "sentence": "I will learn barcode scanners, building on my 3 years supporting Zebra devices at Acme.",
     "facts_used": ["Supported Zebra devices."]},
]}


def test_full_flow_saves_rechecks_and_verifies_sentences(monkeypatch):
    ws = my_workspace()
    intake.load_sample(ws)
    job = JobStore(ws.db_path).list(confirmed_only=True)[0]
    calls = _fake_model(monkeypatch, [json.dumps(analysis_with_bash()), json.dumps(proposal()),
                                      json.dumps(SENTENCES)])
    intake.run_analysis(ws, job["id"])
    qset = intake.prepare_questions(ws, job["id"])
    assert "RULES\n" in calls[1]["system"] and "WHERE OPTIONS" in calls[1]["user"]
    q = by_subject(qset["questions"])
    answers = {
        q["Bash"]["id"]: {"level": qs.LEVEL_A, "where": ["Inventory Tracker (class project)"],
                          "what": ["Wrote a short shell script"]},
        q["Confluence"]["id"]: {"level": qs.LEVEL_B},
        q["Barcode scanners"]["id"]: {"level": qs.LEVEL_C},
        # Jira skipped
    }
    done = intake.submit_answers(ws, qset["id"], answers)
    o = done["outcome"]

    assert "Shell scripting with Bash" in [c["requirement"] for c in o["changes"]["moved_to_strong"]]
    gaps = {c["requirement"]: c["rating"] for c in o["changes"]["still_gaps"]}
    assert gaps["Experience with Jira Service Management"] == "no match"   # skipped = no for this job
    assert o["skipped_skills"] == ["Jira"] and ProfileStore(ws.db_path).level_of("Jira") is None

    kept = {s["skill"]: s for s in o["sentences"]["kept"]}
    assert set(kept) == {"Confluence"} and kept["Confluence"]["kind"] == "interview"
    [dropped] = o["sentences"]["dropped"]
    assert dropped["skill"] == "Barcode scanners" and dropped["problems"]

    latest = JobStore(ws.db_path).latest_analysis(job["id"])
    assert latest["provider"] == "recheck" and latest["id"] == o["recheck_analysis_id"]

    kinds = [e["kind"] for e in AuditLog(ws.audit_path).read()]
    assert "questions_asked" in kinds and "answers_submitted" in kinds
    assert kinds.count("answer_saved") == 3 and kinds.count("sentence_check") == 2
    asked = next(e for e in AuditLog(ws.audit_path).read() if e["kind"] == "questions_asked")
    assert asked["total"] == len(qset["questions"])

    with pytest.raises(Exception, match="already saved"):
        intake.submit_answers(ws, qset["id"], answers)


def test_questions_retry_once_on_invalid_output(monkeypatch):
    ws = my_workspace()
    intake.load_sample(ws)
    job = JobStore(ws.db_path).list(confirmed_only=True)[0]
    calls = _fake_model(monkeypatch, [json.dumps(valid_result()), "not json", json.dumps(proposal())])
    intake.run_analysis(ws, job["id"])
    qset = intake.prepare_questions(ws, job["id"])
    assert len(calls) == 3 and "previous reply was not valid" in calls[2]["user"] and qset["questions"]


def test_skipped_skill_counts_as_no_only_for_that_job():
    from src.cassidy.questions import QuestionStore
    ws = my_workspace()
    s = QuestionStore(ws.db_path)
    a = s.add(1, 1, [], {})
    s.submit(a, {}, {"skipped_skills": ["Jira"]})
    assert s.skipped_for_job(1) == ["Jira"] and s.skipped_for_job(2) == []


def test_levels_cover_all_lists():
    assert set(qs.LEVEL_TO_LIST.values()) == set(LEVELS)
