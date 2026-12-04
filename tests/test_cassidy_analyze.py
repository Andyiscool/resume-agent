import copy
import json

import pytest

from src.cassidy import analyze as az
from src.common import intake, llm
from src.common.audit import AuditLog
from src.common.jobs import JobStore
from src.common.paths import my_workspace
from src.common.profile import ProfileStore
from src.common.prompt_parser import parse_prompt
from tests.helpers import sample_job_text, sample_prompt_text, sample_resume_text

PY_LINE = "Write Python scripts that clean CSV exports from the shipment system."
SQL_LINE = "Write SQL queries that join shipment tables for weekly reports."
TICKET_LINE = "Triage and close help-desk tickets from warehouse staff."


def row(requirement, quote="", rating="strong", skills=(), years_asked=None, years_shown=None):
    return {"requirement": requirement, "skills": list(skills), "resume_quote": quote, "rating": rating,
            "years_asked": years_asked, "years_shown": years_shown}


def valid_result() -> dict:
    return {
        "stated_requirements": {
            "top": ["3+ years in IT support or operations", "Hands-on Python scripting", "Working knowledge of SQL",
                    "Ticketing system experience", "Linux administration", "Docker containers"],
            "remaining": "Clear written communication with non-technical staff.",
        },
        "bonus_items": ["Terraform or another infrastructure-as-code tool", "Barcode scanners or label printers"],
        "hidden_requirements": [
            {"requirement": "Comfort with after-hours work",
             "implied_by": "Take a turn in the on-call rotation, about one week in six."},
            {"requirement": "Made-up inference", "implied_by": "This line is not in the post."},
        ],
        "day_to_day": ["Answer depot tickets", "Write Python automation", "Pull SQL reports", "Look after Linux servers"],
        "team": {
            "reports_to": {"value": "IT Operations Manager", "source": "job post"},
            "works_with": {"value": "Depot managers and the finance team", "source": "job post"},
            "size": {"value": "five-person IT operations team", "source": "job post"},
            "tools": {"value": "Kubernetes", "source": "website"},
        },
        "culture": [
            {"point": "Writes things down", "source": "job post",
             "evidence": "We write things down: every fix gets a ticket note so the next person can follow it."},
            {"point": "Loves ping-pong", "source": "website", "evidence": "We have a ping-pong table."},
        ],
        "requirements_table": [
            row("3+ years of experience in IT support or IT operations", TICKET_LINE, "strong",
                years_asked=3, years_shown=2),
            row("Hands-on Python scripting", PY_LINE, "strong", ["Python"]),
            row("Working knowledge of SQL", "- " + SQL_LINE, "strong", ["SQL queries"]),
            row("Experience leading a service desk team", "Managed a 40-person service desk.", "strong"),
            row("Experience with a ticketing system", "Ran the ticketing system for 500 users.", "strong"),
            row("Experience building and running Docker containers", PY_LINE, "strong", ["Docker"]),
            row("Terraform or another infrastructure-as-code tool", "", "partial", []),
            row("Linux administration: users, permissions, file shares", "", "no match", ["Linux"]),
            row("Clear written communication with non-technical staff", "", "no match"),
        ],
        "top_overlaps": ["Python scripting", "SQL reporting", "Help-desk tickets"],
        "gaps": [
            {"requirement": "Experience building and running Docker containers",
             "closest_experience": "Studied Docker", "how_it_transfers": "Knows the concepts"},
        ],
    }


@pytest.fixture
def store(tmp_path):
    s = ProfileStore(tmp_path / "p.db")
    text = sample_prompt_text()
    s.replace_import(parse_prompt(text), "sample_prompt.txt", text)
    return s


def checked(store, result=None, website_text=""):
    return az.apply_checks(result or valid_result(), resume_text=sample_resume_text(), job_text=sample_job_text(),
                           website_text=website_text, store=store)


def rows_by_req(out):
    return {r["requirement"]: r for r in out["requirements_table"]}


