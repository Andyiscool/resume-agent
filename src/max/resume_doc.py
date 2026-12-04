"""The active resume as a structure Max can edit without touching the original.

The resume text is split into nodes, one per logical line, in document order:

- ``preamble``      name and contact lines before the first heading (kept)
- ``heading``       a section heading (kept)
- ``entry_header``  a role's or project's header line: employer, title, dates,
                    location, project name (kept: never removed or changed)
- ``bullet``        a bullet under a role or project (editable); a wrapped bullet
                    line is joined to its bullet
- ``summary``       a summary paragraph or summary bullet (editable)
- ``skills``        one line of the skills section, split into items (editable)
- ``fixed``         education, certifications, publications and any other
                    section (kept as written)
- ``blank``         an empty line (kept)

Rendering a document that has not been edited gives back the original text
exactly: unchanged nodes are written from their raw lines. Edits never change
the stored resume; they are applied to a copy (see :meth:`ResumeDoc.apply`).
Protected nodes (everything that is not a bullet, summary or skills line)
refuse every edit with :class:`ProtectedLineError`.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field

from src.common import resume_roles as rr

EDITABLE = ("bullet", "summary", "skills")
PROTECTED_REASON = {
    "entry_header": "employer, title, date and project-name lines are never changed or removed",
    "fixed": "education, certifications, publications and other sections are kept as written",
    "preamble": "your name and contact lines are kept as written",
    "heading": "section headings are kept as written",
    "blank": "empty lines are not edited",
}

SECTION_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("summary", re.compile(r"^(?:professional |career |executive )?(?:summary|profile|objective|about me)$", re.I)),
    ("certifications", re.compile(
        r"^(?:certifications?|certificates|licenses?(?: (?:and|&) certifications?)?|"
        r"certifications? (?:and|&) licenses?|skills (?:and|&) certifications)$", re.I)),
    ("skills", re.compile(
        r"^(?:technical |core |key |relevant )?(?:skills|competencies|technologies|tools|"
        r"skills (?:and|&) (?:tools|technologies|interests))$", re.I)),
    ("experience", rr._SECTION_EXPERIENCE),
    ("projects", rr._SECTION_PROJECTS),
    ("education", re.compile(r"^(?:education|education (?:and|&) training|academic background)$", re.I)),
    ("publications", re.compile(r"^(?:publications?|papers|selected publications)$", re.I)),
    ("other", rr._SECTION_OTHER),
]
SECTION_LABEL = {"summary": "Summary", "skills": "Skills", "experience": "Experience", "projects": "Projects",
                 "education": "Education", "certifications": "Certifications", "publications": "Publications",
                 "other": "Other", "preamble": "Header"}

_BULLET_PREFIX = re.compile(r"^(\s*[-*•●○◦▪▫■□►▶➢➤✓✔·‣⁃–—]\s*)")
_CURRENT = re.compile(r"(present|current|now|ongoing)", re.I)
_SKILL_SEPS = (",", ";", "|", "•", "·")


class ProtectedLineError(ValueError):
    """An edit tried to change or remove a line that is always kept."""


class EditConflict(ValueError):
    """An edit's target is no longer in the working resume as expected."""


def norm(s: str) -> str:
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-")
    s = _BULLET_PREFIX.sub("", s.strip())
    return re.sub(r"\s+", " ", s).strip().rstrip(".").strip().lower()


def section_kind(line: str) -> str | None:
    s = line.strip().rstrip(":").strip()
    if not s or len(s.split()) > 5:
        return None
    for kind, rx in SECTION_PATTERNS:
        if rx.match(s):
            return kind
    return None


@dataclass
class Node:
    id: str
    kind: str
    section: str
    raw: list[str]
    text: str = ""
    entry: str | None = None
    prefix: str = ""
    label: str = ""
    items: list[str] = field(default_factory=list)
    sep: str = ", "
    modified: bool = False
    removed: bool = False
    added_by: str | None = None

    @property
    def editable(self) -> bool:
        return self.kind in EDITABLE


@dataclass
class Entry:
    id: str
    kind: str              # "role" or "project"
    section: str
    name: str
    header_text: str = ""
    current: bool = False
    aliases: list[str] = field(default_factory=list)

    def matches(self, name: str) -> bool:
        """True when ``name`` (a Where place or a model's entry name) refers to this entry."""
        n = re.sub(r"\s+", " ", (name or "")).strip().lower()
        if not n:
            return False
        names = [a.lower() for a in (self.name, *self.aliases) if a]
        return n in names or any(a and a in n for a in names) or (len(n) >= 4 and n in self.header_text.lower())


