"""The Max tab: suggestions as cards, the working-resume preview, Blocked,
Removed, Numbers Max would like and keyword coverage.

Nothing here decides what reaches the resume: every button calls
src/max/drafts.py, which re-runs the fact gate and logs the decision.
"""
from __future__ import annotations

import difflib
import html
import re

import streamlit as st

from src.cassidy.analyze import AnalysisError
from src.common import llm
from src.common.jobs import JobStore
from src.common.paths import Workspace
from src.common.resumes import ResumeStore
from src.common import intake
from src.max import drafts as dr
from src.max import export as ex
from src.max import gate

STATUS = {dr.PENDING: "⚪ waiting for you", dr.ACCEPTED: "✅ accepted", dr.EDITED: "✏️ accepted (your edit)",
          dr.REJECTED: "✖️ rejected", dr.RESTORED: "↩️ restored", dr.BLOCKED: "⛔ blocked"}
TYPE = {"rewrite": "Rewrite", "add": "Add", "merge": "Merge", "cut": "Cut", "reorder": "Reorder"}
SECTIONS = {"summary": "Summary", "skills": "Skills", "experience": "Experience", "projects": "Projects"}
COVERAGE = {dr.ON_RESUME: "🟢 on the resume", dr.AVAILABLE: "🟡 available from saved answers, not yet used",
            dr.STUDIED: "⚪ studied only", dr.GAP: "🔴 gap"}

CSS = """
<style>
.max-diff { white-space: pre-wrap; line-height: 1.5; padding: .5rem .6rem; border-radius: .4rem;
            border: 1px solid rgba(128,128,128,.25); min-height: 2.4rem; }
.max-diff del { background: #ffebe9; color: #82071e; text-decoration: line-through; }
.max-diff ins { background: #dafbe1; color: #116329; text-decoration: none; }
.max-diff .none { opacity: .6; font-style: italic; }
.max-preview { white-space: pre-wrap; font-size: .9rem; line-height: 1.45; padding: .8rem;
               border: 1px solid rgba(128,128,128,.3); border-radius: .5rem; }
.max-preview mark { background: #dafbe1; color: #116329; }
</style>
"""


def _flash(message: str, kind: str = "success") -> None:
    st.session_state["flash"] = (kind, message)


def _run(message: str, provider: str, fn):
    if provider == llm.CLAUDE_CLI:
        message += " via `claude -p`. This can take a minute or two"
    with st.status(message + "...", expanded=True) as status:
        try:
            result = fn()
        except (AnalysisError, llm.LLMError, ValueError, dr.DraftError) as exc:
            status.update(label="Something went wrong", state="error")
            st.error(str(exc))
            if getattr(exc, "raw", ""):
                with st.expander("Model reply"):
                    st.text(exc.raw[:20000])
            return None
        status.update(label="Done", state="complete", expanded=False)
    return result


def diff_html(old: str, new: str) -> tuple[str, str]:
    """Word-level diff: removed words struck through on the left, added words marked on the right."""
    a, b = re.findall(r"\S+|\s+", old), re.findall(r"\S+|\s+", new)
    left, right = [], []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        x, y = html.escape("".join(a[i1:i2])), html.escape("".join(b[j1:j2]))
        if op == "equal":
            left.append(x)
            right.append(y)
        else:
            if x.strip():
                left.append(f"<del>{x}</del>")
            elif x:
                left.append(x)
            if y.strip():
                right.append(f"<ins>{y}</ins>")
            elif y:
                right.append(y)
    return "".join(left), "".join(right)


def preview_html(original: str, working: str) -> str:
    """The working resume with new or changed lines marked."""
    a, b = original.split("\n"), working.split("\n")
    out = []
    for op, _, _, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        for line in b[j1:j2]:
            esc = html.escape(line)
            out.append(f"<mark>{esc}</mark>" if op in ("replace", "insert") and line.strip() else esc)
    return f'<div class="max-preview">{"<br>".join(out) if out else ""}</div>'


def _box(inner: str) -> str:
    return f'<div class="max-diff">{inner or "<span class=none>(nothing)</span>"}</div>'