# ------------------------------------------------------------------ quote verification
def test_quote_in_text_is_verbatim_with_whitespace_tolerance():
    resume = sample_resume_text()
    assert az.quote_in_text(PY_LINE, resume)
    assert az.quote_in_text("- " + PY_LINE, resume)                   # leading bullet ignored
    assert az.quote_in_text("Write Python scripts that clean\n CSV exports", resume)
    assert not az.quote_in_text("Wrote Python scripts that clean CSV exports", resume)  # changed tense
    assert not az.quote_in_text("Managed a 40-person service desk.", resume)
    assert not az.quote_in_text("", resume)


def test_unverified_quotes_are_dropped(store):
    out, rep = checked(store)
    r = rows_by_req(out)
    fake = r["Experience leading a service desk team"]
    assert fake["resume_quote"] == "" and fake["support_source"] == "unverified"
    assert "not in your resume" in fake["note"]
    assert fake["rating"] == "no match"   # its only support was the made-up quote
    # A made-up quote on a hands-on skill is still dropped; the saved answer supports it instead.
    ticket = r["Experience with a ticketing system"]
    assert ticket["resume_quote"] == "" and ticket["support_source"] == "from saved answers"
    assert rep.quotes_unverified == ["Managed a 40-person service desk.", "Ran the ticketing system for 500 users."]
    assert r["Working knowledge of SQL"]["resume_quote"] == SQL_LINE  # bullet stripped, still verified
    assert r["Hands-on Python scripting"]["support_source"] == "resume"
    for rr in out["requirements_table"]:
        if rr["resume_quote"]:
            assert az.quote_in_text(rr["resume_quote"], sample_resume_text())


# ------------------------------------------------------------------ profile lists
def test_studied_only_skill_is_never_a_match(store):
    out, rep = checked(store)
    docker = rows_by_req(out)["Experience building and running Docker containers"]
    assert docker["rating"] == "studied only" and docker["blocked_skills"] == ["Docker"]
    assert {"requirement": docker["requirement"], "skills": ["Docker"], "from": "strong",
            "to": "studied only"} in rep.blocked_ratings
    assert all(r["rating"] not in ("strong", "partial") for r in out["requirements_table"]
               if r.get("blocked_skills"))


def test_studied_only_detected_from_text_alias_even_if_model_omits_skill(store):
    res = valid_result()
    res["requirements_table"] = [row("Packet captures with Wireshark", PY_LINE, "strong")]
    out, _ = checked(store, res)
    assert out["requirements_table"][0]["rating"] == "studied only"


def test_will_learn_and_no_lists(store):
    res = valid_result()
    res["requirements_table"].append(row("Salesforce administration", PY_LINE, "partial"))
    out, _ = checked(store, res)
    r = rows_by_req(out)
    assert r["Terraform or another infrastructure-as-code tool"]["rating"] == "will learn"
    assert r["Salesforce administration"]["rating"] == "no match"


def test_hands_on_skill_counts_from_saved_answers(store):
    out, rep = checked(store)
    linux = rows_by_req(out)["Linux administration: users, permissions, file shares"]
    assert linux["support_source"] == "from saved answers"
    assert linux["saved_answer"].startswith("Linux (home lab)")
    assert linux["rating"] == "partial"
    assert {"requirement": linux["requirement"], "skill": "Linux"} in rep.saved_answer_support


def test_years_gap_is_stated_plainly(store):
    out, rep = checked(store)
    years = rows_by_req(out)["3+ years of experience in IT support or IT operations"]
    assert "The post asks for 3+ years; your resume shows about 2." in years["note"]
    assert years["rating"] == "partial"
    assert rep.years_flags


def test_every_non_strong_row_has_a_gap(store):
    out, rep = checked(store)
    gap_reqs = {g["requirement"] for g in out["gaps"]}
    for r in out["requirements_table"]:
        assert (r["requirement"] in gap_reqs) == (r["rating"] != "strong")
    assert "Clear written communication with non-technical staff" in rep.gaps_added


