"""Write the profile store back out in the prompt-file text format.

The output is meant to be re-imported: ``parse_prompt(export_prompt(store))``
loaded into an empty store gives the same lists, answers, rules and steps.
List sections come first and the RULES / STEP / OUTPUT blocks last, because
a text block runs until the next block heading.
"""
from __future__ import annotations

from datetime import datetime

from src.common.profile import ProfileStore


def _hands_on_line(h: dict) -> str:
    skill, where, what = h["skill"], h["where_used"].strip(), h["what_did"].strip()
    if where and what:
        return f"- {skill} ({where}): {what}"
    if where:
        return f"- {skill} ({where})"
    if what:
        return f"- {skill} (): {what}"
    # No details: the "Label: a, b" form keeps where/what empty on re-import.
    return f"- Skills list only: {skill}"


def _pair_line(key: str, value: str) -> str:
    return f"- {key}: {value}" if key else f"- {value}"


def export_prompt(store: ProfileStore) -> str:
    out: list[str] = [
        f"Resume prompt exported by resume-agent on {datetime.now():%Y-%m-%d %H:%M}.",
        "",
        "Notes on my past teams and workplaces:",
        *(_pair_line(n["workplace"], n["note"]) for n in store.team_notes()),
        "",
        "Hands-on (where, and what I did):",
        *(_hands_on_line(h) for h in store.hands_on()),
        "",
        "Studied only (not hands-on):",
        *(f"- {s}" for s in store.studied_only()),
        "",
        "Will learn:",
        *(f"- {s}" for s in store.will_learn()),
        "",
        "No (skip these):",
        *(f"- {s}" for s in store.no_skills()),
        "",
        "Other answers I have already given:",
        *(_pair_line(a["topic"], a["answer"]) for a in store.other_answers()),
    ]
    # Not-given-yet items, grouped by their context line in their stored order.
    groups: list[tuple[str, list[str]]] = []
    for n in store.not_given_yet():
        ctx = n["context"] or "Not given yet"
        if groups and groups[-1][0] == ctx:
            groups[-1][1].append(n["item"])
        else:
            groups.append((ctx, [n["item"]]))
    out += [f"- {ctx}: {'; '.join(items)}" for ctx, items in groups]

    meta = store.meta()
    if "template_last_updated" in meta:
        out += ["", f"Last updated: {meta['template_last_updated']}"]
    for name, body in store.sections().items():
        out += ["", name, body]
    return "\n".join(out).rstrip() + "\n"