# ------------------------------------------------------------------ cards
def _sides(sug: dict) -> tuple[str, str]:
    """(original, proposed) as HTML."""
    new = sug["final_text"] if sug.get("final_text") is not None else sug["proposed"]
    targets = [t["text"] for t in sug["targets"]]
    if sug["type"] == "add":
        where = "the skills list" if sug["section"] == "skills" else (sug["entry_name"] or "?")
        _, right = diff_html("", new)
        return f"<span class=none>(new line under {html.escape(where)})</span>", right
    if sug["type"] == "cut":
        return f"<del>{html.escape(targets[0] if targets else '')}</del>", \
            "<span class=none>(removed)</span>"
    if sug["type"] == "reorder":
        listed = "<br>".join(f"{i}. {html.escape(t)}" for i, t in enumerate(targets, 1))
        return "<span class=none>(current order)</span>", f"Put first, in this order:<br>{listed}"
    old = "\n".join(targets)
    return diff_html(old, new)


def _evidence(sug: dict) -> str:
    ev = sug.get("evidence") or {}
    if ev.get("source") == "resume":
        return f"Resume: “{ev.get('text', '')}”"
    parts = [p for p in (ev.get("skill"), ev.get("where"), ev.get("what")) if p]
    return "Saved answer: " + (" · ".join(parts) if parts else ev.get("text", ""))


def card(ses: dr.Session, sug: dict) -> None:
    did, sid = ses.draft["id"], sug["id"]
    key = f"max{did}_{sid}"
    with st.container(border=True):
        where = SECTIONS.get(sug["section"], sug["section"]) + (f" · {sug['entry_name']}" if sug["entry_name"] else "")
        st.markdown(f"**{TYPE[sug['type']]}** · {where} &nbsp;&nbsp; {STATUS[sug['status']]}")
        left, right = _sides(sug)
        c1, c2 = st.columns(2)
        c1.caption("Original")
        c1.markdown(_box(left), unsafe_allow_html=True)
        c2.caption("Proposed" if sug["status"] != dr.EDITED else "Your version")
        c2.markdown(_box(right), unsafe_allow_html=True)
        st.markdown(f"**Supports:** {sug['requirement'] or '—'}  \n**Evidence:** {_evidence(sug)}  \n"
                    f"**Why:** {sug['reason'] or '—'}")
        if sug["weaker_than_keyword"]:
            st.info(f"Weaker than the job's wording: {sug['weaker_than_keyword']}")
        if sug["number_wanted"]:
            st.caption(f"🔢 Max would like a number: {sug['number_wanted']} (see **Numbers Max would like**)")
        for w in sug["gate"].get("warnings", []):
            st.caption(f"⚠️ {w}")
        if sug["status"] == dr.BLOCKED:
            st.error("Blocked by the fact gate:\n" + "\n".join(f"- {r}" for r in sug["gate"]["reasons"]))
        attempt = sug.get("edit_attempt")
        if attempt:
            st.warning(f"Your version was not used: “{attempt['text']}”\n"
                       + "\n".join(f"- {r}" for r in attempt["reasons"]))

        b = st.columns(4)
        if sug["status"] in (dr.PENDING, dr.RESTORED) and b[0].button("Accept", key=f"{key}_ok", type="primary"):
            res = ses.accept(sid)
            _flash("Accepted." if res["ok"] else "Not applied: the fact gate blocked it on the current draft.",
                   "success" if res["ok"] else "error")
            st.rerun()
        if sug["type"] in gate.TEXT_TYPES and sug["status"] != dr.REJECTED \
                and b[1].button("Edit", key=f"{key}_edit"):
            st.session_state[f"{key}_editing"] = not st.session_state.get(f"{key}_editing", False)
            st.rerun()
        if sug["status"] in (dr.PENDING, dr.RESTORED, dr.BLOCKED) and b[2].button("Reject", key=f"{key}_no"):
            ses.reject(sid)
            st.rerun()
        if sug["status"] in (dr.ACCEPTED, dr.EDITED, dr.REJECTED) and b[3].button("Undo", key=f"{key}_undo",
                                                                                   help="Back to waiting for you."):
            ses.undo(sid)
            st.rerun()
        if st.session_state.get(f"{key}_editing"):
            current = sug.get("final_text") or (attempt or {}).get("text") or sug["proposed"]
            text = st.text_area("Your version", current, key=f"{key}_text", height=80)
            if st.button("Check with the fact gate and use my version", key=f"{key}_save"):
                res = ses.edit(sid, text)
                if res["ok"]:
                    st.session_state[f"{key}_editing"] = False
                    _flash("Your version passed the fact gate and is in the draft.")
                else:
                    _flash("Your version did not pass the fact gate; see the reasons on the card.", "error")
                st.rerun()