def test_evidence_and_website_facts(store):
    out, rep = checked(store)
    hidden = {h["requirement"]: h for h in out["hidden_requirements"]}
    assert all(h["inference"] for h in hidden.values())
    assert hidden["Comfort with after-hours work"]["line_found"]
    assert not hidden["Made-up inference"]["line_found"]
    # No website text was fetched, so "website" facts are dropped.
    assert [c["point"] for c in out["culture"]] == ["Writes things down"]
    assert out["team"]["tools"] == {"value": "not stated", "source": "not stated"}
    assert len(rep.dropped_website_facts) == 2

    out2, _ = checked(store, website_text="We have a ping-pong table. Our tools include Kubernetes.")
    assert [c["source"] for c in out2["culture"]] == ["job post", "website"]
    assert out2["team"]["tools"]["source"] == "website"


# ------------------------------------------------------------------ schema + retry
def test_schema_accepts_valid_and_rejects_invalid():
    assert az.validate(valid_result()) == []
    bad = valid_result()
    bad["requirements_table"][0]["rating"] = "excellent"
    del bad["gaps"]
    errors = az.validate(bad)
    assert any("gaps" in e for e in errors) and any("excellent" in e for e in errors)


def test_extract_json_handles_fences_and_prose():
    obj = valid_result()
    assert az.extract_json("Here you go:\n```json\n" + json.dumps(obj) + "\n```") == obj
    assert az.parse_reply("no json here")[0] is None


def _setup_job(ws):
    intake.load_sample(ws)  # sample prompt, resume and confirmed sample job
    return JobStore(ws.db_path).list(confirmed_only=True)[0]


def _fake_model(monkeypatch, replies):
    calls = []

    def fake(model, system, user, max_tokens):
        calls.append({"system": system, "user": user})
        return replies[len(calls) - 1]

    monkeypatch.setattr(llm, "_call_claude_cli", fake)
    return calls


def test_retry_once_on_invalid_output_then_succeed(monkeypatch):
    ws = my_workspace()
    job = _setup_job(ws)
    calls = _fake_model(monkeypatch, ["Sorry, here is a summary instead.", json.dumps(valid_result())])
    analysis = intake.run_analysis(ws, job["id"])

    assert len(calls) == 2
    assert "previous reply was not valid" in calls[1]["user"]
    # Cassidy's system instructions are the stored RULES text.
    rules = ProfileStore(ws.db_path).sections()["RULES"]
    assert calls[0]["system"].startswith("RULES\n" + rules)
    assert sample_job_text().splitlines()[0] in calls[0]["user"] and PY_LINE in calls[0]["user"]
    assert analysis["provider"] == "claude-cli"
    assert rows_by_req(analysis["result"])["Experience building and running Docker containers"]["rating"] \
        == "studied only"

    entries = AuditLog(ws.audit_path).read()
    model_calls = [e for e in entries if e["kind"] == "agent_call" and e["agent"] == "cassidy"]
    assert len(model_calls) == 2 and all(e["ok"] for e in model_calls)
    checks = [e for e in entries if e["kind"] == "analysis_check"]
    assert [(c["check"], c["ok"]) for c in checks] == [("schema", False), ("schema", True), ("deterministic", True)]
    assert checks[-1]["quotes_unverified"] == ["Managed a 40-person service desk.",
                                               "Ran the ticketing system for 500 users."]
    assert entries[-1]["kind"] == "analysis_saved"


def test_two_invalid_replies_raise_and_save_nothing(monkeypatch):
    ws = my_workspace()
    job = _setup_job(ws)
    bad = copy.deepcopy(valid_result())
    bad["requirements_table"] = []
    calls = _fake_model(monkeypatch, ["not json", json.dumps(bad)])
    with pytest.raises(az.AnalysisError, match="after one retry") as err:
        intake.run_analysis(ws, job["id"])
    assert len(calls) == 2 and err.value.raw == json.dumps(bad)
    assert JobStore(ws.db_path).latest_analysis(job["id"]) is None