def _split_items(body: str) -> tuple[list[str], str]:
    """Split a skills line into items on its first top-level separator."""
    depth, first = 0, None
    for ch in body:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif depth == 0 and ch in _SKILL_SEPS:
            first = ch
            break
    if first is None:
        return [body.strip()], ", "
    m = re.search(rf"\s*{re.escape(first)}\s*", body)
    sep = m.group(0) if m else f"{first} "
    if sep.strip() == sep:  # "a,b" -> keep it compact; "a, b" -> keep the space
        sep = first
    parts, depth, buf = [], 0, []
    for ch in body:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        if ch == first and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()], sep


def _continues(prev_text: str, line: str, role_names: list[str] = ()) -> bool:
    """Is ``line`` the wrapped rest of the bullet above?

    With the stored role and project names (Intake tab), a short line after an
    unfinished bullet only starts a new role or project when it names one of them,
    so "...optimized for WAVE" + "HPC" stays one bullet."""
    if rr.DATE_RANGE.search(line):
        return False
    if line[0].islower() or line[0].isdigit() or line[0] in ",;)&":
        return True
    prev = prev_text.rstrip()
    if bool(rr._CONNECTORS.search(prev)) or prev.endswith((",", "-", "/", "&", "(")):
        return True
    names = [n.lower() for n in role_names if n]
    return bool(names) and not prev.endswith((".", "!", "?", ";", ":")) and len(line.split()) <= 6 \
        and not any(n in line.lower() for n in names)


class ResumeDoc:
    def __init__(self, text: str):
        self.text = text
        self.nodes: list[Node] = []
        self.entries: dict[str, Entry] = {}

    # ------------------------------------------------------------ queries
    def node(self, node_id: str) -> Node | None:
        return next((n for n in self.nodes if n.id == node_id), None)

    def live(self) -> list[Node]:
        return [n for n in self.nodes if not n.removed]

    def bullets(self, entry_id: str) -> list[Node]:
        return [n for n in self.live() if n.kind == "bullet" and n.entry == entry_id]

    def entry_text(self, entry_id: str) -> str:
        e = self.entries[entry_id]
        return "\n".join([e.header_text, *(b.text for b in self.bullets(entry_id))])

    def skills_nodes(self) -> list[Node]:
        return [n for n in self.live() if n.kind == "skills"]

    def find_entry(self, name: str) -> Entry | None:
        exact = [e for e in self.entries.values()
                 if (name or "").strip().lower() in [a.lower() for a in (e.name, *e.aliases)]]
        if exact:
            return exact[0]
        return next((e for e in self.entries.values() if e.matches(name)), None)

    def find_line(self, line: str, used: set = frozenset()) -> tuple[Node, str | None] | None:
        """The node (and skills item) whose text is ``line``, compared verbatim
        apart from whitespace, bullet markers, typographic quotes and a final period."""
        target = norm(line)
        if not target:
            return None
        for n in self.live():
            if n.kind in ("bullet", "summary") and norm(n.text) == target and (n.id, None) not in used:
                return n, None
            if n.kind == "skills":
                for item in n.items:
                    if norm(item) == target and (n.id, item) not in used:
                        return n, item
        for n in self.live():  # a protected line is found too, so the gate can say why it is refused
            if not n.editable and n.kind != "blank" and norm(" ".join(n.raw)) == target:
                return n, None
        return None

    def render(self) -> str:
        out: list[str] = []
        for n in self.nodes:
            if n.removed:
                continue
            if not n.modified:
                out.extend(n.raw)
            elif n.kind in ("bullet", "summary"):
                out.append(n.prefix + n.text)
            elif n.kind == "skills" and (n.items or n.label):
                out.append(n.prefix + n.label + n.sep.join(n.items))
        return "\n".join(out)

    def copy(self) -> "ResumeDoc":
        return copy.deepcopy(self)

    # ------------------------------------------------------------ edits
    def _editable(self, node_id: str) -> Node:
        n = self.node(node_id)
        if n is None or n.removed:
            raise EditConflict(f"line {node_id} is no longer in the working resume")
        if not n.editable:
            raise ProtectedLineError(PROTECTED_REASON.get(n.kind, "this line is kept as written"))
        return n

    def apply(self, op: dict) -> None:
        """Apply one edit. Every op names its target and the text it expects there."""
        kind = op["op"]
        if kind == "replace":
            n = self._editable(op["node"])
            if "expect" in op and norm(n.text) != norm(op["expect"]):
                raise EditConflict(f"'{op['expect']}' was already changed")
            n.text, n.modified = op["text"].strip(), True
        elif kind == "remove":
            n = self._editable(op["node"])
            if "expect" in op and norm(n.text) != norm(op["expect"]):
                raise EditConflict(f"'{op['expect']}' was already changed")
            n.removed = True
        elif kind in ("replace_item", "remove_item"):
            n = self._editable(op["node"])
            idx = next((i for i, it in enumerate(n.items) if norm(it) == norm(op["item"])), None)
            if idx is None:
                raise EditConflict(f"'{op['item']}' is no longer in the skills list")
            if kind == "replace_item":
                n.items[idx] = op["text"].strip()
            else:
                del n.items[idx]
            n.modified = True
        elif kind == "add_item":
            n = self._editable(op["node"])
            n.items.append(op["text"].strip())
            n.modified = True
        elif kind == "add_bullet":
            entry = self.entries.get(op["entry"])
            if entry is None:
                raise EditConflict("that role or project is not in the resume")
            bullets = self.bullets(entry.id)
            prefix = bullets[0].prefix if bullets else next(
                (b.prefix for b in self.nodes if b.kind == "bullet" and b.prefix.strip()), "- ")
            anchor = bullets[-1] if bullets else [n for n in self.live() if n.entry == entry.id][-1]
            new = Node(id=op["new_id"], kind="bullet", section=entry.section, raw=[], text=op["text"].strip(),
                       entry=entry.id, prefix=prefix, modified=True, added_by=op.get("by"))
            self.nodes.insert(self.nodes.index(anchor) + 1, new)
        elif kind == "reorder":
            # Listed bullets go first, in the given order; the rest keep their order.
            entry_id = op["entry"]
            current = self.bullets(entry_id)
            listed = [self.node(i) for i in op["ids"]]
            listed = [n for n in listed if n is not None and n in current]
            order = listed + [n for n in current if n not in listed]
            slots = sorted(self.nodes.index(n) for n in current)
            for slot, n in zip(slots, order):
                self.nodes[slot] = n
        elif kind == "reorder_items":
            n = self._editable(op["node"])
            wanted = [it for name in op["items"] for it in n.items if norm(it) == norm(name)]
            rest = [it for it in n.items if it not in wanted]
            new = list(dict.fromkeys(wanted)) + rest
            if new != n.items:
                n.items, n.modified = new, True
        else:
            raise ValueError(f"unknown edit {kind!r}")


