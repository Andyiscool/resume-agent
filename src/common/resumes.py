"""Resume versions: saved files, their extracted text and the active one."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from pathlib import Path

from src.common.profile import connect
from src.common.resume_text import extract_text

SCHEMA = """
CREATE TABLE IF NOT EXISTS resumes (
    id INTEGER PRIMARY KEY,
    original_name TEXT NOT NULL,
    stored_name TEXT NOT NULL,
    uploaded_at TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    text TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 0
);
"""


def _safe_name(name: str) -> str:
    base = Path(name).name
    return re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._") or "resume"


class ResumeStore:
    def __init__(self, db_path: Path | str, resumes_dir: Path | str):
        self.db_path = Path(db_path)
        self.resumes_dir = Path(resumes_dir)
        with connect(self.db_path) as conn:
            conn.executescript(SCHEMA)

    def add(self, filename: str, data: bytes) -> dict:
        """Extract text, save the file with a timestamp and record it.

        Text is extracted first, so an unreadable file is never saved.
        """
        text = extract_text(filename, data)
        now = datetime.now()
        self.resumes_dir.mkdir(parents=True, exist_ok=True)
        stem = f"{now:%Y%m%d-%H%M%S}_{_safe_name(filename)}"
        target = self.resumes_dir / stem
        n = 1
        while target.exists():
            n += 1
            target = self.resumes_dir / f"{now:%Y%m%d-%H%M%S}-{n}_{_safe_name(filename)}"
        target.write_bytes(data)
        conn = connect(self.db_path)
        try:
            with conn:
                cur = conn.execute(
                    "INSERT INTO resumes (original_name, stored_name, uploaded_at, sha256, text) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (filename, target.name, now.isoformat(timespec="seconds"),
                     hashlib.sha256(data).hexdigest(), text),
                )
                rid = int(cur.lastrowid)
        finally:
            conn.close()
        return self.get(rid)

    def list(self) -> list[dict]:
        conn = connect(self.db_path)
        try:
            rows = conn.execute("SELECT * FROM resumes ORDER BY id DESC").fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def get(self, resume_id: int) -> dict | None:
        conn = connect(self.db_path)
        try:
            row = conn.execute("SELECT * FROM resumes WHERE id = ?", (resume_id,)).fetchone()
        finally:
            conn.close()
        return dict(row) if row else None

    def find_by_hash(self, sha256: str) -> dict | None:
        return next((r for r in self.list() if r["sha256"] == sha256), None)

    def set_active(self, resume_id: int) -> None:
        if self.get(resume_id) is None:
            raise KeyError(resume_id)
        conn = connect(self.db_path)
        try:
            with conn:
                conn.execute("UPDATE resumes SET is_active = 0")
                conn.execute("UPDATE resumes SET is_active = 1 WHERE id = ?", (resume_id,))
        finally:
            conn.close()

    def active(self) -> dict | None:
        return next((r for r in self.list() if r["is_active"]), None)

    def path_of(self, record: dict) -> Path:
        return self.resumes_dir / record["stored_name"]
