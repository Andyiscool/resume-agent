"""Parse the plain-text resume prompt file into structured lists.

Recognised list sections (a header line ending in ":" followed by "- " bullets):

    Hands-on (where, and what I did):   - Skill (where): what I did
    Studied only ...:                   - A, B, C          (comma lists)
    Will learn ...:                     - A, B
    No ...:                             - A, B             (optional)
    Notes on my past teams and workplaces ...:  - Workplace: note
    Other answers I have already given ...:     - Topic: answer

A list section ends at the next non-bullet line. Inside "Other answers", an
entry whose topic says "not given" is split on ";" into not-given-yet items.

Hands-on lines:
- ``Skill (where): what`` -> one entry. "where" may contain commas, colons
  and semicolons inside the parentheses.
- ``Skill`` alone -> entry with no where/what.
- ``A (where); B (where)`` -> two entries, but only when each later segment
  looks like ``Name (place...)`` and its places are already used elsewhere
  in the list. Otherwise the segment stays part of the "what" text.
- ``Label: A, B`` (no parentheses before the colon) -> skills A and B with
  where/what not given yet.

Under ``INPUTS``, only "Target (resume) length:" and "Header location:" are
kept, as other answers; the job-specific inputs (post, links, resume) are not.

Text blocks under an all-caps ``RULES`` heading, every ``STEP n`` heading and
``OUTPUT`` are kept verbatim so the agents can follow them in later stages.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

LIST_HEADERS: list[tuple[str, re.Pattern]] = [
    ("hands_on", re.compile(r"^hands-on\s*\(", re.I)),
    ("studied_only", re.compile(r"^studied only\b", re.I)),
    ("will_learn", re.compile(r"^will learn\b", re.I)),
    ("no_skills", re.compile(r"^no\s*(\(|:)", re.I)),
    ("team_notes", re.compile(r"^notes on my past teams", re.I)),
    ("other_answers", re.compile(r"^other answers i have already given", re.I)),
]
TEXT_BLOCK = re.compile(r"^(RULES|OUTPUT|STEP\s+\d+\b.*)$")
OTHER_BLOCK = re.compile(r"^INPUTS$")
LAST_UPDATED = re.compile(r"last updated\s*:\s*(.+)$", re.I)
# INPUTS lines that are not job-specific: kept as saved answers (the job post, links and resume are per job).
PERSISTENT_INPUT = re.compile(r"^(target (?:resume )?length|header location)\s*:\s*(.+)$", re.I)
BULLET = re.compile(r"^[-*•]\s+")
NEW_SKILL_SEGMENT = re.compile(r"^[^():;]+\([^()]+\)\s*(:.*)?$")
MAX_SKILL_NAME_WORDS = 6


@dataclass
class HandsOn:
    skill: str
    where: str = ""
    what: str = ""


@dataclass
class ParsedPrompt:
    hands_on: list[HandsOn] = field(default_factory=list)
    studied_only: list[str] = field(default_factory=list)
    will_learn: list[str] = field(default_factory=list)
    no_skills: list[str] = field(default_factory=list)
    team_notes: list[tuple[str, str]] = field(default_factory=list)
    other_answers: list[tuple[str, str]] = field(default_factory=list)
    not_given_yet: list[tuple[str, str]] = field(default_factory=list)  # (item, context)
    sections: dict[str, str] = field(default_factory=dict)
    last_updated: str | None = None
    warnings: list[str] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        return {
            "hands_on": len(self.hands_on),
            "studied_only": len(self.studied_only),
            "will_learn": len(self.will_learn),
            "no_skills": len(self.no_skills),
            "team_notes": len(self.team_notes),
            "other_answers": len(self.other_answers),
            "not_given_yet": len(self.not_given_yet),
            "sections": len(self.sections),
        }


# ---------------------------------------------------------------- helpers

def split_top_level(text: str, sep: str) -> list[str]:
    """Split on ``sep`` only outside (), [] and {}; strip and drop empties."""
    parts, depth, buf = [], 0, []
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        if ch == sep and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


def _top_level_index(text: str, ch: str) -> int:
    depth = 0
    for i, c in enumerate(text):
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth = max(0, depth - 1)
        elif c == ch and depth == 0:
            return i
    return -1


def _matching_paren(text: str, open_idx: int) -> int:
    depth = 0
    for i in range(open_idx, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _split_key_value(text: str) -> tuple[str, str]:
    idx = _top_level_index(text, ":")
    if idx == -1:
        return "", text.strip()
    return text[:idx].strip(), text[idx + 1 :].strip()


def _clean_item(item: str) -> str:
    return item.strip().rstrip(".").strip()


def _places(where: str) -> list[str]:
    """'Acme: did x; Beta: did y' -> ['acme', 'beta']."""
    out = []
    for chunk in re.split(r"[;,]", where):
        name = chunk.split(":", 1)[0].strip().lower()
        if name:
            out.append(name)
    return out


# ---------------------------------------------------------------- hands-on

def _parse_skill_segment(seg: str) -> HandsOn | None:
    """Parse 'Skill (where): what'. Returns None for the 'Label: a, b' form."""
    seg = seg.strip()
    paren = seg.find("(")
    colon = _top_level_index(seg, ":")
    if paren == -1 or (colon != -1 and colon < paren):
        if colon != -1:
            return None
        return HandsOn(skill=_clean_item(seg))
    close = _matching_paren(seg, paren)
    if close == -1:
        return HandsOn(skill=_clean_item(seg))
    skill = seg[:paren].strip()
    where = seg[paren + 1 : close].strip()
    rest = seg[close + 1 :].strip()
    what = rest[1:].strip() if rest.startswith(":") else rest
    return HandsOn(skill=skill, where=where, what=what)


def _parse_hands_on_lines(lines: list[str]) -> list[HandsOn]:
    # Pass 1: the first segment of every line gives the known places.
    split_lines = [split_top_level(line, ";") for line in lines]
    known: set[str] = set()
    for segs in split_lines:
        first = _parse_skill_segment(segs[0]) if segs else None
        if first and first.where:
            known.update(_places(first.where))

    entries: list[HandsOn] = []
    for line, segs in zip(lines, split_lines):
        if not segs:
            continue
        first = _parse_skill_segment(segs[0])
        if first is None:
            # 'Label: a, b' -> skills whose where/what are not given yet.
            _, items = _split_key_value(line)
            entries.extend(HandsOn(skill=_clean_item(i)) for i in split_top_level(items, ",") if _clean_item(i))
            continue
        line_entries = [first]
        for seg in segs[1:]:
            cand = _parse_skill_segment(seg) if NEW_SKILL_SEGMENT.match(seg) else None
            if (
                cand is not None
                and cand.where
                and len(cand.skill.split()) <= MAX_SKILL_NAME_WORDS
                and all(p in known for p in _places(cand.where))
            ):
                line_entries.append(cand)
            else:
                last = line_entries[-1]
                last.what = f"{last.what}; {seg}" if last.what else seg
        entries.extend(line_entries)
    return entries


# ---------------------------------------------------------------- main

def parse_prompt(text: str) -> ParsedPrompt:
    result = ParsedPrompt()
    text = text.replace("﻿", "").replace("\r\n", "\n").replace("\r", "\n")

    current_list: str | None = None
    text_block: str | None = None  # name of the RULES/STEP/OUTPUT block being collected
    block_lines: dict[str, list[str]] = {}
    hands_on_lines: list[str] = []
    in_inputs = False
    inputs: list[tuple[str, str]] = []

    for raw in text.split("\n"):
        line = raw.rstrip()
        s = line.strip()

        if TEXT_BLOCK.match(s):
            current_list = None
            in_inputs = False
            text_block = s
            block_lines[s] = []
            continue
        if OTHER_BLOCK.match(s):
            current_list = None
            text_block = None
            in_inputs = True
            continue
        if text_block is not None:
            block_lines[text_block].append(line)
            continue
        if not s:
            continue

        header = next((key for key, rx in LIST_HEADERS if rx.match(s)), None)
        if header and not BULLET.match(s):
            current_list = header
            # Allow 'Will learn: A, B' on the header line itself.
            if not s.endswith(":"):
                tail = _split_key_value(s)[1]
                if tail:
                    _add_item(result, header, tail, hands_on_lines)
            continue

        if BULLET.match(s):
            if current_list:
                _add_item(result, current_list, BULLET.sub("", s, count=1).strip(), hands_on_lines)
            continue

        # Any other line ends the current list.
        current_list = None
        m = LAST_UPDATED.search(s)
        if m:
            result.last_updated = m.group(1).strip()
        m = PERSISTENT_INPUT.match(s) if in_inputs else None
        if m and not re.fullmatch(r"\[.*\]", m.group(2).strip()):   # "[URL]" is an unfilled placeholder
            inputs.append((m.group(1).strip(), m.group(2).strip()))

    # Target length and header location from INPUTS become saved answers, unless already answered.
    known = {t.lower() for t, _ in result.other_answers}
    result.other_answers += [(t, a) for t, a in inputs if t.lower() not in known]
    result.hands_on = _parse_hands_on_lines(hands_on_lines)
    result.sections = {name: "\n".join(body).strip("\n") for name, body in block_lines.items()}
    _check(result)
    return result


def _add_item(result: ParsedPrompt, key: str, text: str, hands_on_lines: list[str]) -> None:
    if key == "hands_on":
        hands_on_lines.append(text)
    elif key in ("studied_only", "will_learn", "no_skills"):
        target = getattr(result, key)
        target.extend(c for c in (_clean_item(i) for i in split_top_level(text, ",")) if c)
    elif key == "team_notes":
        result.team_notes.append(_split_key_value(text))
    elif key == "other_answers":
        topic, answer = _split_key_value(text)
        if "not given" in topic.lower():
            for item in split_top_level(answer, ";"):
                result.not_given_yet.append((_clean_item(item), topic))
        else:
            result.other_answers.append((topic, answer))


def _check(result: ParsedPrompt) -> None:
    if not (result.hands_on or result.studied_only or result.will_learn):
        result.warnings.append(
            "No hands-on, studied-only or will-learn entries were found. Check the section headers."
        )
    lists = {
        "hands-on": {h.skill.lower() for h in result.hands_on},
        "studied only": {s.lower() for s in result.studied_only},
        "will learn": {s.lower() for s in result.will_learn},
        "no": {s.lower() for s in result.no_skills},
    }
    names = list(lists)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            for skill in sorted(lists[a] & lists[b]):
                result.warnings.append(f"'{skill}' appears in both {a} and {b}.")