def parse(text: str, role_names: list[str] = ()) -> ResumeDoc:
    doc = ResumeDoc(text)
    section = "preamble"
    cur: Entry | None = None
    cur_headers: list[str] = []
    cur_bullets = 0
    blank_since_header = False
    last_bullet: Node | None = None
    para: Node | None = None
    headers_by_entry: dict[str, list[str]] = {}

    def add(kind: str, raw: str, **kw) -> Node:
        n = Node(id=f"n{len(doc.nodes)}", kind=kind, section=section, raw=[raw], **kw)
        doc.nodes.append(n)
        return n

    def new_entry() -> Entry:
        e = Entry(id=f"e{len(doc.entries)}", kind="role" if section == "experience" else "project",
                  section=section, name="")
        doc.entries[e.id] = e
        headers_by_entry[e.id] = []
        return e

    for raw in text.split("\n"):
        s = raw.strip()
        if not s:
            add("blank", raw)
            last_bullet = para = None
            blank_since_header = True
            continue
        heading = section_kind(s) if not _BULLET_PREFIX.match(raw) else None
        if heading:
            section = heading
            cur, cur_bullets, last_bullet, para = None, 0, None, None
            add("heading", raw, text=s)
            continue
        m = _BULLET_PREFIX.match(raw)
        if section == "summary":
            if m:
                para = None
                add("summary", raw, text=raw[m.end():].strip(), prefix=m.group(1))
            elif para is not None:
                para.raw.append(raw)
                para.text += " " + s
            else:
                para = add("summary", raw, text=s, prefix=raw[: len(raw) - len(raw.lstrip())])
        elif section == "skills":
            prev = doc.nodes[-1] if doc.nodes else None
            if not m and prev is not None and prev.kind == "skills" and prev.label \
                    and not re.match(r"^[^:,;|]{1,40}:\s*\S", s):
                # A wrapped skills line ("...testing" + "automation, release management").
                prev.raw.append(raw)
                prev.text += " " + s
                body = _BULLET_PREFIX.sub("", prev.text)
                body = body[len(prev.label.strip()):].strip() if body.startswith(prev.label.strip()) else body
                prev.items, _ = _split_items(body)
                continue
            prefix = m.group(1) if m else raw[: len(raw) - len(raw.lstrip())]
            body = raw[len(prefix):]
            label = ""
            lm = re.match(r"^([^:,;|]{1,40}:\s*)(\S.*)$", body)
            if lm:
                label, body = lm.group(1), lm.group(2)
            items, sep = _split_items(body)
            add("skills", raw, text=s, prefix=prefix, label=label, items=items, sep=sep)
        elif section in ("experience", "projects"):
            if m:
                if cur is None:
                    cur, cur_bullets = new_entry(), 0
                last_bullet = add("bullet", raw, text=raw[m.end():].strip(), entry=cur.id, prefix=m.group(1))
                cur_bullets += 1
            elif last_bullet is not None and _continues(last_bullet.text, s, role_names):
                last_bullet.raw.append(raw)
                last_bullet.text += " " + s
            else:
                has_date = bool(rr.DATE_RANGE.search(s))
                sentence = len(s.split()) > 8 or s.endswith(".")
                if cur is not None and sentence and not has_date:
                    # A bullet without a marker (common in DOCX and PDF text).
                    last_bullet = add("bullet", raw, text=s, entry=cur.id,
                                      prefix=raw[: len(raw) - len(raw.lstrip())])
                    cur_bullets += 1
                    continue
                start_new = (cur is None or cur_bullets > 0 or blank_since_header
                             or (section == "experience" and has_date
                                 and any(rr.DATE_RANGE.search(h) for h in headers_by_entry[cur.id])))
                if start_new:
                    cur, cur_bullets = new_entry(), 0
                add("entry_header", raw, text=s, entry=cur.id)
                headers_by_entry[cur.id].append(s)
                blank_since_header = False
                last_bullet = None
        else:
            add("fixed", raw, text=s)

    for e in doc.entries.values():
        headers = headers_by_entry[e.id]
        e.header_text = " | ".join(headers)
        if e.kind == "role":
            dated = [h for h in headers if rr.DATE_RANGE.search(h)]
            name = ""
            for h in dated + [h for h in headers if h not in dated]:
                name = rr._pick_employer(rr.DATE_RANGE.sub(" ", h))
                if name:
                    break
            e.current = any(_CURRENT.search(m.group(0)) for h in dated for m in rr.DATE_RANGE.finditer(h))
        else:
            name = rr._project_name(headers[0]) if headers else ""
        stored = [r for r in role_names if r and r.lower() in e.header_text.lower()]
        e.name = stored[0] if stored else (name or (headers[0][:40] if headers else SECTION_LABEL[e.section]))
        e.aliases = list(dict.fromkeys(x for x in [*stored, name] if x and x != e.name))
    return doc


def resume_listing(doc: ResumeDoc) -> str:
    """The resume as Max sees it: sections, roles and projects with their lines."""
    out: list[str] = []
    for n in doc.live():
        if n.kind == "heading":
            kept = "" if n.section in ("summary", "skills", "experience", "projects") else " (kept as written)"
            out.append(f"\n## {SECTION_LABEL.get(n.section, n.section).upper()}{kept}")
        elif n.kind == "entry_header":
            e = doc.entries[n.entry]
            first = next(x for x in doc.nodes if x.entry == e.id and x.kind == "entry_header")
            if first is n:
                what = "ROLE" if e.kind == "role" else "PROJECT"
                tense = " (current role: present tense)" if e.current else ""
                out.append(f'{what} "{e.name}"{tense}')
            out.append(f"  header (never changed): {n.text}")
        elif n.kind == "bullet":
            out.append(f"  - {n.text}")
        elif n.kind == "summary":
            out.append(f"  {n.text}")
        elif n.kind == "skills":
            out.append(f"  skills{(' (' + n.label.strip(': ') + ')') if n.label else ''}: "
                       + " | ".join(n.items))
        elif n.kind == "fixed":
            out.append(f"  {n.text}")
    return "\n".join(out).strip()