# ------------------------------------------------------------------ tab
def max_tab(ws: Workspace) -> None:
    st.markdown(CSS, unsafe_allow_html=True)
    st.subheader("Max, resume editor")
    st.caption("Max suggests; you decide. Every line is checked by the fact gate before it is shown and again "
               "before it is applied. Your imported resume is never changed: the working resume below is your "
               "original plus the edits you accept.")
    jobs = JobStore(ws.db_path).list(confirmed_only=True)
    if not jobs:
        st.info("No confirmed job yet. Read a job post on the Intake tab first.")
        return
    resume = ResumeStore(ws.db_path, ws.resumes_dir).active()
    if resume is None:
        st.info("No active resume. Import one on the Intake tab.")
        return

    ids = [j["id"] for j in jobs]
    labels = {j["id"]: f"#{j['id']} · {j['title'] or 'untitled'}" + (f" · {j['company']}" if j["company"] else "")
              for j in jobs}
    default = st.session_state.get(f"cassidy_job_{ws.name}")
    c1, c2 = st.columns([3, 1])
    job_id = c1.selectbox("Job", ids, index=ids.index(default) if default in ids else 0, format_func=labels.get,
                          key=f"max_job_{ws.name}")
    providers = llm.available_providers()
    current = llm.get_provider()
    provider = c2.selectbox("Provider", providers, index=providers.index(current) if current in providers else 0,
                            key="max_provider")
    analysis = JobStore(ws.db_path).latest_analysis(job_id, resume["id"])
    if analysis is None:
        st.info("Run Cassidy's analysis for this job first (Cassidy tab).")
        return

    store = dr.DraftStore(ws.db_path)
    drafts = store.for_job(job_id)
    d1, d2 = st.columns([3, 1])
    draft_id = None
    if drafts:
        dlabels = {d["id"]: f"Draft #{d['id']} · {d['created_at']} · resume #{d['resume_id']} · "
                            f"{sum(s['status'] in dr.APPLIED for s in d['data']['suggestions'])} applied"
                   for d in drafts}
        pick = st.session_state.get(f"max_draft_next_{ws.name}")
        dids = list(dlabels)
        if pick in dids:
            st.session_state[f"max_draft_{ws.name}_{job_id}"] = pick
            st.session_state.pop(f"max_draft_next_{ws.name}")
        draft_id = d1.selectbox("Draft", dids, format_func=dlabels.get, key=f"max_draft_{ws.name}_{job_id}")
    d2.write("")
    if d2.button("Get new suggestions" if drafts else "Get suggestions from Max", type="primary",
                 key=f"max_new_{job_id}"):
        made = _run("Max is reading your resume, Cassidy's analysis and your saved answers", provider,
                    lambda: dr.create_draft(ws, job_id, provider=provider))
        if made:
            st.session_state[f"max_draft_next_{ws.name}"] = made["id"]
            st.rerun()
    if draft_id is None:
        st.info("No draft for this job yet. Click **Get suggestions from Max**.")
        return

    try:
        ses = dr.open_session(ws, draft_id)
    except dr.DraftError as exc:
        st.error(str(exc))
        return
    if ses.draft["resume_id"] != resume["id"]:
        st.warning(f"This draft was made from resume #{ses.draft['resume_id']}, not the active resume "
                   f"#{resume['id']}. Get new suggestions to work on the active one.")
    working, conflicts = ses.working()
    sugs = ses.suggestions
    shown = [s for s in sugs if s["status"] != dr.BLOCKED]
    blocked = [s for s in sugs if s["status"] == dr.BLOCKED]
    passed = [s for s in sugs if s["status"] == dr.PENDING and s["gate"]["ok"]]

    m = st.columns(5)
    m[0].metric("Suggestions", len(sugs))
    m[1].metric("Waiting", sum(s["status"] in (dr.PENDING, dr.RESTORED) for s in sugs))
    m[2].metric("Applied", sum(s["status"] in dr.APPLIED for s in sugs))
    m[3].metric("Rejected", sum(s["status"] == dr.REJECTED for s in sugs))
    m[4].metric("Blocked", len(blocked))
    for c in conflicts:
        st.warning(f"Suggestion {c['suggestion']} is no longer applied: {c['reason']}")

    a1, a2, a3 = st.columns([1.3, 1.3, 3])
    if a1.button(f"Accept all that passed ({len(passed)})", disabled=not passed, key=f"max_all_{draft_id}"):
        out = ses.accept_all()
        _flash(f"Accepted {len(out['accepted'])}." + (f" Blocked on the current draft: {', '.join(out['refused'])}."
                                                       if out["refused"] else ""))
        st.rerun()
    if a2.button("Re-check with my profile", key=f"max_recheck_{draft_id}",
                 help="Run the fact gate again on waiting and blocked suggestions, e.g. after saving a number."):
        out = ses.recheck()
        _flash(f"Re-checked. {len(out['moved'])} suggestion(s) changed status.")
        st.rerun()
    sections = a3.multiselect("Show sections", list(SECTIONS), default=list(SECTIONS), format_func=SECTIONS.get,
                              key=f"max_filter_{draft_id}")

    left, right = st.columns([3, 2], gap="large")
    with left:
        st.markdown("### Suggestions")
        visible = [s for s in shown if s["section"] in sections]
        if not visible:
            st.markdown("_none in the selected sections_")
        for sug in visible:
            card(ses, sug)

        st.markdown(f"### Blocked ({len(blocked)})")
        st.caption("Suggestions that failed the fact gate. They cannot be accepted as they are; you can edit one "
                   "and the gate checks your version.")
        vb = [s for s in blocked if s["section"] in sections]
        if not vb:
            st.markdown("_none_")
        for sug in vb:
            card(ses, sug)

        st.markdown("### Removed")
        st.caption("Everything cut or merged away in this draft. Restore brings it back.")
        removed = ses.removed()
        if not removed:
            st.markdown("_none_")
        for i, r in enumerate(removed):
            r1, r2 = st.columns([5, 1])
            r1.markdown(f"~~{r['line']}~~  \n<small>{SECTIONS.get(r['section'], r['section'])}"
                        f"{' · ' + r['entry'] if r['entry'] else ''} · {html.escape(r['why'])}</small>",
                        unsafe_allow_html=True)
            if r2.button("Restore", key=f"max{draft_id}_restore_{r['suggestion']}_{i}"):
                ses.restore(r["suggestion"])
                st.rerun()

        st.markdown("### Numbers Max would like")
        st.caption("Bullets that would be stronger with a figure Max does not have. A number you save goes to your "
                   "profile (other answers), so the fact gate allows it; then edit the suggestion to use it.")
        wanted = ses.numbers_wanted()
        if not wanted:
            st.markdown("_none_")
        for w in wanted:
            with st.container(border=True):
                st.markdown(f"**{w['line']}**  \n{w['question']}")
                n1, n2 = st.columns([4, 1])
                val = n1.text_input("Your number", w["value"], key=f"max{draft_id}_num_{w['suggestion']}",
                                    label_visibility="collapsed", placeholder="e.g. about 20 per week")
                if n2.button("Save", key=f"max{draft_id}_numsave_{w['suggestion']}"):
                    try:
                        ses.save_figure(w["suggestion"], val)
                        _flash("Saved to your profile. Edit the suggestion to use it.")
                    except dr.DraftError as exc:
                        _flash(str(exc), "error")
                    st.rerun()

        st.markdown("### Keyword coverage")
        st.caption("The job post's key terms. A term counts as on the resume only when the fact gate allows it "
                   "there.")
        cov = ses.coverage()
        if cov:
            st.dataframe([{"term": r["term"], "status": COVERAGE[r["status"]], "detail": r["detail"]} for r in cov],
                         hide_index=True, width="stretch")
        else:
            st.markdown("_no key terms_")

    with right:
        st.markdown("### Working resume")
        st.caption("Your original plus accepted edits. Changed and new lines are highlighted.")
        st.markdown(preview_html(ses.resume["text"], working.render()), unsafe_allow_html=True)

    st.divider()
    finish_section(ws, ses, working.render())



