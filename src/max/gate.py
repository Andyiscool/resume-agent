"""The fact gate: deterministic checks, in code, on every line Max proposes.

It runs when a suggestion is created (before it is shown), again on your own
text when you edit a suggestion, and again just before any edit is applied to
the working resume. A suggestion that fails is never offered as acceptable; it
is listed as Blocked with the reasons.

What it checks (``check``):

Facts in the proposed text
- Every skill, tool or framework it names must be in the active resume or your
  hands-on list. In a bullet, a hands-on skill may only appear under a role or
  project listed in its Where (or one whose resume lines already name it).
- Anything on your studied-only, will-learn or "no" list is blocked.
- A hands-on entry saved as "skills list only" may go in the skills section,
  never in a bullet or the summary.
- Every number, percentage and number word, every capitalised name (employer,
  product, place, month) and every job-title word must appear in the active
  resume or your saved answers.
- Outcome words ("improved", "reduced", "saved"...) must be backed by your
  resume or answers; Max never invents a result.
- No run of six or more words copied from the job post (unless your resume
  already says it).
- A new bullet built from a hands-on answer may only use what you picked under
  What (plus common verbs and small words).

The evidence
- A quoted resume line must be in the resume verbatim; a saved answer must
  exist, with the Where and What it cites.

The structure (simulated on a copy of the working resume)
- Target lines must be quoted exactly and still be in the working resume.
- Employer, title, date and project-name lines, education, certifications and
  publications can never be changed or removed.
- A role or project keeps at least one bullet, and at least one bullet with a
  result if it had one.
- A skills-list item that a bullet mentions is never dropped.

Style rules (tense, length, filler words) are warnings, not blocks.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.cassidy import analyze as az
from src.common import resume_roles as rr
from src.common.profile import ProfileStore, same_skill
from src.max import resume_doc as rd

REWRITE, ADD, MERGE, CUT, REORDER = "rewrite", "add", "merge", "cut", "reorder"
TYPES = (REWRITE, ADD, MERGE, CUT, REORDER)
TEXT_TYPES = (REWRITE, ADD, MERGE)

LIST_LABEL = {"studied_only": "studied-only", "will_learn": "will-learn", "no_skills": '"no"'}

# Common tools and frameworks, so a lower-case or unknown mention is still checked.
TECH_TERMS = (
    "Python", "SQL", "NoSQL", "Java", "JavaScript", "TypeScript", "C++", "C#", "Go", "Golang", "Rust", "Ruby",
    "PHP", "Swift", "Kotlin", "Scala", "R", "MATLAB", "Perl", "Bash", "PowerShell", "HTML", "CSS", "Sass",
    "React", "Angular", "Vue", "Node.js", "Django", "Flask", "FastAPI", "Spring", "Rails", ".NET",
    "Docker", "Kubernetes", "Helm", "Terraform", "Ansible", "Puppet", "Chef", "Jenkins", "GitHub Actions",
    "CI/CD", "Git", "GitHub", "GitLab", "Bitbucket", "Linux", "Unix", "Windows Server", "Active Directory",
    "macOS", "iOS", "Android", "AWS", "Azure", "GCP", "Google Cloud", "Lambda", "EC2", "S3", "CloudFormation",
    "PostgreSQL", "MySQL", "SQLite", "MongoDB", "Redis", "Oracle", "Snowflake", "BigQuery", "Kafka", "Spark",
    "Hadoop", "Airflow", "dbt", "Tableau", "Power BI", "Looker", "Excel", "Google Workspace", "Office 365",
    "Microsoft 365", "SharePoint", "Jira", "Confluence", "ServiceNow", "Zendesk", "Salesforce", "SAP",
    "Okta", "Intune", "Jamf", "VMware", "Hyper-V", "Wireshark", "tcpdump", "Splunk", "Nagios", "Prometheus",
    "Grafana", "Nginx", "Apache", "GraphQL", "REST", "pandas", "NumPy", "TensorFlow", "PyTorch",
    "scikit-learn", "Figma",
)
# Matched case-sensitively, because the lower-case word means something else.
CASE_SENSITIVE = {"Go", "R", "Rust", "Swift", "Spring", "Rails", "Chef", "Puppet", "Helm", "Lambda", "Excel",
                  "Spark", "Oracle", "Apache", "React", "Vue", "REST", "Looker", "Figma", "Airflow"}

NUMBER_WORDS = {"two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
                "fifteen", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety",
                "hundred", "hundreds", "thousand", "thousands", "million", "millions", "billion", "billions",
                "dozen", "dozens", "half", "double", "doubled", "triple", "tripled", "twice"}
OUTCOME = re.compile(
    r"\b(improv|reduc|increas|decreas|sav(?:ed|ing|ings)\b|boost|accelerat|streamlin|optimi[sz]|eliminat|"
    r"maximi[sz]|minimi[sz]|exceed|achiev|grew\b|doubl|tripl|faster|efficien|revenue|profit|award|won\b|"
    r"cut (?:costs?|time)|shortened|lowered|raised|resulting)\w*", re.I)
RESULT = re.compile(
    r"\d|%|\$|\b(improv|reduc|increas|decreas|sav(?:ed|ing)|boost|accelerat|grew|doubl|tripl|exceed|achiev|"
    r"eliminat|shorten|lower|won|award|so that|resulting|which (?:let|allowed|helped))\w*", re.I)
FILLER = re.compile(
    r"\b(dynamic|passionate|innovative|robust|seamless(?:ly)?|cutting-edge|world-class|best-in-class|various|"
    r"successfully|highly|excellent|exceptional|outstanding|proven|extensive|detail-oriented|results-driven|"
    r"hard-?working|motivated|synerg\w*|leverag\w*|effectively|efficiently|strong|key)\b", re.I)
IRREGULAR_PAST = {
    "built", "wrote", "led", "ran", "made", "kept", "set", "met", "taught", "drove", "gave", "began", "brought",
    "bought", "chose", "did", "drew", "found", "got", "grew", "held", "knew", "laid", "left", "lent", "lost",
    "meant", "paid", "put", "read", "rode", "rose", "sent", "shut", "sold", "spoke", "spent", "split", "stood",
    "took", "told", "thought", "threw", "understood", "won", "cut", "dealt", "fed", "fit", "hit", "oversaw",
    "rebuilt", "rewrote", "sped", "spun", "struck", "swept", "undertook", "upheld", "won", "wound", "taught",
}
# Same spelling in present and past ("set up", "read") or not past at all ("need", "lead").
BOTH_TENSES = {"set", "put", "read", "cut", "hit", "fit", "split", "shut", "spread", "need", "lead", "feed",
               "speed", "seed", "embed", "proceed", "exceed"}
GENERIC_VERBS = {
    "used", "use", "uses", "using", "built", "build", "builds", "wrote", "write", "writes", "writing", "created",
    "create", "creates", "made", "make", "makes", "worked", "work", "works", "applied", "apply", "helped",
    "help", "helps", "supported", "support", "supports", "handled", "handle", "handles", "performed", "perform",
    "completed", "complete", "set", "sets", "ran", "run", "runs", "kept", "keep", "keeps", "followed", "follow",
    "tried", "try", "practiced", "practice", "assisted", "assist", "configured", "configure", "maintained",
    "maintain", "managed", "manage",
}
STOPWORDS = {
    "a", "an", "and", "or", "the", "to", "of", "in", "on", "for", "with", "by", "from", "at", "as", "into", "that",
    "this", "these", "those", "it", "its", "their", "them", "they", "our", "my", "me", "i", "we", "us", "be", "is",
    "are", "was", "were", "been", "being", "so", "via", "per", "each", "every", "all", "any", "some", "both",
    "when", "while", "where", "which", "who", "whom", "what", "how", "then", "than", "also", "plus", "new",
    "small", "short", "simple", "basic", "own", "other", "more", "most", "within", "across", "over", "under",
    "about", "after", "before", "during", "through", "out", "up", "down", "off", "not", "no", "can", "could",
    "would", "should", "will", "task", "tasks", "team", "teams", "project", "projects",
}
PHRASE_WORDS = 6
MAX_CHARS = 200

_WORD = re.compile(r"(?<![\w])[A-Za-z][A-Za-z0-9+#./&'-]*")   # "50K": the K is part of a number, not a name
_NUM = re.compile(r"\d+(?:[.,]\d+)*%?")


def _words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9+#]+", az._norm(s).lower())


def _stem(w: str) -> str:
    return w[:5] if len(w) > 5 else w


def mentions(term: str, text: str) -> bool:
    if term in CASE_SENSITIVE or len(term) <= 3:
        return re.search(rf"(?<![\w-]){re.escape(term)}(?![\w-])", text) is not None
    return re.search(rf"(?<![\w-]){re.escape(term)}(?![\w-])", text, re.I) is not None


def places(where: str) -> list[str]:
    return [p.strip() for p in re.split(r"[,;]", where or "") if p.strip()]


def is_result(text: str) -> bool:
    return bool(RESULT.search(text))


def _num_key(tok: str) -> str:
    return tok.replace(",", "").rstrip(".")


# ------------------------------------------------------------------ facts
@dataclass
class Facts:
    resume_text: str
    original: rd.ResumeDoc
    hands_on: list[dict]
    blocked: list[tuple[str, str]]           # (skill, list name)
    saved_text: str                          # hands-on, other answers and team notes as text
    job_text: str = ""
    terms: list[str] = field(default_factory=list)
    corpus: str = ""
    corpus_words: set = field(default_factory=set)
    corpus_stems: set = field(default_factory=set)
    numbers: set = field(default_factory=set)
    percents: set = field(default_factory=set)

    def hands_for(self, term: str) -> list[dict]:
        """Hands-on entries this term refers to ('SQL' -> 'SQL queries')."""
        out = []
        for h in self.hands_on:
            aliases = az.skill_aliases(h["skill"])
            if same_skill(h["skill"], term) or any(a.lower() == term.lower() for a in aliases) \
                    or any(mentions(term, a) for a in aliases):
                out.append(h)
        return out

    def blocked_hits(self, text: str) -> list[tuple[str, str]]:
        hits = []
        for skill, table in self.blocked:
            alias = next((a for a in az.skill_aliases(skill) if mentions(a, text)), None)
            if alias:
                hits.append((alias, table))
        return hits


def saved_answers_text(store: ProfileStore) -> str:
    lines = [f"{h['skill']} ({h['where_used']}): {h['what_did']}" for h in store.hands_on()]
    lines += [f"{a['topic']}: {a['answer']}" for a in store.other_answers()]
    lines += [f"{n['workplace']}: {n['note']}" for n in store.team_notes()]
    return "\n".join(lines)


def build_facts(store: ProfileStore, resume_text: str, *, job_text: str = "", key_terms: list[str] = (),
                role_names: list[str] = ()) -> Facts:
    blocked = [(s, t) for t in ("studied_only", "will_learn", "no_skills") for s in store.skills(t)]
    hands = store.hands_on()
    saved = saved_answers_text(store)
    corpus = f"{resume_text}\n{saved}"
    blocked_names = {a.lower() for s, _ in blocked for a in az.skill_aliases(s)}
    terms = [*TECH_TERMS, *(h["skill"] for h in hands), *key_terms]
    terms = [t for t in dict.fromkeys(x.strip() for x in terms if x and x.strip()) if t.lower() not in blocked_names]
    words = set(_words(corpus))
    numbers = {_num_key(t.rstrip("%")) for t in _NUM.findall(corpus)}
    percents = {_num_key(m.group(1)) for m in re.finditer(r"(\d+(?:[.,]\d+)?)\s*(?:%|percent\b)", corpus, re.I)}
    return Facts(resume_text=resume_text, original=rd.parse(resume_text, role_names), hands_on=hands,
                 blocked=blocked, saved_text=saved, job_text=job_text, terms=terms, corpus=corpus,
                 corpus_words=words, corpus_stems={_stem(w) for w in words}, numbers=numbers, percents=percents)


# ------------------------------------------------------------------ text checks
def _context(sug: dict, doc: rd.ResumeDoc) -> tuple[str, rd.Entry | None]:
    """Where the proposed text would go: ("skills" | "summary" | "bullet", entry)."""
    if sug.get("section") == "skills":
        return "skills", None
    if sug.get("section") == "summary":
        return "summary", None
    entry = doc.entries.get(sug.get("entry_id") or "")
    if entry is None:
        for t in sug.get("targets", []):
            n = doc.node(t.get("node") or "")
            if n is not None and n.entry:
                entry = doc.entries.get(n.entry)
                break
    return "bullet", entry


def check_text(text: str, ctx: str, entry: rd.Entry | None, facts: Facts) -> list[str]:
    reasons: list[str] = []
    seen: set[str] = set()

    def block(msg: str) -> None:
        if msg not in seen:
            seen.add(msg)
            reasons.append(msg)

    # 1. studied-only / will-learn / no
    for alias, table in facts.blocked_hits(text):
        block(f"'{alias}' is on your {LIST_LABEL[table]} list, so it never goes on the resume.")

    # 2. skills, tools and frameworks
    entry_text = facts.original.entry_text(entry.id) if entry is not None and entry.id in facts.original.entries \
        else ""
    for term in facts.terms:
        if not mentions(term, text) or facts.blocked_hits(term):
            continue
        hands = facts.hands_for(term)
        in_resume = mentions(term, facts.resume_text)
        if not hands and not in_resume:
            block(f"'{term}' is not in your resume or your hands-on list.")
            continue
        if ctx == "skills":
            continue
        usable = [h for h in hands if not ProfileStore.is_skills_list_only(h)]
        if ctx == "summary":
            if hands and not usable and not in_resume:
                block(f"'{term}' is saved as skills list only: it can go in the skills section, not in a sentence.")
            continue
        if entry is None or (entry_text and mentions(term, entry_text)):
            continue
        if hands:
            placed = [h for h in usable if any(entry.matches(p) for p in places(h["where_used"]))]
            if placed:
                continue
            if not usable:
                block(f"'{term}' is saved as skills list only: it can go in the skills section, not in a bullet.")
            else:
                where = "; ".join(h["where_used"] for h in usable)
                block(f"'{term}' is hands-on at {where}, not at {entry.name}.")
        elif term in TECH_TERMS:
            block(f"'{term}' is in your resume, but not under {entry.name}.")

    # 3. names: employers, products, places, months
    for i, m in enumerate(_WORD.finditer(text)):
        w = m.group(0).rstrip(".'-/&")
        if not w or w == "I" or not re.search(r"[A-Z]|\d|[+#]", w):
            continue
        prev = text[:m.start()].rstrip()
        plain_title = w[:1].isupper() and (w[1:].islower() or not w[1:]) and w.isalpha()
        if (i == 0 or prev.endswith((".", "!", "?", ":", ";", "(", '"'))) and plain_title:
            continue  # a capitalised word that starts a sentence
        if re.search(rf"(?<![\w]){re.escape(w)}(?![\w])", facts.corpus, re.I):
            continue
        if any(same_skill(w, h["skill"]) for h in facts.hands_on) or facts.blocked_hits(w):
            continue  # a blocked skill already has its own reason
        block(f"'{w}' is not in your resume or saved answers.")

    # 4. numbers, percentages, number words
    for tok in _NUM.findall(text):
        key = _num_key(tok.rstrip("%"))
        if tok.endswith("%") or re.search(rf"{re.escape(tok)}\s*percent", text, re.I):
            if key not in facts.percents:
                block(f"'{tok.rstrip('.')}' is not a figure in your resume or saved answers.")
        elif key not in facts.numbers:
            block(f"'{key}' is not a number in your resume or saved answers.")
    for w in _words(text):
        if w in NUMBER_WORDS and w not in facts.corpus_words:
            block(f"'{w}' is not a number in your resume or saved answers.")

    # 5. job titles
    for m in rr.TITLE_WORDS.finditer(text):
        w = m.group(0).lower()
        if w not in facts.corpus_words and w.rstrip("s") not in facts.corpus_words:
            block(f"'{m.group(0)}' is a job title that is not in your resume or saved answers.")

    # 6. outcomes
    for m in OUTCOME.finditer(text):
        if _stem(_words(m.group(0))[0]) not in facts.corpus_stems:
            block(f"'{m.group(0)}' claims a result that your resume and saved answers don't state.")

    # 7. copied job-post phrases
    if facts.job_text:
        tw, job = _words(text), " " + " ".join(_words(facts.job_text)) + " "
        own = " " + " ".join(_words(facts.corpus)) + " "
        for k in range(len(tw) - PHRASE_WORDS + 1):
            phrase = " ".join(tw[k:k + PHRASE_WORDS])
            if f" {phrase} " in job and f" {phrase} " not in own:
                block(f"copies a phrase from the job post ('{phrase}...'); use your own words.")
                break
    return reasons


def style_warnings(text: str, ctx: str, entry: rd.Entry | None) -> list[str]:
    out = []
    if ctx == "bullet" and text.strip():
        first = _words(text)[0] if _words(text) else ""
        past = first.endswith("ed") or first in IRREGULAR_PAST
        if entry is not None and entry.current and entry.kind == "role":
            if past and first not in BOTH_TENSES:
                out.append("This is your current role: start with a present-tense verb.")
        elif not past:
            out.append("Start the bullet with a past-tense verb.")
    if len(text) > MAX_CHARS:
        out.append("Longer than about two lines.")
    fillers = sorted({m.group(0).lower() for m in FILLER.finditer(text)})
    if fillers:
        out.append("Filler words: " + ", ".join(fillers) + ".")
    return out


def _content_check(text: str, allowed_sources: list[str]) -> list[str]:
    """Words in a new bullet that are not in the answer (or resume line) it rests on."""
    allowed = {_stem(w) for s in allowed_sources for w in _words(s)}
    missing = []
    for w in _words(text):
        if len(w) < 4 or w in STOPWORDS or w in GENERIC_VERBS or w.isdigit():
            continue
        if _stem(w) not in allowed and w not in missing:
            missing.append(w)
    return missing


# ------------------------------------------------------------------ evidence
def check_evidence(sug: dict, text: str, entry: rd.Entry | None, facts: Facts) -> list[str]:
    ev = sug.get("evidence") or {}
    source = ev.get("source", "")
    reasons: list[str] = []
    if source == "resume":
        if not ev.get("text") or not az.quote_in_text(ev["text"], facts.resume_text):
            reasons.append("The resume line given as evidence is not in your resume.")
        elif sug["type"] == ADD and sug.get("section") != "skills" and entry is not None:
            missing = _content_check(text, [ev["text"], entry.header_text, entry.name])
            if missing:
                reasons.append("Uses words that are not in the resume line it rests on: " + ", ".join(missing) + ".")
        return reasons
    if source != "saved answer":
        return ["No evidence given: every suggestion must rest on a resume line or a saved answer."]

    skill = (ev.get("skill") or "").strip()
    hits = [h for h in facts.hands_on if skill and same_skill(h["skill"], skill)]
    if not hits and skill:
        hits = facts.hands_for(skill)
    if not hits:
        if skill and facts.blocked_hits(skill):
            return [f"'{skill}' is not hands-on, so it cannot support a resume line."]
        topic = skill or ev.get("text", "")
        answer = next((a for a in [*_other_answers(facts)] if topic and topic.lower() in a.lower()), None)
        if answer is None:
            return ["The saved answer given as evidence is not in your profile."]
        return reasons
    h = hits[0]
    if ev.get("where") and not all(any(rd.norm(p) == rd.norm(q) or rd.norm(p) in rd.norm(h["where_used"])
                                       for q in places(h["where_used"])) for p in places(ev["where"])):
        reasons.append(f"'{ev['where']}' is not a Where you saved for {h['skill']} ({h['where_used'] or 'none'}).")
    picked = [p.strip() for p in re.split(r";", ev.get("what") or "") if p.strip()]
    for p in picked:
        if rd.norm(p) not in rd.norm(h["what_did"]):
            reasons.append(f"'{p}' is not a What you saved for {h['skill']}.")
    if sug["type"] == ADD and sug.get("section") != "skills":
        if ProfileStore.is_skills_list_only(h):
            reasons.append(f"{h['skill']} is saved as skills list only, so it cannot become a bullet.")
        elif entry is not None and not any(entry.matches(p) for p in places(h["where_used"])):
            reasons.append(f"{h['skill']} was picked for {h['where_used']}, not {entry.name}.")
        else:
            missing = _content_check(text, [h["skill"], h["what_did"] if not picked else "; ".join(picked),
                                            entry.name if entry else ""])
            if missing:
                reasons.append(f"Uses words that are not in what you picked for {h['skill']}: "
                               + ", ".join(missing) + ".")
    return reasons


def _other_answers(facts: Facts) -> list[str]:
    hand_lines = {f"{h['skill']} ({h['where_used']}): {h['what_did']}" for h in facts.hands_on}
    return [ln for ln in facts.saved_text.splitlines() if ln not in hand_lines]


# ------------------------------------------------------------------ structure
def ops_for(sug: dict, text: str, doc: rd.ResumeDoc) -> tuple[list[dict], list[str]]:
    """The edits a suggestion makes, or the reasons it cannot be planned."""
    typ, targets = sug["type"], sug.get("targets", [])
    reasons: list[str] = []
    for t in targets:
        if not t.get("node"):
            reasons.append(f"'{t['text']}' is not a line in your resume (Max must quote lines exactly).")
            continue
        n = doc.node(t["node"])
        if n is not None and not n.editable:
            reasons.append(f"'{t['text']}': {rd.PROTECTED_REASON.get(n.kind, 'kept as written')}.")
    if typ in TEXT_TYPES and not text.strip():
        reasons.append("There is no proposed text.")
    if typ in (REWRITE, CUT) and len(targets) != 1:
        reasons.append(f"A {typ} needs exactly one target line.")
    if typ == MERGE and len(targets) < 2:
        reasons.append("A merge needs at least two lines.")
    if reasons:
        return [], reasons

    def edit(t: dict, replace: str | None) -> dict:
        if t.get("item") is not None:
            return ({"op": "replace_item", "node": t["node"], "item": t["item"], "text": replace}
                    if replace is not None else {"op": "remove_item", "node": t["node"], "item": t["item"]})
        return ({"op": "replace", "node": t["node"], "expect": t["text"], "text": replace}
                if replace is not None else {"op": "remove", "node": t["node"], "expect": t["text"]})

    if typ == REWRITE:
        return [edit(targets[0], text)], []
    if typ == CUT:
        return [edit(targets[0], None)], []
    if typ == MERGE:
        entries = {(doc.node(t["node"]) or rd.Node("", "", "", [])).entry for t in targets}
        if len(entries) > 1:
            return [], ["Merged lines must come from the same role or project."]
        return [edit(targets[0], text), *(edit(t, None) for t in targets[1:])], []
    if typ == ADD:
        if sug.get("section") == "skills":
            nodes = doc.skills_nodes()
            if not nodes:
                return [], ["Your resume has no skills section to add to."]
            return [{"op": "add_item", "node": nodes[-1].id, "text": text}], []
        if sug.get("section") == "summary" or not sug.get("entry_id"):
            return [], [f"No role or project in your resume is called '{sug.get('entry_name') or ''}'."]
        return [{"op": "add_bullet", "entry": sug["entry_id"], "new_id": f"{sug['id']}+", "text": text,
                 "by": sug["id"]}], []
    if typ == REORDER:
        if not targets:
            return [], ["A reorder needs the lines in their new order."]
        if sug.get("section") == "skills":
            nodes = {t["node"] for t in targets}
            if len(nodes) > 1:
                return [], ["Reorder items within one skills line."]
            return [{"op": "reorder_items", "node": targets[0]["node"], "items": [t["item"] or t["text"]
                                                                               for t in targets]}], []
        entries = {(doc.node(t["node"]) or rd.Node("", "", "", [])).entry for t in targets}
        if len(entries) != 1 or None in entries:
            return [], ["Reordered lines must come from one role or project."]
        return [{"op": "reorder", "entry": entries.pop(), "ids": [t["node"] for t in targets]}], []
    return [], [f"Unknown suggestion type '{typ}'."]


def protected_signature(doc: rd.ResumeDoc) -> list[tuple[str, tuple]]:
    return [(n.id, tuple(n.raw)) for n in doc.nodes if not n.editable and not n.removed]


def structure_rules(before: rd.ResumeDoc, after: rd.ResumeDoc) -> list[str]:
    """Limits that must hold after an edit, whatever the edit was."""
    reasons = []
    if protected_signature(before) != protected_signature(after):
        reasons.append("An employer, title, date, education, certification or publication line would change.")
    for e in after.entries.values():
        had, has = before.bullets(e.id), after.bullets(e.id)
        if had and not has:
            reasons.append(f"Would leave {e.name} with no bullets; shorten it to one or two instead.")
        elif any(is_result(b.text) for b in had) and not any(is_result(b.text) for b in has):
            reasons.append(f"Would leave {e.name} without a bullet that shows a result.")
    before_items = {(n.id, i) for n in before.skills_nodes() for i in n.items}
    after_items = {(n.id, i) for n in after.skills_nodes() for i in n.items}
    bullets = "\n".join(b.text for b in after.live() if b.kind in ("bullet", "summary"))
    for _, item in sorted(before_items - after_items):
        if item and mentions(item, bullets):
            reasons.append(f"A bullet mentions '{item}', so it stays in the skills list.")
    return reasons


# ------------------------------------------------------------------ the gate
def check(sug: dict, working: rd.ResumeDoc, facts: Facts, text: str | None = None) -> dict:
    """Run every check on ``sug`` (with ``text`` instead of its proposed text, for edits)."""
    text = (sug.get("proposed", "") if text is None else text).strip()
    reasons: list[str] = []
    warnings: list[str] = []
    ctx, entry = _context(sug, working)
    ops, struct = ops_for(sug, text, working)
    reasons += struct
    if sug["type"] in TEXT_TYPES and text:
        reasons += check_text(text, ctx, entry, facts)
        warnings += style_warnings(text, ctx, entry)
    if sug["type"] != REORDER:
        reasons += check_evidence(sug, text, entry, facts)
    if ops:
        after = working.copy()
        try:
            for op in ops:
                after.apply(op)
        except (rd.ProtectedLineError, rd.EditConflict) as exc:
            reasons.append(str(exc)[:1].upper() + str(exc)[1:] + ".")
        else:
            reasons += structure_rules(working, after)
    reasons = list(dict.fromkeys(reasons))
    return {"ok": not reasons, "reasons": reasons, "warnings": warnings, "ops": ops if not reasons else []}
