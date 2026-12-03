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
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from src.common.prompt_parser import ParsedPrompt

SKILL_LISTS = ("studied_only", "will_learn", "no_skills")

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
