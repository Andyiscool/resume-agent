from src.common import intake
from src.common.audit import AuditLog
from src.common.paths import my_workspace, sample_workspace
from src.common.profile import ProfileStore
from src.common.prompt_parser import parse_prompt
from tests.helpers import sample_prompt_text


def test_import_fills_every_table(tmp_path):
    store = ProfileStore(tmp_path / "p.db")
    assert store.is_empty()
    text = sample_prompt_text()
    store.replace_import(parse_prompt(text), "sample_prompt.txt", text)
    assert store.counts() == {
        "hands_on": 9, "studied_only": 5, "will_learn": 2, "no_skills": 1,
        "team_notes": 2, "other_answers": 2, "not_given_yet": 2, "prompt_sections": 5,
    }
    assert store.hands_on()[0] == {"skill": "Python", "where_used": "Brightwater Logistics, class project",
                                   "what_did": "wrote scripts that clean CSV exports; scheduled a nightly report"}
    assert store.meta()["template_last_updated"] == "01/2026 (sample)"
    assert store.last_import()["counts"]["hands_on"] == 9


def test_reimport_replaces_previous(tmp_path):
    store = ProfileStore(tmp_path / "p.db")
    text = sample_prompt_text()
    store.replace_import(parse_prompt(text), "first.txt", text)
    smaller = "Hands-on (where, and what I did):\n- Rust (Acme)\nWill learn:\n- Zig\n"
    store.replace_import(parse_prompt(smaller), "second.txt", smaller)
    assert [h["skill"] for h in store.hands_on()] == ["Rust"]
    assert store.will_learn() == ["Zig"]
    assert store.studied_only() == [] and store.sections() == {} and store.meta() == {}
    assert store.last_import()["source_name"] == "second.txt"


def test_never_on_resume_lists(tmp_path):
    store = ProfileStore(tmp_path / "p.db")
    text = sample_prompt_text()
    store.replace_import(parse_prompt(text), "s.txt", text)
    blocked = store.never_on_resume()
    assert {"docker", "terraform", "salesforce administration"} <= blocked
    assert "python" not in blocked


def test_intake_import_prompt_saves_copy_and_audits():
    ws = my_workspace()
    intake.import_prompt(ws, "sample_prompt.txt", sample_prompt_text())
    assert len(list(ws.prompts_dir.iterdir())) == 1
    [entry] = AuditLog(ws.audit_path).read()
    assert entry["kind"] == "import_prompt" and entry["counts"]["hands_on"] == 9


def test_sample_loads_into_separate_workspace():
    intake.load_sample(sample_workspace())
    intake.load_sample(sample_workspace())  # second load must not duplicate the resume
    assert ProfileStore(my_workspace().db_path).is_empty()
    from src.common.resumes import ResumeStore
    ws = sample_workspace()
    store = ResumeStore(ws.db_path, ws.resumes_dir)
    assert len(store.list()) == 1 and store.active()["original_name"] == "sample_resume.txt"
