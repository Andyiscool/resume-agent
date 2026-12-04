"""Streamlit shell: Intake, Cassidy, Max, Profile.

The Max tab lives in src/app/max_view.py.

Run with:  streamlit run src/app/main.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402

from src.cassidy import questions as qs  # noqa: E402
from src.cassidy.analyze import AnalysisError  # noqa: E402
from src.common import intake, llm  # noqa: E402
from src.common import resume_roles as rr  # noqa: E402
from src.common.jobs import JobStore  # noqa: E402
from src.common.audit import AuditLog  # noqa: E402
from src.common.paths import Workspace, my_workspace, sample_workspace  # noqa: E402
from src.common.profile import ProfileStore  # noqa: E402
from src.common.resume_text import SUPPORTED_EXTENSIONS, ExtractionError  # noqa: E402
from src.common.resumes import ResumeStore  # noqa: E402
from src.app.max_view import max_tab  # noqa: E402

WORKSPACES = {"My data": my_workspace, "Sample data": sample_workspace}

st.set_page_config(page_title="Resume Agent", layout="wide")

# Make selected choices in the question form stand out clearly.
st.markdown("""
<style>
button[data-testid="stBaseButton-pillsActive"] {
    background-color: #1f6feb !important; color: #ffffff !important; border-color: #1f6feb !important;
    font-weight: 600 !important;
}
button[data-testid="stBaseButton-pillsActive"] * { color: #ffffff !important; }
</style>
""", unsafe_allow_html=True)


def flash(message: str, kind: str = "success") -> None:
    st.session_state["flash"] = (kind, message)


def show_flash() -> None:
    if "flash" in st.session_state:
        kind, message = st.session_state.pop("flash")
        getattr(st, kind)(message)


# ------------------------------------------------------------------ sidebar
def sidebar() -> Workspace:
    with st.sidebar:
        st.header("Resume Agent")
        choice = st.radio(
            "Workspace", list(WORKSPACES), key="workspace",
            help="Sample data is invented and stored separately, so it never touches your own profile.",
        )
        if st.button("Load sample data", width="stretch"):
            intake.load_sample(sample_workspace())
            st.session_state["workspace_next"] = "Sample data"
            flash("Sample data (resume, prompt file and a job post) loaded into the Sample data workspace.")
            st.rerun()

        st.divider()
        try:
            st.caption(f"LLM: **{llm.describe(llm.get_provider())}**")
        except ValueError as exc:
            st.caption(f"LLM: {exc}")

        ws = WORKSPACES[choice]()
        with st.expander("Audit log (latest 20)"):
            entries = AuditLog(ws.audit_path).read(limit=20)
            if not entries:
                st.caption("Nothing logged yet.")
            for e in reversed(entries):
                st.caption(f"{e['ts']} · {e['kind']}")
    return ws


# ------------------------------------------------------------------ intake
def intake_tab(ws: Workspace) -> None:
    job_section(ws)
    st.divider()
    resume_section(ws)


def _job_label(j: dict) -> str:
    who = " · ".join(x for x in (j["title"] or "untitled", j["company"], j["location"]) if x)
    src = "pasted" if j["source"] == "pasted" else "from URL"
    return f"#{j['id']} · {who} · {src} · {j['saved_at'][:10]}"


def job_section(ws: Workspace) -> None:
    st.subheader("Job")
    st.caption(
        "Give the official job post URL, or paste the post's text. The page is read once from the URL you give; "
        "if that fails, paste the text. Nothing is filled in from search results or memory."
    )
    with st.form(f"job_form_{ws.name}"):
        url = st.text_input("Official job post URL")
        website = st.text_input("Company website URL (optional)",
                                help="Used for culture and team facts, labelled 'website'.")
        pasted = st.text_area("Paste job text", height=180,
                              help="If you paste text, it is used instead of fetching the URL.")
        submitted = st.form_submit_button("Read job", type="primary")
    if submitted:
        with st.spinner("Reading the job post..."):
            read = intake.read_job(ws, url=url, website_url=website, pasted=pasted)
        for w in read.warnings:
            st.warning(w)
        if read.errors:
            for e in read.errors:
                st.error(e)
            st.info("Paste the full job post into **Paste job text** above and click **Read job** again.")
        else:
            st.session_state[f"pending_job_{ws.name}"] = read.job["id"]

    store = JobStore(ws.db_path)
    pending_id = st.session_state.get(f"pending_job_{ws.name}")
    pending = store.get(pending_id) if pending_id else None
    if pending and not pending["confirmed_at"]:
        st.markdown("#### Check the job that was read")
        st.caption("These were read from the post. Anything blank was not found; fill it in or fix it, then confirm.")
        c1, c2, c3 = st.columns(3)
        title = c1.text_input("Job title", pending["title"], key=f"jt_{pending['id']}")
        company = c2.text_input("Company", pending["company"], key=f"jc_{pending['id']}")
        location = c3.text_input("Location", pending["location"], key=f"jl_{pending['id']}")
        src = "pasted text" if pending["source"] == "pasted" else pending["source_url"]
        st.caption(f"Source: {src} · saved {pending['saved_at']}"
                   + (f" · website: {pending['website_url']}" if pending["website_url"] else ""))
        with st.expander("Text that was read", expanded=False):
            st.text(pending["text"])
        if st.button("This is the right job", type="primary", key=f"confirm_{pending['id']}"):
            intake.confirm_job(ws, pending["id"], title=title, company=company, location=location)
            st.session_state.pop(f"pending_job_{ws.name}", None)
            st.session_state[f"cassidy_job_{ws.name}"] = pending["id"]
            flash(f"Job #{pending['id']} confirmed. Open the Cassidy tab to analyse it.")
            st.rerun()

    confirmed = store.list(confirmed_only=True)
    if confirmed:
        st.markdown("#### Saved jobs")
        st.dataframe(
            [{"#": j["id"], "title": j["title"], "company": j["company"], "location": j["location"],
              "source": j["source"], "url": j["source_url"], "saved": j["saved_at"]} for j in confirmed],
            hide_index=True, width="stretch",
        )


ROLE_SOURCE = {"code": "found in your resume", "model": "found by Cassidy (each name checked against your resume)",
               "edited": "edited by you", "none": "none found"}


def roles_editor(ws: Workspace, resume: dict) -> None:
    found = intake.resume_roles(ws, resume)
    st.markdown("**Roles and projects found**")
    st.caption(f"Employer and project names ({ROLE_SOURCE.get(found['source'], found['source'])}). These are "
               "the only 'Where' choices in Cassidy's questions. Rename, remove or add rows, then save. "
               f"Names are capped at {rr.MAX_NAME} characters.")
    edited = st.data_editor(
        [{"name": n} for n in found["names"]], num_rows="dynamic", hide_index=True, width="stretch",
        column_config={"name": st.column_config.TextColumn("Name", max_chars=rr.MAX_NAME)},
        key=f"roles_{ws.name}_{resume['id']}_{found['updated_at']}",
    )
    names = [(r.get("name") or "").strip() for r in edited]
    if [n for n in names if n] != found["names"]:
        if st.button("Save roles and projects", key=f"roles_save_{resume['id']}"):
            _, notes = intake.save_resume_roles(ws, resume["id"], names)
            flash("Roles and projects saved." + (" " + "; ".join(notes) if notes else ""))
            st.rerun()
    if not found["names"]:
        st.info("No employer or project names were found in this resume. Add them above, or Cassidy will try "
                "to find them when she prepares your questions.")


def resume_section(ws: Workspace) -> None:
    st.subheader("Import resume")
    st.caption("Upload the resume you wrote (PDF, DOCX or TXT). Each upload is kept as a separate version.")
    upload = st.file_uploader(
        "Import resume", type=[e.lstrip(".") for e in SUPPORTED_EXTENSIONS], key=f"resume_up_{ws.name}"
    )
    if upload is not None and st.button("Save this resume", type="primary"):
        try:
            record = intake.import_resume(ws, upload.name, upload.getvalue())
        except ExtractionError as exc:
            st.error(str(exc))
        else:
            flash(f"Saved {record['original_name']} as version #{record['id']}.")
            st.rerun()

    store = ResumeStore(ws.db_path, ws.resumes_dir)
    versions = store.list()
    st.divider()
    st.subheader("Versions")
    if not versions:
        st.info("No resume imported yet. Upload one above, or use **Load sample data** in the sidebar.")
        return

    active = store.active()
    if active:
        st.success(f"Active resume: #{active['id']} · {active['original_name']} · {active['uploaded_at']}")
        roles_editor(ws, active)
    else:
        st.warning("No active resume yet. Pick a version below and mark it active.")

    st.dataframe(
        [
            {
                "#": v["id"],
                "active": "✓" if v["is_active"] else "",
                "file": v["original_name"],
                "uploaded": v["uploaded_at"],
                "characters": len(v["text"]),
            }
            for v in versions
        ],
        hide_index=True,
        width="stretch",
    )

    labels = {v["id"]: f"#{v['id']} · {v['original_name']} · {v['uploaded_at']}" for v in versions}
    default = active["id"] if active else versions[0]["id"]
    picked = st.selectbox(
        "Version", list(labels), index=list(labels).index(default), format_func=labels.get,
        key=f"version_{ws.name}",
    )
    record = store.get(picked)
    if not record["is_active"] and st.button("Mark as active resume"):
        intake.set_active_resume(ws, picked)
        flash(f"Version #{picked} is now the active resume.")
        st.rerun()

    st.markdown("**Extracted text** — check that nothing is missing or garbled.")
    if not record["text"].strip():
        st.warning("No text could be extracted. A scanned PDF has no selectable text; try DOCX or TXT.")
    st.text_area("Extracted text", record["text"], height=420, disabled=True, label_visibility="collapsed",
                 key=f"text_{ws.name}_{picked}")


# ------------------------------------------------------------------ cassidy
RATING_LABEL = {"strong": "🟢 strong", "partial": "🟡 partial", "no match": "🔴 no match",
                "studied only": "⚪ studied only", "will learn": "⚪ will learn"}
SUPPORT_LABEL = {"resume": "resume", "from saved answers": "from saved answers",
                 "unverified": "unverified", "none": "—"}


def cassidy_tab(ws: Workspace) -> None:
    st.subheader("Cassidy, career advisor")
    store = JobStore(ws.db_path)
    jobs = store.list(confirmed_only=True)
    if not jobs:
        st.info("No confirmed job yet. Read a job post on the Intake tab and click **This is the right job**.")
        return
    resume = ResumeStore(ws.db_path, ws.resumes_dir).active()
    if resume is None:
        st.info("No active resume. Import one on the Intake tab.")
        return

    ids = [j["id"] for j in jobs]
    default = st.session_state.get(f"cassidy_job_{ws.name}")
    labels = {j["id"]: _job_label(j) for j in jobs}
    c1, c2 = st.columns([3, 1])
    job_id = c1.selectbox("Job", ids, index=ids.index(default) if default in ids else 0,
                          format_func=labels.get, key=f"cassidy_pick_{ws.name}")
    providers = llm.available_providers()
    current = llm.get_provider()
    provider = c2.selectbox("Provider", providers, index=providers.index(current) if current in providers else 0,
                            key="cassidy_provider",
                            help="claude-cli uses your local Claude Code sign-in. Groq and Anthropic appear "
                                 "only when their key is set in .env.")
    st.caption(f"Resume: #{resume['id']} · {resume['original_name']} · {llm.describe(provider)}")

    analysis = store.latest_analysis(job_id, resume["id"])
    label = "Re-run analysis" if analysis else "Run analysis"
    if st.button(label, type="primary"):
        msg = "Cassidy is reading the job post and your resume"
        if provider == llm.CLAUDE_CLI:
            msg += " via `claude -p`. This can take a minute or two"
        with st.status(msg + "...", expanded=True) as status:
            st.write("Sending the job post, resume and profile to the model, then checking every quote in code.")
            try:
                analysis = intake.run_analysis(ws, job_id, provider=provider)
            except (AnalysisError, llm.LLMError, ValueError) as exc:
                status.update(label="Analysis failed", state="error")
                st.error(str(exc))
                raw = getattr(exc, "raw", "")
                if raw:
                    with st.expander("Model reply"):
                        st.text(raw[:20000])
                return
            status.update(label="Analysis done", state="complete", expanded=False)

    if not analysis:
        st.info("No analysis for this job and resume yet. Click **Run analysis**.")
        return
    render_analysis(analysis, store.get(job_id))
    st.divider()
    check_with_me(ws, job_id, analysis, provider, resume)


# ------------------------------------------------------------------ check with me
def _status_call(message: str, provider: str, fn):
    """Run ``fn`` inside a progress message; return its result or None after showing the error."""
    if provider == llm.CLAUDE_CLI:
        message += " via `claude -p`. This can take a minute or two"
    with st.status(message + "...", expanded=True) as status:
        try:
            result = fn()
        except (AnalysisError, llm.LLMError, ValueError) as exc:
            status.update(label="Something went wrong", state="error")
            st.error(str(exc))
            if getattr(exc, "raw", ""):
                with st.expander("Model reply"):
                    st.text(exc.raw[:20000])
            return None
        status.update(label="Done", state="complete", expanded=False)
    return result


def check_with_me(ws: Workspace, job_id: int, analysis: dict, provider: str, resume: dict) -> None:
    st.markdown("## Check with me")
    qstore = qs.QuestionStore(ws.db_path)
    qset = qstore.latest(job_id)
    newer_analysis = (qset is not None and analysis["provider"] != intake.RECHECK_PROVIDER
                      and analysis["id"] > qset["analysis_id"])
    if qset is None or (qset["submitted_at"] and newer_analysis):
        st.caption("Cassidy asks everything she needs in one form: your experience with each gap skill, "
                   "and anything the post asks that your resume and saved answers don't cover.")
        if st.button("Prepare my questions", type="primary", key=f"prep_{job_id}"):
            made = _status_call("Cassidy is preparing your questions", provider,
                                lambda: intake.prepare_questions(ws, job_id, provider=provider))
            if made:
                st.rerun()
        if qset is None:
            return
    if qset["submitted_at"]:
        render_outcome(qset)
    else:
        question_form(ws, qset, provider, intake.resume_roles(ws, resume)["names"])


def _answer_state(set_id: int, q: dict) -> dict:
    k = f"qs{set_id}_{q['id']}"
    get = st.session_state.get
    if q["kind"] == "skill":
        return {"level": get(f"{k}_level"), "where": get(f"{k}_where") or [], "what": get(f"{k}_what") or [],
                "where_other": get(f"{k}_where_other", ""), "what_other": get(f"{k}_what_other", "")}
    if q["kind"] == "choice":
        return {"choice": get(f"{k}_choice")}
    return {"text": get(f"{k}_text", "")}


def _is_answered(q: dict, a: dict) -> bool:
    if q["kind"] == "skill":
        return bool(a.get("level"))
    if q["kind"] == "choice":
        return bool(a.get("choice"))
    return bool((a.get("text") or "").strip())


def question_form(ws: Workspace, qset: dict, provider: str, roles: list[str]) -> None:
    questions = qset["questions"]
    if not questions:
        st.success("Cassidy has no questions: your resume and saved answers already cover this job.")
        if qset["report"]["skipped"]:
            with st.expander("Not asked, and why"):
                _table(qset["report"]["skipped"])
        return
    set_id = qset["id"]
    answers = {q["id"]: _answer_state(set_id, q) for q in questions}
    done = sum(_is_answered(q, answers[q["id"]]) for q in questions)
    total = len(questions)
    st.markdown(f"**{total} question{'s' if total != 1 else ''}**, most important for the role first. "
                "Answer what you can; anything you skip is not saved and can be asked again.")
    st.progress(done / total, text=f"Answered {done} of {total}")

    with st.container(border=True):
        for q in questions:
            k = f"qs{set_id}_{q['id']}"
            st.markdown(f"**{q['number']}. {q['text']}**")
            if q["kind"] == "skill":
                if q.get("example"):
                    st.caption(f"For example: {q['example']}. · For: {q['requirement']}")
                else:
                    st.caption(f"For: {q['requirement']}")
                level = st.pills("Level", qs.LEVEL_OPTIONS, key=f"{k}_level")
                if level == qs.LEVEL_A:
                    # Exactly the stored names (edited on the Intake tab), most likely first.
                    options = qs.where_choices(roles, q.get("where_order") or q.get("where_options", []))
                    if st.session_state.get(f"{k}_where"):
                        st.session_state[f"{k}_where"] = [w for w in st.session_state[f"{k}_where"] if w in options]
                    where = st.pills("Where (pick all that apply)", options, selection_mode="multi",
                                     key=f"{k}_where")
                    if qs.WHERE_ELSE in (where or []):
                        st.text_input("Somewhere else", key=f"{k}_where_other", placeholder="Where?")
                    what = st.pills("What (pick all that apply)", q["what_options"], selection_mode="multi",
                                    key=f"{k}_what")
                    if qs.WHAT_ELSE in (what or []):
                        st.text_input("Something else", key=f"{k}_what_other", placeholder="What did you do?")
                    if not where or not what:
                        st.caption("Without a Where and a What this is saved as **skills list only**.")
            elif q["kind"] == "choice":
                st.caption(f"For: {q['requirement']}")
                st.pills("Answer", q["choices"], key=f"{k}_choice", label_visibility="collapsed")
            else:
                st.text_input("Answer", key=f"{k}_text", label_visibility="collapsed",
                              placeholder="One line")
            st.write("")

        if st.button(f"Save my answers ({done} of {total})", type="primary", key=f"submit_{set_id}"):
            out = _status_call("Saving your answers, re-checking the match and writing your sentences", provider,
                               lambda: intake.submit_answers(ws, set_id, answers, provider=provider))
            if out:
                st.rerun()


LEVEL_NAMES = {"hands_on": "Hands-on", "studied_only": "Studied only", "will_learn": "Will learn", "no_skills": "No"}


def render_outcome(qset: dict) -> None:
    o = qset["outcome"]
    st.success(f"Answers saved {qset['submitted_at']}: {len(o['saved'])} saved, "
               f"{len(o['skipped_skills'])} skill question(s) skipped, {len(o['not_given'])} left as not given yet.")
    rows = []
    for item in o["saved"]:
        if "level" in item:
            detail = "skills list only" if item.get("skills_list_only") else \
                "; ".join(x for x in (", ".join(item["where"]), ", ".join(item["what"])) if x)
            moved = f" (moved from {', '.join(LEVEL_NAMES[t] for t in item['removed_from'])})" \
                if item["removed_from"] else ""
            rows.append({"answer": item["skill"], "saved as": LEVEL_NAMES[item["level"]] + moved,
                         "details": detail, "change": item["action"]})
        else:
            rows.append({"answer": item["topic"], "saved as": "Other answers", "details": item["answer"],
                         "change": item["action"]})
    _table(rows)
    if o["skipped_skills"]:
        st.caption("Skipped, treated as **No for this job only** and not saved, so they can be asked again: "
                   + ", ".join(o["skipped_skills"]))
    if o["not_given"]:
        st.caption("Added to not given yet: " + ", ".join(o["not_given"]))

    st.markdown("### What changed in the match")
    ch = o["changes"]
    st.markdown("**Moved to strong**")
    _table([{"requirement": c["requirement"], "was": c["from"] or "—"} for c in ch["moved_to_strong"]])
    st.markdown("**Still gaps**")
    _table([{"requirement": c["requirement"], "now": RATING_LABEL.get(c["rating"], c["rating"]),
             "was": RATING_LABEL.get(c["was"], c["was"] or "—")} for c in ch["still_gaps"]])
    if ch.get("other_answered"):
        st.markdown("**Hidden requirements you answered** (not in the requirements table)")
        _table([{"requirement": c["requirement"], "skill": c["skill"],
                 "your answer": LEVEL_NAMES[c["level"]] + (" (skills list only)" if c["skills_list_only"] else "")}
                for c in ch["other_answered"]])

    sentences = o["sentences"]
    if sentences["kept"] or sentences["dropped"] or o.get("sentence_error"):
        st.markdown("### Sentences you can use")
        st.caption("Built only from your resume and saved answers, and checked in code. "
                   "Any sentence that used something else was dropped.")
        for s_ in sentences["kept"]:
            kind = "Interview" if s_["kind"] == "interview" else "Cover letter"
            st.markdown(f"- **{s_['skill']}** ({kind}): {s_['sentence']}")
        if o.get("sentence_error"):
            st.warning(f"Sentences could not be written: {o['sentence_error']}")
        if sentences["dropped"]:
            with st.expander(f"Dropped sentences ({len(sentences['dropped'])})"):
                _table([{"skill": d["skill"], "sentence": d["sentence"], "why": "; ".join(d["problems"])}
                        for d in sentences["dropped"]])


def _table(rows: list[dict]) -> None:
    if rows:
        st.dataframe(rows, hide_index=True, width="stretch")
    else:
        st.markdown("_none_")


def render_analysis(analysis: dict, job: dict) -> None:
    r, checks = analysis["result"], analysis["checks"]
    st.caption(f"Analysis #{analysis['id']} · {analysis['created_at']} · {analysis['provider']}"
               + (f" · {analysis['model']}" if analysis["model"] else ""))

    flagged = len(checks.get("quotes_unverified", [])) + len(checks.get("blocked_ratings", []))
    if flagged:
        st.warning(f"Code checks changed {flagged} row(s): see the notes column in the requirements table.")

    st.markdown("### a. Stated requirements")
    st.caption("Source: job post")
    st.markdown("\n".join(f"{i}. {x}" for i, x in enumerate(r["stated_requirements"]["top"], 1)))
    if r["stated_requirements"]["remaining"]:
        st.markdown(f"**Also listed:** {r['stated_requirements']['remaining']}")

    st.markdown("### b. Bonus items")
    st.caption("Source: job post")
    _bullets(r["bonus_items"])

    st.markdown("### c. Hidden requirements")
    st.caption("Inferences, not stated in the post. Each shows the line that implies it.")
    _table([{"requirement (inference)": h["requirement"], "implied by (job post)": h["implied_by"],
             "line found in post": "yes" if h.get("line_found") else "no"} for h in r["hidden_requirements"]])

    st.markdown("### d. Day to day")
    st.caption("Source: job post")
    _bullets(r["day_to_day"])

    st.markdown("### e. The team")
    st.caption("Each fact is labelled with where it came from: job post, website, or not stated.")
    names = {"reports_to": "Reports to", "works_with": "Works with", "size": "Team size", "tools": "Tools"}
    _table([{"": names[k], "value": v["value"], "source": v["source"]} for k, v in r["team"].items()])

    st.markdown("### f. Culture")
    _table([{"point": c["point"], "source": c["source"], "evidence": c["evidence"],
             "evidence found": "yes" if c.get("evidence_found") else "no"} for c in r["culture"]])

    st.markdown("### g. Requirements vs. your resume")
    _table([{
        "requirement": row["requirement"],
        "support": row.get("resume_quote") or row.get("saved_answer") or "",
        "support source": SUPPORT_LABEL.get(row.get("support_source", "none"), row.get("support_source")),
        "rating": RATING_LABEL.get(row["rating"], row["rating"]),
        "notes": row.get("note", ""),
    } for row in r["requirements_table"]])

    st.markdown("### h. Five strongest overlaps")
    st.markdown("\n".join(f"{i}. {x}" for i, x in enumerate(r["top_overlaps"], 1)) or "_none_")

    st.markdown("### i. Gaps and what transfers")
    _table([{"requirement": g["requirement"], "rating": RATING_LABEL.get(g.get("rating", ""), g.get("rating", "")),
             "closest thing you have done": g["closest_experience"], "how it transfers": g["how_it_transfers"]}
            for g in r["gaps"]])

    with st.expander("Check results (run in code, not by the model)"):
        st.json(checks)
    with st.expander("Job post text"):
        st.text(job["text"])


# ------------------------------------------------------------------ profile
def _bullets(items: list[str]) -> None:
    st.markdown("\n".join(f"- {i}" for i in items) if items else "_none_")


def profile_tab(ws: Workspace) -> None:
    st.subheader("Import prompt")
    st.caption("Upload your resume prompt file (plain text). Importing replaces the current profile.")
    upload = st.file_uploader("Import prompt", type=["txt"], key=f"prompt_up_{ws.name}")
    if upload is not None and st.button("Replace profile with this file", type="primary"):
        parsed = intake.import_prompt(ws, upload.name, intake.decode_prompt(upload.getvalue()))
        c = parsed.counts()
        flash(
            f"Imported {upload.name}: {c['hands_on']} hands-on, {c['studied_only']} studied only, "
            f"{c['will_learn']} will learn."
            + (" Warnings: " + " ".join(parsed.warnings) if parsed.warnings else ""),
            "warning" if parsed.warnings else "success",
        )
        st.rerun()

    store = ProfileStore(ws.db_path)
    last = store.last_import()
    st.divider()
    if last is None:
        st.info("No prompt imported yet. Upload one above, or use **Load sample data** in the sidebar.")
        return

    meta = store.meta()
    st.caption(
        f"Imported from {last['source_name']} at {last['imported_at']}"
        + (f" · template last updated {meta['template_last_updated']}" if "template_last_updated" in meta else "")
    )
    counts = store.counts()
    cols = st.columns(4)
    cols[0].metric("Hands-on", counts["hands_on"])
    cols[1].metric("Studied only", counts["studied_only"])
    cols[2].metric("Will learn", counts["will_learn"])
    cols[3].metric("No", counts["no_skills"])

    st.markdown("### Hands-on")
    st.caption("Only these can appear on a resume, and only with the where and what given here.")
    rows = store.hands_on()
    if rows:
        st.dataframe(
            [{"skill": r["skill"], "where": r["where_used"] or "— not given yet",
              "what": r["what_did"] or "— not given yet",
              "use": "skills list only" if store.is_skills_list_only(r) else "bullets and skills list"}
             for r in rows],
            hide_index=True, width="stretch",
        )
    else:
        st.markdown("_none_")

    left, right = st.columns(2)
    with left:
        st.markdown("### Studied only")
        st.caption("Never written into a resume.")
        _bullets(store.studied_only())
        st.markdown("### Will learn")
        st.caption("Never written into a resume.")
        _bullets(store.will_learn())
        st.markdown("### No")
        st.caption("Never written into a resume.")
        _bullets(store.no_skills())
    with right:
        st.markdown("### Notes on past teams")
        _bullets([f"**{n['workplace']}**: {n['note']}" if n["workplace"] else n["note"] for n in store.team_notes()])
        st.markdown("### Other answers")
        _bullets([f"**{a['topic']}**: {a['answer']}" if a["topic"] else a["answer"] for a in store.other_answers()])
        st.markdown("### Not given yet")
        _bullets([n["item"] for n in store.not_given_yet()])

    st.markdown("### Export prompt file")
    st.caption("Writes your current lists, answers, rules and steps back out in the same text format as the "
               "file you import, so you can keep a backup.")
    key = f"export_{ws.name}"
    if st.button("Export prompt file", key=f"{key}_btn"):
        st.session_state[key] = intake.export_prompt_text(ws)
    if st.session_state.get(key):
        st.download_button("Download resume_prompt_export.txt", st.session_state[key],
                           file_name=f"resume_prompt_export_{ws.name}.txt", mime="text/plain")
        with st.expander("Preview"):
            st.text(st.session_state[key])

    st.markdown("### Rules and steps")
    st.caption("Stored for Cassidy and Max to follow in later stages.")
    for name, body in store.sections().items():
        with st.expander(name):
            st.text(body)


# ------------------------------------------------------------------ jobs
def _open_in(ws_name: str, job_id: int, tab: str, draft_id: int | None = None) -> None:
    """Callback: preselect the job (and draft) in another tab."""
    if tab == "Cassidy":
        st.session_state[f"cassidy_pick_{ws_name}"] = job_id
        st.session_state[f"cassidy_job_{ws_name}"] = job_id
    else:
        st.session_state[f"max_job_{ws_name}"] = job_id
        if draft_id is not None:
            st.session_state[f"max_draft_{ws_name}_{job_id}"] = draft_id
    flash(f"Job #{job_id} is selected. Open the {tab} tab.", "info")


def _delete_job(ws: Workspace, job_id: int) -> None:
    from src.common.job_overview import delete_job

    out = delete_job(ws, job_id)
    for k in [k for k in st.session_state if str(k).endswith(f"_{job_id}") or k in
              (f"cassidy_pick_{ws.name}", f"cassidy_job_{ws.name}", f"max_job_{ws.name}")]:
        st.session_state.pop(k, None)
    flash(f"Job #{job_id} deleted with {out['analyses']} analyses, {out['max_drafts']} drafts and "
          f"{out['files']} files. Your profile was not changed.")


def jobs_tab(ws: Workspace) -> None:
    from src.common.job_overview import overview

    st.subheader("Jobs")
    rows = overview(ws)
    if not rows:
        st.info("No jobs yet. Read a job post on the Intake tab.")
        return
    _table([{"#": r["id"], "company": r["company"], "role": r["role"], "date": r["date"], "status": r["status"]}
            for r in rows])
    for r in rows:
        with st.expander(f"#{r['id']} · {r['role'] or 'untitled'} · {r['company'] or '—'} · {r['status']}"):
            c = st.columns(3)
            c[0].button("Open analysis", key=f"jobs_an_{r['id']}", disabled=r["analysis_id"] is None,
                        on_click=_open_in, args=(ws.name, r["id"], "Cassidy"))
            c[1].button("Open latest draft", key=f"jobs_dr_{r['id']}", disabled=not r["draft_ids"],
                        on_click=_open_in, args=(ws.name, r["id"], "Max", r["draft_ids"][0] if r["draft_ids"] else None))
            if r["final"]:
                st.caption(f"Finalized {r['final']['finalized_at']} · {r['final']['file_name']}")
            if r["files"]:
                st.markdown("**Final files**")
                for i, f in enumerate(r["files"]):
                    st.download_button(f.name, f.read_bytes(), file_name=f.name, key=f"jobs_file_{r['id']}_{i}")
            st.markdown("**Delete this job**")
            sure = st.checkbox("Delete the job, its analyses, questions, drafts and final files (your profile "
                               "lists and answers stay)", key=f"jobs_sure_{r['id']}")
            st.button("Delete job", key=f"jobs_del_{r['id']}", disabled=not sure, on_click=_delete_job,
                      args=(ws, r["id"]))


# ------------------------------------------------------------------ main
def main() -> None:
    if "workspace_next" in st.session_state:  # set before the radio is drawn
        st.session_state["workspace"] = st.session_state.pop("workspace_next")
    ws = sidebar()
    st.title("Resume Agent")
    st.caption(f"Workspace: {'Sample data (invented)' if ws.name == 'sample' else 'My data'}")
    show_flash()

    intake_t, cassidy_t, max_t, jobs_t, profile_t = st.tabs(["Intake", "Cassidy", "Max", "Jobs", "Profile"])
    with intake_t:
        intake_tab(ws)
    with cassidy_t:
        cassidy_tab(ws)
    with max_t:
        max_tab(ws)
    with jobs_t:
        jobs_tab(ws)
    with profile_t:
        profile_tab(ws)


main()
