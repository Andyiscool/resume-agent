from src.common.prompt_parser import parse_prompt, split_top_level
from tests.helpers import sample_prompt_text


def parsed():
    return parse_prompt(sample_prompt_text())


def test_sample_counts():
    assert parsed().counts() == {
        "hands_on": 9, "studied_only": 5, "will_learn": 2, "no_skills": 1,
        "team_notes": 2, "other_answers": 4, "not_given_yet": 2, "sections": 5,
    }
    assert parsed().warnings == []


def test_hands_on_where_and_what():
    by_skill = {h.skill: h for h in parsed().hands_on}
    py = by_skill["Python"]
    assert py.where == "Brightwater Logistics, class project"
    assert py.what == "wrote scripts that clean CSV exports; scheduled a nightly report"
    assert by_skill["Git"].where == "class project" and by_skill["Git"].what == ""


def test_two_skills_on_one_line_are_split():
    by_skill = {h.skill: h for h in parsed().hands_on}
    assert by_skill["Backups"].where == "home lab"
    assert by_skill["disk encryption"].where == "home lab"


def test_label_line_gives_skills_without_details():
    by_skill = {h.skill: h for h in parsed().hands_on}
    for skill in ("spreadsheet macros", "label printers"):
        assert by_skill[skill].where == "" and by_skill[skill].what == ""
    assert not any("details" in h.skill for h in parsed().hands_on)


def test_comma_lists_respect_parentheses():
    p = parsed()
    assert "Network packet analysis (such as Wireshark or tcpdump)" in p.studied_only
    assert p.studied_only[:3] == ["Docker", "Kubernetes", "AWS Lambda"]
    assert p.will_learn == ["Terraform", "Rust"]
    assert p.no_skills == ["Salesforce administration"]


def test_studied_only_never_in_hands_on():
    p = parsed()
    hands_on = {h.skill.lower() for h in p.hands_on}
    assert not hands_on & {s.lower() for s in p.studied_only + p.will_learn + p.no_skills}


def test_notes_answers_and_not_given():
    p = parsed()
    assert p.team_notes[0][0] == "Brightwater Logistics"
    assert ("Travel", "up to 10% is fine") in p.other_answers
    assert [item for item, _ in p.not_given_yet] == [
        "number of tickets closed per week", "size of the class project team"]
    assert not any("not given" in t.lower() for t, _ in p.other_answers)


def test_rules_and_steps_kept_as_text():
    sections = parsed().sections
    assert list(sections)[0] == "RULES"
    assert sections["RULES"].startswith("1. Use only facts")
    assert [n for n in sections if n.startswith("STEP")] == [
        "STEP 1. BREAK DOWN THE JOB POST", "STEP 2. MATCH AND FIND GAPS",
        "STEP 3. ASK EVERYTHING AT ONCE", "STEP 4. SUGGEST EDITS"]
    # list sections inside INPUTS must not leak into rule text
    assert "Docker" not in sections["RULES"]


def test_last_updated_and_bom():
    p = parse_prompt("﻿" + sample_prompt_text().replace("\n", "\r\n"))
    assert p.last_updated == "01/2026 (sample)"
    assert len(p.hands_on) == 9


def test_list_ends_at_non_bullet_line():
    p = parse_prompt("Will learn:\n- Rust\nSomething else entirely\n- not a skill\n")
    assert p.will_learn == ["Rust"]


def test_semicolon_inside_where_is_not_split():
    p = parse_prompt("Hands-on (where, and what I did):\n- Docs (Acme: wrote guides; Beta: reviewed)\n")
    assert len(p.hands_on) == 1 and p.hands_on[0].where == "Acme: wrote guides; Beta: reviewed"


def test_unknown_place_segment_stays_in_what():
    text = "Hands-on (where, and what I did):\n- Python (Acme): wrote a tool; reviewed code (with a mentor)\n"
    [h] = parse_prompt(text).hands_on
    assert h.what == "wrote a tool; reviewed code (with a mentor)"


def test_empty_input_warns():
    assert parse_prompt("").warnings


def test_duplicate_across_lists_warns():
    text = "Hands-on (where, and what I did):\n- Go (Acme)\nStudied only:\n- Go\n"
    assert any("go" in w for w in parse_prompt(text).warnings)


def test_split_top_level():
    assert split_top_level("a, b (c, d), e", ",") == ["a", "b (c, d)", "e"]


def test_persistent_inputs_become_saved_answers():
    answers = dict(parsed().other_answers)
    assert answers["Target length"] == "1 page"
    assert answers["Header location"].startswith("Riverton, OR")
    assert "Job post" not in answers                       # job-specific input, and a placeholder