# ------------------------------------------------------------------ finish
def _pages(pdf: bytes) -> list:
    """PNG previews of each page (pypdfium2); empty if it is not installed."""
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return []
    doc = pdfium.PdfDocument(pdf)
    return [doc[i].render(scale=1.4).to_pil() for i in range(len(doc))]


def _finalize(ws: Workspace, result: ex.ExportResult) -> None:
    try:
        out = ex.finalize(ws, result)
    except dr.DraftError as exc:
        _flash(str(exc), "error")
        return
    _flash(f"Job finalized. Your profile's last-updated note is now: {out['note']}")


def finish_section(ws: Workspace, ses: dr.Session, working_text: str) -> None:
    draft_id, job = ses.draft["id"], ses.job
    st.markdown("## Finish")
    st.caption("Builds the PDF from the working resume above (one column, Helvetica, US Letter) and runs the final "
               "checks in code. The download appears only when every check passes.")
    leave = st.checkbox("Leave the company out of the file name", key=f"max_leave_{draft_id}")
    key = f"max_final_{draft_id}_{leave}"
    if st.button("Build final PDF", type="primary", key=f"max_build_{draft_id}"):
        with st.spinner("Building the PDF and checking it..."):
            try:
                st.session_state[key] = (ex.build(ws, draft_id, leave_company_out=leave), working_text)
            except dr.DraftError as exc:
                st.error(str(exc))
    stored = st.session_state.get(key)
    if not stored:
        return
    result, built_from = stored
    if built_from != working_text:
        st.warning("The working resume changed since this PDF was built. Build it again.")
        return

    st.markdown("**Checks**")
    for c in result.checks:
        st.markdown(f"{'✅' if c['ok'] else '❌'} **{c['check']}**: {c['detail']}")
    loc = f"Header location: {result.location} (from your saved answers)" if result.location else \
        "Header location: none saved, so the resume's own contact line is used"
    if result.final.replaced_location:
        loc += f", replacing “{result.final.replaced_location}”"
    st.caption(f"{loc}. Font {result.font_pt:g} pt, {result.pages} page(s), target {result.target['text']}.")

    if not result.fits:
        st.error(f"The resume does not fit {result.target['text']}, even at the {ex.FLOOR_PT:g} pt floor. Nothing "
                 "was cut. Go back to the suggestions above (or get new ones) and cut or merge lines; these "
                 "sections are the longest:")
        st.dataframe(result.longest, hide_index=True, width="stretch")
    if result.ok:
        st.success(f"All checks passed. File: {result.file_name}")
        stem = result.file_name[:-4]
        d1, d2, d3 = st.columns(3)
        d1.download_button("Download PDF", result.pdf, file_name=result.file_name, mime="application/pdf",
                           type="primary", key=f"max_dl_pdf_{draft_id}", on_click=_finalize, args=(ws, result))
        d2.download_button("Download plain text", result.text, file_name=f"{stem}.txt", mime="text/plain",
                           key=f"max_dl_txt_{draft_id}")
        d3.download_button("Download DOCX", ex.to_docx(result.final), file_name=f"{stem}.docx",
                           mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                           key=f"max_dl_docx_{draft_id}")
        st.caption(f"Saved under exports/{job['id']}/. Downloading the PDF marks this job as finalized.")
    else:
        failed = [c["check"] for c in result.checks if not c["ok"]]
        st.error("Download blocked: " + "; ".join(failed) + ".")

    pages = _pages(result.pdf)
    if pages:
        st.markdown("**Preview**")
        cols = st.columns(min(len(pages), 2))
        for i, img in enumerate(pages):
            cols[i % len(cols)].image(img, caption=f"Page {i + 1} of {len(pages)}", width="stretch")

    st.markdown("**Job summary**")
    st.caption("Role breakdown, requirements after your answers, the Removed list, keyword coverage, and the "
               "interview and cover-letter sentences, on one page of text.")
    skey = f"max_summary_{draft_id}"
    if st.button("Prepare job summary", key=f"{skey}_btn"):
        st.session_state[skey] = ex.save_job_summary(ws, draft_id)[0]
    if st.session_state.get(skey):
        st.download_button("Download job summary", st.session_state[skey], file_name="job_summary.txt",
                           mime="text/plain", key=f"{skey}_dl")

    final = ex.FinalStore(ws.db_path).get(job["id"])
    if final:
        st.success(f"This job was finalized on {final['finalized_at']} ({final['file_name']}).")
        st.caption("Back up your profile with this job's answers. Your lists were not reset; only the job-specific "
                   "inputs belong to this job.")
        pkey = f"max_prompt_{ws.name}"
        if st.button("Prepare prompt file backup", key=f"{pkey}_btn_{draft_id}"):
            st.session_state[pkey] = intake.export_prompt_text(ws)
        if st.session_state.get(pkey):
            st.download_button("Download prompt file", st.session_state[pkey],
                               file_name=f"resume_prompt_export_{ws.name}.txt", mime="text/plain",
                               key=f"{pkey}_dl_{draft_id}")