def test_analysis_needs_confirmed_job_and_rules(monkeypatch):
    ws = my_workspace()
    _fake_model(monkeypatch, [])
    read = intake.read_job(ws, pasted=sample_job_text())
    with pytest.raises(az.AnalysisError, match="Confirm"):
        intake.run_analysis(ws, read.job["id"])
    last = AuditLog(ws.audit_path).read()[-1]
    assert last["kind"] == "analysis_error" and "Confirm" in last["error"]
    with pytest.raises(az.AnalysisError, match="RULES"):
        az.analyze({"text": "x"}, "resume", ProfileStore(ws.db_path), audit=AuditLog(ws.audit_path))


def test_rerun_keeps_history_and_returns_latest(monkeypatch):
    ws = my_workspace()
    job = _setup_job(ws)
    second = valid_result()
    second["top_overlaps"] = ["Only one"]
    _fake_model(monkeypatch, [json.dumps(valid_result()), json.dumps(second)])
    first = intake.run_analysis(ws, job["id"])
    latest = intake.run_analysis(ws, job["id"])
    assert latest["id"] > first["id"] and latest["result"]["top_overlaps"] == ["Only one"]


def test_saved_other_answer_supports_and_unsupported_match_is_downgraded(store):
    res = valid_result()
    res["requirements_table"] = [
        row("A valid driver's license for occasional depot visits", "", "strong"),
        row("Experience running a data center", "", "strong"),
    ]
    out, rep = checked(store, res)
    r = rows_by_req(out)
    lic = r["A valid driver's license for occasional depot visits"]
    assert lic["support_source"] == "from saved answers" and lic["saved_answer"] == "Driver's license: yes"
    dc = r["Experience running a data center"]
    assert dc["rating"] == "no match" and "no resume line or saved answer" in dc["note"]
    assert rep.unsupported_matches == [{"requirement": dc["requirement"], "from": "strong"}]


def test_answer_applies_to_its_requirement_despite_wording(store):
    store.set_skill("Laptop repair", "hands_on", ["Help Desk Assistant, Lakeside Community College (invented)"],
                    ["Replaced a laptop drive"])
    store.set_skill("Badge printers", "studied_only")
    res = valid_result()
    res["requirements_table"] = [row("Fixing laptops and scanners for depot staff", "", "no match"),
                                 row("Printing staff badges", "", "partial")]
    out, _ = az.apply_checks(res, resume_text=sample_resume_text(), job_text=sample_job_text(), website_text="",
                             store=store, strong_skills={"Laptop repair"},
                             requirement_skills={"Fixing laptops and scanners for depot staff.": "Laptop repair",
                                                 "printing staff badges": "Badge printers"})
    r = rows_by_req(out)
    assert r["Fixing laptops and scanners for depot staff"]["rating"] == "strong"
    assert r["Printing staff badges"]["rating"] == "studied only"
    assert az.same_requirement("Clear written communication.", "clear written communication")
    assert not az.same_requirement("Linux administration", "Docker containers")


def test_skipped_skill_blocks_only_unsupported_rows(store):
    res = valid_result()
    res["requirements_table"] = [row("Experience with Jira", "", "partial"),
                                 row("Barcode scanners or label printers", "", "partial")]
    out, rep = az.apply_checks(res, resume_text=sample_resume_text(), job_text=sample_job_text(), website_text="",
                               store=store, job_no=["Jira", "Barcode scanners"])
    r = rows_by_req(out)
    assert r["Experience with Jira"]["rating"] == "no match"
    assert "skipped on the form" in r["Experience with Jira"]["note"]
    # label printers is hands-on in the sample profile, so the row keeps its support.
    assert r["Barcode scanners or label printers"]["rating"] == "partial"
    assert store.no_skills() == ["Salesforce administration"]      # nothing was saved as No
