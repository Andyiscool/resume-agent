"""SQLite profile store: what the user has confirmed about their skills.

Tables
- hands_on        skill, where_used, what_did
- studied_only    skill   (never written into a resume)
- will_learn      skill   (never written into a resume)
- no_skills       skill   (never written into a resume)
- team_notes      workplace, note
- other_answers   topic, answer
- not_given_yet   item, context
- prompt_sections name, body   (RULES / STEP n / OUTPUT text from the prompt file)
- prompt_meta     key, value
- prompt_imports  history of imports (source name, time, hash, counts)

Importing a prompt file replaces every table above except prompt_imports.
Answers from Cassidy's "Check with me" form are written with
:meth:`ProfileStore.set_skill`, :meth:`ProfileStore.set_other_answer` and
:meth:`ProfileStore.add_not_given`; a skill is only ever in one list.

A hands-on entry with no "where" or no "what" is "skills list only": it may
appear in a skills list but not in a bullet.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from src.common.prompt_parser import ParsedPrompt

SKILL_LISTS = ("studied_only", "will_learn", "no_skills")
LEVELS = ("hands_on", *SKILL_LISTS)
SKILLS_LIST_ONLY = "skills list only"


def _skill_key(name: str) -> str:
    base = re.sub(r"\s*\([^)]*\)", "", name)
    return re.sub(r"\s+", " ", base).strip().lower()


def same_skill(a: str, b: str) -> bool:
    """Case-insensitive match, also ignoring a parenthetical note: 'Git (basic)' == 'git'."""
    return a.strip().lower() == b.strip().lower() or (bool(_skill_key(a)) and _skill_key(a) == _skill_key(b))


def clean_skill_name(name: str) -> str:
    """Skill names are stored so they survive the prompt-file round trip (no commas, semicolons or colons)."""
    return re.sub(r"\s+", " ", re.sub(r"[,;:]", " ", name)).strip()


def _merge(existing: str, new_parts: list[str], sep: str) -> str:
    """Append each new part unless the existing text already contains it."""
    out = existing.strip()
    for n in new_parts:
        n = n.strip()
        if n and n.lower() not in out.lower():
            out = f"{out}{sep}{n}" if out else n
    return out

SCHEMA = """
CREATE TABLE IF NOT EXISTS prompt_imports (
    id INTEGER PRIMARY KEY,
    source_name TEXT NOT NULL,
    imported_at TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    counts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hands_on (
    id INTEGER PRIMARY KEY, skill TEXT NOT NULL, where_used TEXT NOT NULL DEFAULT '',
    what_did TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS studied_only (id INTEGER PRIMARY KEY, skill TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS will_learn (id INTEGER PRIMARY KEY, skill TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS no_skills (id INTEGER PRIMARY KEY, skill TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS team_notes (
    id INTEGER PRIMARY KEY, workplace TEXT NOT NULL, note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS other_answers (
    id INTEGER PRIMARY KEY, topic TEXT NOT NULL, answer TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS not_given_yet (
    id INTEGER PRIMARY KEY, item TEXT NOT NULL, context TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS prompt_sections (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS prompt_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

_REPLACED_TABLES = (
    "hands_on", "studied_only", "will_learn", "no_skills", "team_notes",
    "other_answers", "not_given_yet", "prompt_sections", "prompt_meta",
)


def connect(db_path: Path | str) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


class ProfileStore:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        with connect(self.db_path) as conn:
            conn.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        return connect(self.db_path)

    # ------------------------------------------------------------ writes
    def replace_import(self, parsed: ParsedPrompt, source_name: str, raw_text: str) -> int:
        """Replace the stored profile with ``parsed``. Returns the import id."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        sha = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
        conn = self._conn()
        try:
            with conn:  # one transaction: all or nothing
                for table in _REPLACED_TABLES:
                    conn.execute(f"DELETE FROM {table}")
                conn.executemany(
                    "INSERT INTO hands_on (skill, where_used, what_did) VALUES (?, ?, ?)",
                    [(h.skill, h.where, h.what) for h in parsed.hands_on],
                )
                for table in SKILL_LISTS:
                    conn.executemany(
                        f"INSERT INTO {table} (skill) VALUES (?)",
                        [(s,) for s in getattr(parsed, table)],
                    )
                conn.executemany("INSERT INTO team_notes (workplace, note) VALUES (?, ?)", parsed.team_notes)
                conn.executemany("INSERT INTO other_answers (topic, answer) VALUES (?, ?)", parsed.other_answers)
                conn.executemany("INSERT INTO not_given_yet (item, context) VALUES (?, ?)", parsed.not_given_yet)
                conn.executemany(
                    "INSERT INTO prompt_sections (name, body) VALUES (?, ?)", list(parsed.sections.items())
                )
                if parsed.last_updated:
                    conn.execute(
                        "INSERT INTO prompt_meta (key, value) VALUES ('template_last_updated', ?)",
                        (parsed.last_updated,),
                    )
                cur = conn.execute(
                    "INSERT INTO prompt_imports (source_name, imported_at, sha256, counts) VALUES (?, ?, ?, ?)",
                    (source_name, now, sha, json.dumps(parsed.counts())),
                )
                return int(cur.lastrowid)
        finally:
            conn.close()

    # ------------------------------------------------------------ reads
    def _rows(self, sql: str) -> list[sqlite3.Row]:
        conn = self._conn()
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    def hands_on(self) -> list[dict]:
        return [dict(r) for r in self._rows("SELECT skill, where_used, what_did FROM hands_on ORDER BY id")]

    @staticmethod
    def is_skills_list_only(entry: dict) -> bool:
        return not entry["where_used"].strip() or not entry["what_did"].strip()

    def find_skill(self, skill: str) -> list[tuple[str, int, str]]:
        """Every (table, row id, stored name) whose skill is the same as ``skill``."""
        hits = []
        for table in LEVELS:
            for r in self._rows(f"SELECT id, skill FROM {table} ORDER BY id"):
                if same_skill(r["skill"], skill):
                    hits.append((table, r["id"], r["skill"]))
        return hits

    def level_of(self, skill: str) -> str | None:
        hits = self.find_skill(skill)
        return hits[0][0] if hits else None

    # ------------------------------------------------------------ answer writes
    def set_skill(self, skill: str, level: str, where: list[str] = (), what: list[str] = ()) -> dict:
        """Record one answer. The skill ends up in exactly one list.

        - Hands-on: an existing hands-on entry is extended with new places and
          activities; otherwise a new entry is added. Blank where/what means
          "skills list only".
        - Studied only / will learn / no: added to that list.
        Any copy of the skill in another list is removed (upgrade or correction).
        Returns {"skill", "level", "action", "removed_from"}.
        """
        if level not in LEVELS:
            raise ValueError(level)
        skill = clean_skill_name(skill)
        where = [re.sub(r"[;]", ",", w).strip() for w in where if w.strip()]
        what = [re.sub(r"[;()]", " ", w).strip() for w in what if w.strip()]
        what = [re.sub(r"\s+", " ", w) for w in what]
        hits = self.find_skill(skill)
        conn = self._conn()
        try:
            with conn:
                keep = next(((t, i, n) for t, i, n in hits if t == level), None)
                removed = sorted({t for t, i, n in hits if (t, i, n) != keep})
                for t, i, _ in hits:
                    if (t, i, _) != keep:
                        conn.execute(f"DELETE FROM {t} WHERE id = ?", (i,))
                if level == "hands_on":
                    if keep:
                        row = conn.execute("SELECT where_used, what_did FROM hands_on WHERE id = ?",
                                           (keep[1],)).fetchone()
                        new_where = _merge(row["where_used"], where, ", ")
                        new_what = _merge(row["what_did"], what, "; ")
                        changed = (new_where, new_what) != (row["where_used"], row["what_did"])
                        conn.execute("UPDATE hands_on SET where_used = ?, what_did = ? WHERE id = ?",
                                     (new_where, new_what, keep[1]))
                        action = "extended" if changed else "unchanged"
                    else:
                        conn.execute("INSERT INTO hands_on (skill, where_used, what_did) VALUES (?, ?, ?)",
                                     (skill, ", ".join(where), "; ".join(what)))
                        action = "moved" if removed else "added"
                else:
                    if keep:
                        action = "unchanged"
                    else:
                        conn.execute(f"INSERT INTO {level} (skill) VALUES (?)", (skill,))
                        action = "moved" if removed else "added"
        finally:
            conn.close()
        return {"skill": keep[2] if keep else skill, "level": level, "action": action, "removed_from": removed}

    def set_other_answer(self, topic: str, answer: str) -> str:
        """Add or rewrite an answer; the same topic is never stored twice.
        A matching not-given-yet item is removed. Returns "added" or "rewritten"."""
        topic = re.sub(r"\s+", " ", topic.replace(":", " -")).strip()
        answer = re.sub(r"\s+", " ", answer).strip()
        conn = self._conn()
        try:
            with conn:
                row = conn.execute("SELECT id FROM other_answers WHERE lower(topic) = lower(?)", (topic,)).fetchone()
                if row:
                    conn.execute("UPDATE other_answers SET answer = ? WHERE id = ?", (answer, row["id"]))
                    action = "rewritten"
                else:
                    conn.execute("INSERT INTO other_answers (topic, answer) VALUES (?, ?)", (topic, answer))
                    action = "added"
                conn.execute("DELETE FROM not_given_yet WHERE lower(item) = lower(?)", (topic,))
        finally:
            conn.close()
        return action

    def add_not_given(self, item: str, context: str = "Not given yet") -> bool:
        item = re.sub(r"\s+", " ", item.replace(";", ",")).strip()
        if "not given" not in context.lower():
            context = f"Not given yet ({context})"
        if any(n["item"].lower() == item.lower() for n in self.not_given_yet()):
            return False
        conn = self._conn()
        try:
            with conn:
                conn.execute("INSERT INTO not_given_yet (item, context) VALUES (?, ?)", (item, context))
        finally:
            conn.close()
        return True

    def set_meta(self, key: str, value: str) -> str | None:
        """Set one prompt_meta value (e.g. the "last updated" note). Returns the previous value."""
        before = self.meta().get(key)
        conn = self._conn()
        try:
            with conn:
                conn.execute("INSERT INTO prompt_meta (key, value) VALUES (?, ?) "
                             "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
        finally:
            conn.close()
        return before

    def snapshot(self) -> dict:
        """Everything a prompt import sets, for comparisons."""
        return {
            "hands_on": self.hands_on(), "studied_only": self.studied_only(), "will_learn": self.will_learn(),
            "no_skills": self.no_skills(), "team_notes": self.team_notes(), "other_answers": self.other_answers(),
            "not_given_yet": self.not_given_yet(), "sections": self.sections(), "meta": self.meta(),
        }

    def skills(self, table: str) -> list[str]:
        if table not in SKILL_LISTS:
            raise ValueError(table)
        return [r["skill"] for r in self._rows(f"SELECT skill FROM {table} ORDER BY id")]

    def studied_only(self) -> list[str]:
        return self.skills("studied_only")

    def will_learn(self) -> list[str]:
        return self.skills("will_learn")

    def no_skills(self) -> list[str]:
        return self.skills("no_skills")

    def team_notes(self) -> list[dict]:
        return [dict(r) for r in self._rows("SELECT workplace, note FROM team_notes ORDER BY id")]

    def other_answers(self) -> list[dict]:
        return [dict(r) for r in self._rows("SELECT topic, answer FROM other_answers ORDER BY id")]

    def not_given_yet(self) -> list[dict]:
        return [dict(r) for r in self._rows("SELECT item, context FROM not_given_yet ORDER BY id")]

    def sections(self) -> dict[str, str]:
        return {r["name"]: r["body"] for r in self._rows("SELECT name, body FROM prompt_sections ORDER BY id")}

    def meta(self) -> dict[str, str]:
        return {r["key"]: r["value"] for r in self._rows("SELECT key, value FROM prompt_meta")}

    def last_import(self) -> dict | None:
        rows = self._rows("SELECT * FROM prompt_imports ORDER BY id DESC LIMIT 1")
        if not rows:
            return None
        row = dict(rows[0])
        row["counts"] = json.loads(row["counts"])
        return row

    def counts(self) -> dict[str, int]:
        tables = ("hands_on", *SKILL_LISTS, "team_notes", "other_answers", "not_given_yet", "prompt_sections")
        return {t: self._rows(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"] for t in tables}

    def is_empty(self) -> bool:
        return self.last_import() is None

    def never_on_resume(self) -> set[str]:
        """Lower-cased skills that must never be written into a resume."""
        return {s.lower() for table in SKILL_LISTS for s in self.skills(table)}
