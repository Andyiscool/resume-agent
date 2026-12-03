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

from src.common import intake, llm  # noqa: E402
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
        if st.button("Load sample data", use_container_width=True):
            intake.load_sample(sample_workspace())
            st.session_state["workspace_next"] = "Sample data"
            flash("Sample data loaded into the Sample data workspace.")
            st.rerun()

        st.divider()
        try:
            provider = llm.get_provider()
            key_state = "key set" if llm.has_key(provider) else "no key in .env"
            st.caption(f"LLM: **{provider}** · {llm.get_model(provider)} · {key_state}")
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
        use_container_width=True,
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
            hide_index=True, use_container_width=True,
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
        st.subheader("Cassidy, career advisor")
        st.info("Coming in a later stage.")
    with max_t:
        st.subheader("Max, resume editor")
        st.info("Coming in a later stage.")
    with profile_t:
        profile_tab(ws)


main()
