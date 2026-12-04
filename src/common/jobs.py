"""Job intake: fetch a job post (or take pasted text) and store it.

Fetching is server-side and plain: one GET of the URL you give, then the
readable text is pulled out of the HTML. If the fetch fails, lands on a
login wall or yields too little text, :class:`FetchError` says why and the
app asks you to paste the text instead. Nothing is ever filled in from
search results or from a model's memory.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

from src.common.profile import connect

MIN_JOB_CHARS = 500       # below this the page almost certainly isn't the post
MIN_WEBSITE_CHARS = 200
FETCH_TIMEOUT = 20
MAX_BYTES = 3_000_000
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 (KHTML, like Gecko) resume-agent"

SOURCE_URL = "url"
SOURCE_PASTED = "pasted"

_LOGIN_URL = re.compile(r"/(login|signin|sign-in|sign_in|auth|authwall|checkpoint|sso)\b", re.I)
_LOGIN_TEXT = re.compile(
    r"(sign in to (view|continue|see|apply)|log ?in to (view|continue|see|apply)|join now to see|"
    r"you must (be )?(log|sign)ged in|please (log|sign) ?in|create an account to (view|continue)|"
    r"enable javascript|verify you are (a )?human|are you a robot|access denied|captcha)",
    re.I,
)


class FetchError(RuntimeError):
    """The page could not be used; the message tells the user what happened."""


# ------------------------------------------------------------------ HTML -> text
_SKIP_TAGS = {"script", "style", "noscript", "svg", "template", "iframe", "head", "nav", "footer", "form",
              "button", "select"}
_BLOCK_TAGS = {"p", "div", "section", "article", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6",
               "tr", "table", "header", "main", "aside", "dt", "dd", "blockquote", "pre", "hr"}


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.title = ""
        self._in_title = False
        self.meta: dict[str, str] = {}
        self.jsonld: list[str] = []
        self._in_jsonld = False
        self._jsonld_buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "title":
            self._in_title = True
        if tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key and a.get("content"):
                self.meta[key] = a["content"].strip()
        if tag == "script" and "ld+json" in a.get("type", "").lower():
            self._in_jsonld = True
            self._jsonld_buf = []
        if tag in _SKIP_TAGS:
            self.skip += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
        if tag == "li" and not self.skip:
            self.parts.append("- ")

    def handle_startendtag(self, tag, attrs):
        if tag in ("br", "hr"):
            self.parts.append("\n")
        elif tag == "meta":
            self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag == "script" and self._in_jsonld:
            self._in_jsonld = False
            self.jsonld.append("".join(self._jsonld_buf))
        if tag in _SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._in_jsonld:
            self._jsonld_buf.append(data)
        if not self.skip:
            self.parts.append(data)


def clean_text(text: str) -> str:
    lines = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = re.sub(r"[ \t ]+", " ", raw).strip()
        if line in ("-",):
            continue
        lines.append(line)
    out = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def _html_fragment_to_text(fragment: str) -> str:
    p = _TextExtractor()
    p.feed(fragment)
    return clean_text("".join(p.parts))


@dataclass
class PageText:
    text: str
    title: str = ""
    meta: dict = field(default_factory=dict)
    job_posting: dict | None = None  # schema.org JobPosting found on the page itself


def _find_job_posting(blobs: list[str]) -> dict | None:
    def walk(node):
        if isinstance(node, list):
            for n in node:
                found = walk(n)
                if found:
                    return found
        elif isinstance(node, dict):
            t = node.get("@type")
            if t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t):
                return node
            for key in ("@graph", "mainEntity"):
                if key in node:
                    found = walk(node[key])
                    if found:
                        return found
        return None

    for blob in blobs:
        try:
            found = walk(json.loads(blob.strip()))
        except (json.JSONDecodeError, ValueError):
            continue
        if found:
            return found
    return None


def html_to_text(html: str) -> PageText:
    p = _TextExtractor()
    p.feed(html)
    text = clean_text("".join(p.parts))
    posting = _find_job_posting(p.jsonld)
    if posting and posting.get("description"):
        # The post's own structured data often holds the full description when
        # the visible page is rendered by JavaScript.
        desc = _html_fragment_to_text(unescape(str(posting["description"])))
        if len(desc) > len(text):
            header = "\n".join(x for x in (posting.get("title"), _org_name(posting), _location(posting)) if x)
            text = clean_text(f"{header}\n\n{desc}")
    return PageText(text=text, title=clean_text(unescape(p.title)), meta=p.meta, job_posting=posting)


# ------------------------------------------------------------------ fetching
def _http_get(url: str):
    """One GET request. Separate so tests can replace it."""
    import requests

    return requests.get(
        url, timeout=FETCH_TIMEOUT, allow_redirects=True, stream=False,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9"},
    )


def normalize_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        raise FetchError("No URL given.")
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    parsed = urlparse(url)
    if not parsed.netloc or "." not in parsed.netloc:
        raise FetchError(f"{url!r} does not look like a web address.")
    return url


def fetch_page(url: str, *, min_chars: int = MIN_JOB_CHARS, what: str = "job post") -> PageText:
    """Fetch ``url`` and return its readable text, or raise FetchError."""
    url = normalize_url(url)
    try:
        resp = _http_get(url)
    except Exception as exc:  # network errors, TLS, timeouts, bad URLs
        raise FetchError(f"Could not reach {url}: {type(exc).__name__}. Paste the {what} text instead.") from exc

    final_url = str(getattr(resp, "url", url) or url)
    status = getattr(resp, "status_code", 0)
    if status in (401, 403, 407, 429, 999):
        raise FetchError(
            f"The site refused the request (HTTP {status}); it may need a login or block automated reads. "
            f"Paste the {what} text instead."
        )
    if status >= 400:
        raise FetchError(f"The page returned HTTP {status}. Paste the {what} text instead.")
    if _LOGIN_URL.search(urlparse(final_url).path) and final_url.rstrip("/") != url.rstrip("/"):
        raise FetchError(f"The link redirected to a login page ({final_url}). Paste the {what} text instead.")

    ctype = (resp.headers.get("content-type") or "").lower() if getattr(resp, "headers", None) else ""
    if ctype and not any(t in ctype for t in ("html", "text/plain", "xml")):
        raise FetchError(f"The link is not a web page ({ctype.split(';')[0]}). Paste the {what} text instead.")
    body = resp.text or ""
    if len(body) > MAX_BYTES:
        body = body[:MAX_BYTES]

    page = html_to_text(body) if ("html" in ctype or "<html" in body[:2000].lower() or "<body" in body.lower()) \
        else PageText(text=clean_text(body))
    if len(page.text) < min_chars:
        if _LOGIN_TEXT.search(page.text) or _LOGIN_TEXT.search(page.title):
            raise FetchError(f"The page asks you to sign in or prove you're human. Paste the {what} text instead.")
        raise FetchError(
            f"Only {len(page.text)} characters of readable text came back (the page may be built by JavaScript "
            f"or behind a login). Paste the {what} text instead."
        )
    if _LOGIN_TEXT.search(page.text[:1500]) and len(page.text) < min_chars * 3:
        raise FetchError(f"The page looks like a login or bot check. Paste the {what} text instead.")
    return page


# ------------------------------------------------------------------ title / company / location
def _org_name(posting: dict) -> str:
    org = posting.get("hiringOrganization")
    if isinstance(org, dict):
        return str(org.get("name") or "").strip()
    return str(org or "").strip()


def _location(posting: dict) -> str:
    locs = posting.get("jobLocation")
    locs = locs if isinstance(locs, list) else [locs] if locs else []
    out = []
    for loc in locs:
        addr = loc.get("address") if isinstance(loc, dict) else None
        if isinstance(addr, dict):
            parts = [addr.get(k) for k in ("addressLocality", "addressRegion", "addressCountry")]
            parts = [p.get("name") if isinstance(p, dict) else p for p in parts]
            out.append(", ".join(str(p) for p in parts if p))
        elif isinstance(addr, str):
            out.append(addr)
    if str(posting.get("jobLocationType", "")).upper() == "TELECOMMUTE":
        out.append("Remote")
    return "; ".join(o for o in out if o)


_LABELLED = {
    "title": re.compile(r"^(job title|title|position|role)\s*[:\-–]\s*(.+)$", re.I),
    "company": re.compile(r"^(company|employer|organization|organisation)\s*[:\-–]\s*(.+)$", re.I),
    "location": re.compile(r"^(location|locations|office|based in|work location)\s*[:\-–]\s*(.+)$", re.I),
}
_AT_COMPANY = re.compile(r"\bat\s+([A-Z][\w&.,' -]{1,60}?)(?:\s*[\(|\-–,]|$)")
_ABOUT_COMPANY = re.compile(r"^about\s+(?!the role|the job|this role|the position|you|us\b)(.{2,60})$", re.I)
_LOCATION_HINT = re.compile(r"\b(remote|hybrid|on-?site)\b", re.I)


def read_header(text: str, page: PageText | None = None) -> dict:
    """Best-effort title, company and location as read from the post.

    Only values that literally appear in the post (or its own page metadata)
    are returned; anything not found is "" and the user fills or confirms it.
    """
    found = {"title": "", "company": "", "location": ""}
    if page and page.job_posting:
        found["title"] = str(page.job_posting.get("title") or "").strip()
        found["company"] = _org_name(page.job_posting)
        found["location"] = _location(page.job_posting)

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    for ln in lines[:80]:
        for key, rx in _LABELLED.items():
            m = rx.match(ln)
            if m and not found[key]:
                found[key] = m.group(2).strip()[:120]

    if page and not found["company"]:
        found["company"] = page.meta.get("og:site_name", "")
    if page and not found["title"]:
        t = page.meta.get("og:title") or page.title
        found["title"] = re.split(r"\s+[|–-]\s+", t)[0].strip() if t else ""
    if not found["title"] and lines:
        found["title"] = lines[0][:120]
    if not found["company"]:
        for ln in lines[:15]:
            m = _AT_COMPANY.search(ln) or _ABOUT_COMPANY.match(ln)
            if m:
                found["company"] = m.group(1).strip().rstrip(".")
                break
    if not found["location"]:
        for ln in lines[:20]:
            if _LOCATION_HINT.search(ln) and len(ln) < 80:
                found["location"] = ln
                break
    return {k: v.strip() for k, v in found.items()}


# ------------------------------------------------------------------ store
SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,              -- 'url' or 'pasted'
    source_url TEXT NOT NULL DEFAULT '',
    website_url TEXT NOT NULL DEFAULT '',
    website_text TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    confirmed_at TEXT
);
CREATE TABLE IF NOT EXISTS analyses (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id),
    resume_id INTEGER,
    provider TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    result TEXT NOT NULL,
    checks TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class JobStore:
    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        with connect(self.db_path) as conn:
            conn.executescript(SCHEMA)

    def _exec(self, sql: str, params=()) -> int:
        conn = connect(self.db_path)
        try:
            with conn:
                return int(conn.execute(sql, params).lastrowid or 0)
        finally:
            conn.close()

    def _all(self, sql: str, params=()) -> list[dict]:
        conn = connect(self.db_path)
        try:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            conn.close()

    def add(self, *, text: str, source: str, source_url: str = "", website_url: str = "",
            website_text: str = "", title: str = "", company: str = "", location: str = "") -> dict:
        if source not in (SOURCE_URL, SOURCE_PASTED):
            raise ValueError(source)
        text = clean_text(text)
        if not text:
            raise ValueError("Job text is empty.")
        jid = self._exec(
            "INSERT INTO jobs (title, company, location, source, source_url, website_url, website_text, text, "
            "sha256, saved_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (title, company, location, source, source_url, website_url, website_text, text,
             hashlib.sha256(text.encode("utf-8")).hexdigest(), _now()),
        )
        return self.get(jid)

    def confirm(self, job_id: int, *, title: str, company: str, location: str) -> dict:
        if self.get(job_id) is None:
            raise KeyError(job_id)
        self._exec("UPDATE jobs SET title = ?, company = ?, location = ?, confirmed_at = ? WHERE id = ?",
                   (title.strip(), company.strip(), location.strip(), _now(), job_id))
        return self.get(job_id)

    def get(self, job_id: int) -> dict | None:
        rows = self._all("SELECT * FROM jobs WHERE id = ?", (job_id,))
        return rows[0] if rows else None

    def list(self, confirmed_only: bool = False) -> list[dict]:
        where = "WHERE confirmed_at IS NOT NULL " if confirmed_only else ""
        return self._all(f"SELECT * FROM jobs {where}ORDER BY id DESC")

    # analyses
    def save_analysis(self, *, job_id: int, resume_id: int | None, provider: str, model: str,
                      result: dict, checks: dict) -> int:
        return self._exec(
            "INSERT INTO analyses (job_id, resume_id, provider, model, created_at, result, checks) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (job_id, resume_id, provider, model, _now(), json.dumps(result), json.dumps(checks)),
        )

    def latest_analysis(self, job_id: int, resume_id: int | None = None) -> dict | None:
        if resume_id is None:
            rows = self._all("SELECT * FROM analyses WHERE job_id = ? ORDER BY id DESC LIMIT 1", (job_id,))
        else:
            rows = self._all("SELECT * FROM analyses WHERE job_id = ? AND resume_id = ? ORDER BY id DESC LIMIT 1",
                             (job_id, resume_id))
        if not rows:
            return None
        row = rows[0]
        row["result"] = json.loads(row["result"])
        row["checks"] = json.loads(row["checks"])
        return row
