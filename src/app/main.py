"""Streamlit shell: Intake, Cassidy, Max, Profile.

Run with:  streamlit run src/app/main.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st  # noqa: E402

from src.cassidy.analyze import AnalysisError  # noqa: E402
from src.common import intake, llm  # noqa: E402
from src.common.jobs import JobStore  # noqa: E402
from src.common.audit import AuditLog  # noqa: E402
from src.common.paths import Workspace, my_workspace, sample_workspace  # noqa: E402
from src.common.profile import ProfileStore  # noqa: E402
from src.common.resume_text import SUPPORTED_EXTENSIONS, ExtractionError  # noqa: E402
from src.common.resumes import ResumeStore  # noqa: E402

WORKSPACES = {"My data": my_workspace, "Sample data": sample_workspace}

st.set_page_config(page_title="Resume Agent", layout="wide")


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
              "what": r["what_did"] or "— not given yet"} for r in rows],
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

    st.markdown("### Rules and steps")
    st.caption("Stored for Cassidy and Max to follow in later stages.")
    for name, body in store.sections().items():
        with st.expander(name):
            st.text(body)


# ------------------------------------------------------------------ main
def main() -> None:
    if "workspace_next" in st.session_state:  # set before the radio is drawn
        st.session_state["workspace"] = st.session_state.pop("workspace_next")
    ws = sidebar()
    st.title("Resume Agent")
    st.caption(f"Workspace: {'Sample data (invented)' if ws.name == 'sample' else 'My data'}")
    show_flash()

    intake_t, cassidy_t, max_t, profile_t = st.tabs(["Intake", "Cassidy", "Max", "Profile"])
    with intake_t:
        intake_tab(ws)
    with cassidy_t:
        cassidy_tab(ws)
    with max_t:
        st.subheader("Max, resume editor")
        st.info("Coming in a later stage.")
    with profile_t:
        profile_tab(ws)


main()
