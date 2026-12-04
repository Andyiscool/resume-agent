# resume-agent

A single-user Streamlit site that reviews a resume you wrote against a job post. Two agents do the work:

- **Cassidy, career advisor.** Reads the job post, breaks down the role, matches it to your resume, finds the gaps, and asks you every question she has in one form.
- **Max, resume editor.** Suggests line-by-line edits to *your* resume. Each suggestion names the job requirement it supports and the fact it rests on. You accept, edit or reject each one.

> **Status: Stage 5.** The full flow works, from importing your resume to downloading a checked PDF: intake, profile, Cassidy's analysis and "Check with me", Max's suggestions with the fact gate, the final PDF with its checks, and the Jobs list.
>
> **No API key needed:** if [Claude Code](https://claude.com/claude-code) is installed and signed in, the app uses your local `claude -p` command. Groq and Anthropic keys are optional.

## From import to PDF

1. **Profile tab: import your prompt file.** This loads your hands-on, studied-only, will-learn and "no" lists, other answers, notes, rules and steps. From the INPUTS block, "Target length" (or "Target resume length") and "Header location" are kept as saved answers.
2. **Intake tab: import your resume** (PDF, DOCX or TXT) and check the extracted text and the role and project names. **Read the job post** from its URL, or paste it, and click **This is the right job**.
3. **Cassidy tab: Run analysis.** You get the requirements, gaps, team and culture, each checked in code.
4. **Cassidy: Prepare my questions.** Answer the one form; your answers are saved to your profile and the match is re-checked.
5. **Max tab: Get suggestions from Max.** Accept, edit or reject each suggestion; every line passes the fact gate. Watch the working resume, the Removed list and keyword coverage update, and type any numbers Max asks for.
6. **Max tab, Finish: Build final PDF.** The PDF is fitted to your target length and checked four ways: the fact gate on every line, the PDF text against the working resume, the page count and the fonts. The downloads appear only when every check passes: PDF, plain text, DOCX and a one-page job summary.
7. **Download the PDF.** This finalizes the job. It updates your profile's "last updated" note, and you can download a backup of your prompt file with this job's answers.
8. **Jobs tab:** see every job with its status, reopen it, download its final files, or delete it.

An example of the result, made only from the invented sample data: [`sample/sample_resume.pdf`](sample/sample_resume.pdf).

## The fact gate (Stage 4)

Every line Max proposes passes through a deterministic fact gate written in code (`src/max/gate.py`). The model never decides what is true. The gate runs three times:

1. **Before a suggestion is shown.** A suggestion that fails never gets an Accept button. It goes to the **Blocked** list with the reasons.
2. **On your own text when you click Edit.** Your version is checked the same way and used only if it passes.
3. **Just before an edit is applied**, against the working resume as it stands then (other accepted edits included).

What it blocks:

| Check | Rule |
| --- | --- |
| Skills, tools, frameworks | Every one named must be in the active resume or your hands-on list. In a bullet, a hands-on skill may only go under a role or project listed in its **Where**, or one whose resume lines already name it. A known tool that is in your resume but not under that role is blocked too. |
| Never-on-resume lists | Anything on your studied-only, will-learn or "no" list is blocked, including aliases such as "Wireshark" for "Network packet analysis (such as Wireshark or tcpdump)". |
| Skills list only | A hands-on entry saved without a Where or a What may appear in the skills section, never in a bullet or the summary. |
| Numbers, dates, names, titles | Every number, percentage, number word ("three", "dozens"), capitalised name (employer, product, place, month) and job-title word must appear in the active resume or your saved answers. |
| Outcomes | Result words ("improved", "reduced", "saved", "faster"...) must be backed by your resume or answers. |
| Copying | No run of six or more words copied from the job post, unless your resume already says it. |
| New bullets | A bullet built from a hands-on answer may only use what you picked under **What** (plus common verbs and small words). |
| Evidence | A quoted resume line must be in the resume word for word. A saved answer must exist with the Where and What it cites. |
| Structure | Target lines must be quoted exactly and still be in the working resume. Employer, title, date and project-name lines, education, certifications, publications and your contact lines can never be changed or removed. A role keeps at least one bullet, and at least one bullet with a result if it had one. A skills item that a bullet mentions is never dropped. |

Style rules are shown as warnings, not blocks: past tense (present for a current role), about two lines at most, and no filler adjectives.

Protected lines are also refused one level down: the resume structure (`src/max/resume_doc.py`) raises an error on any edit to them, and the draft check fails if a protected line ever changes.

## The rule: no unconfirmed claim reaches the resume

The tool is built around one rule: **nothing goes on your resume unless you have confirmed it.**

- Max never changes the resume without your approval, edit by edit, and your imported resume is never modified.
- Max never adds a skill, employer, date, tool or number you have not confirmed: the fact gate above checks every line in code.
- Your profile sorts every skill into **hands-on** (where you used it and what you did), **studied only**, **will learn** or **no**. Only hands-on skills can reach a resume. Studied-only, will-learn and "no" skills never do.
- Anything you have not answered yet is tracked as **not given yet** rather than guessed.
- Every import, every agent call, every answer you save, every suggestion, every gate result and every decision is written to an append-only audit log.

## What works so far

| Tab | What it does |
| --- | --- |
| **Intake: Job** | Give the official job post URL (and optionally the company website), or paste the job text. The URL is fetched once, server-side, and its readable text is extracted. If the fetch fails, hits a login wall or returns too little text, the app says so and asks you to paste the text. The title, company and location that were read are shown with a **This is the right job** button. Each job is saved with its source (URL or pasted) and date. |
| **Intake: Resume** | Upload a resume (PDF, DOCX or TXT). Each upload is saved as a timestamped version, its text is extracted and shown so you can check it, and you choose which version is active. Under the active resume, **Roles and projects found** lists the employer names (not titles, dates or locations) and project names (the part before any dash, pipe or tech list). They are extracted once in code from the resume's structure, with the model only as a fallback when code finds nothing. You can rename, remove or add names. |
| **Cassidy** | Analyses a confirmed job against the active resume and your profile (see below). Pick the job and the provider, then **Run analysis** / **Re-run analysis**. A progress message shows while the model works; claude-cli can take a minute or two. |
| **Cassidy: Check with me** | One form with every question Cassidy has about this job (see below). Your answers are saved to your profile, the match is re-checked, and you get interview and cover-letter sentences for skills you studied or will learn. |
| **Profile** | Import your resume prompt file (plain text), or **Export prompt file** to download your current lists in the same format as a backup. Shows everything loaded from it, grouped by list: hands-on, studied only, will learn, no, notes on past teams, other answers, not given yet, and the rules and steps the agents will follow. Importing again replaces the previous import. |
| **Max** | Line-by-line suggestions for a job, checked by the fact gate. Accept, edit or reject each one, and watch the working resume update (see below). **Finish** builds and checks the final PDF (Stage 5). |
| **Jobs** | Every job you have worked on: company, role, date and status (analyzed, questions answered, edits in progress, finalized). Buttons to reopen the analysis or the latest draft, download the final files, or delete the job with its drafts and files (your profile is kept). |

## Cassidy's analysis (Stage 2)

`src/cassidy/analyze.py` sends the confirmed job text, the active resume text and your profile to the model. The **RULES** block from your prompt file is used as Cassidy's system instructions. The reply must be JSON that matches a JSON schema; an invalid reply is retried once with the validation errors, then the error is shown.

Cassidy's tab shows:

| | Section |
| --- | --- |
| a | Stated requirements, most important first (6-8), plus the rest in one line |
| b | Bonus items |
| c | Hidden requirements, each with the job-post line that implies it, marked as an inference |
| d | Day-to-day work in 4-6 plain lines |
| e | The team: reports to, works with, size, tools, each labelled *job post*, *website* or *not stated* |
| f | Culture points, each with its source and the line it comes from |
| g | Requirements table: requirement, the resume line that supports it (quoted exactly), and strong / partial / no match. If the post asks for more years than your resume shows, the table says so. |
| h | The five strongest overlaps |
| i | Gaps: for every partial or no match, the closest thing you have done and how it transfers |

### Checks done in code, not by the model

- **Quotes are verified.** Every quoted resume line must appear verbatim in the active resume text (only whitespace, bullets and curly quotes are ignored). Otherwise the quote is dropped and the row is marked **unverified**.
- **Studied-only and will-learn skills are never a match.** A requirement about one of them is shown as **studied only** or **will learn**, whatever the model said. A skill on your "no" list is shown as **no match**.
- **Saved answers count.** A skill on your hands-on list (or a saved answer such as a driver's license) supports a requirement even if the resume file doesn't mention it, labelled **from saved answers**. A strong or partial rating with no verified support becomes **no match**.
- **Years.** When the post asks for more years than the resume shows, the row says so plainly and is not rated strong.
- **Sources.** Hidden-requirement and culture lines are checked against the job post or website text. A "website" fact is dropped when no website was fetched.

Every model call and every check result is written to the audit log.

## Check with me (Stage 3)

After the analysis, click **Prepare my questions**. `src/cassidy/questions.py` asks the model for one set of questions, then code enforces the rules:

- **What is asked:** one skill question for every gap (partial or no match), every hidden requirement about your own experience, and every skill where it is unclear whether you have it. Non-skill questions (on call, location, team size...) get their own fitting choices. Open questions are one line each and come last.
- **What is never asked:** anything already in your hands-on, studied-only, will-learn or "no" lists or under other answers, and anything your active resume already shows.
- **One skill per question.** A question that joins two skills ("Jira or Confluence") is split into two.
- **Wording:** "What is your experience with X?" with a short example of what counts.
- **Three parts per skill question, shown together:**
  - **Level:** exactly "A. Hands-on (I used it in a job or project)", "B. Studied only (course or certification prep, or learning it now)", "C. Will learn", "D. No".
  - **Where** (only for Hands-on, pick several): exactly the names under **Roles and projects found** on the Intake tab, most likely first, plus "Personal or self-study project" and "Somewhere else". Never bullets, dates, titles or descriptions; each choice is at most 40 characters.
  - **What** (only for Hands-on, pick several): two to four modest choices, from basic to more involved, plus "Something else". A choice that claims a number, a result or a scale is dropped in code.
  - A one-line box appears for "Somewhere else" or "Something else".

Every question is on one screen, numbered and ordered by how much it matters for the role, with the total at the top, an "answered X of N" counter and one **Save my answers** button. Selected choices are highlighted. There is no second round.

**What happens to your answers**

| Answer | Saved as |
| --- | --- |
| Hands-on | Hands-on list, with where and what exactly as picked. If Where or What is blank, the skill is **skills list only** (it can go in a skills list, not in a bullet). |
| Studied only / Will learn / No | That list. |
| Non-skill and open answers | Other answers. Answers that apply to one job only (such as relocating) carry the company name and date. |
| Skipped skill question | Not saved. Treated as No **for this job only**, so it can be asked again later. |
| Skipped open question | Not-given-yet list. |

A skill is only ever in one list. An answer that upgrades or corrects an earlier one moves the skill. A new place or activity for an existing hands-on skill extends that entry.

After you save, the Stage 2 checks run again with the new answers and show which requirements **moved to strong** and which **stay gaps**. A requirement moves to strong when you confirm the skill behind it as hands-on with a Where and a What. Cassidy then writes one interview sentence per Studied-only answer and one cover-letter sentence per Will-learn answer. Code checks that each sentence:
- names the skill
- lists facts that appear word for word in your resume or saved answers
- uses no number and no name that isn't in them

Any sentence that fails is dropped and shown separately with the reason.

Questions asked, answers saved, the re-check and every sentence check are written to the audit log.

## Max, the resume editor (Stage 4)

Open the **Max** tab, pick a job that has Cassidy's analysis, and click **Get suggestions from Max**.

**How suggestions are made** (`src/max/suggest.py`). One model call gets the job post, Cassidy's checked analysis, your active resume and your profile. The resume is split into summary, skills, each role and each project with its bullets, education, certifications and publications. The profile gives hands-on skills with Where and What, plus the lists that never go on the resume. Your stored **RULES** come first in the system prompt, followed by Max's writing rules:
- only facts from your resume or saved answers
- a strong past-tense verb to start each bullet (present tense for a current role)
- one or two lines per bullet
- no filler adjectives
- the job's wording only where it is true, never copying whole phrases
- no guessed numbers

The reply must match a JSON schema (one retry on invalid output). Each suggestion has:

| Field | |
| --- | --- |
| type | rewrite, add, merge, cut or reorder |
| target | the section and the exact original line(s), or the role or project a new bullet goes under |
| proposed text | the new line |
| requirement | the job requirement it supports |
| evidence | the resume line, or the saved answer (skill, where, what), it rests on |
| reason | one line |
| flags | where your description is weaker than the job's keyword, and any number that would make the bullet stronger |

Code then:
- resolves each target to the exact line in your resume
- puts suggestions for the five strongest overlaps first
- keeps only key terms that appear in the job post
- runs the fact gate

**What Max suggests:**
- edits and reorders that bring the five strongest overlaps forward
- new bullets for hands-on answers, only under the role or project you picked under Where and only from what you picked under What
- cuts and merges of redundant bullets
- shortening unrelated roles to one or two bullets
- dropping skills-list items the job does not use and no bullet mentions

**The Max tab**

| Part | What it does |
| --- | --- |
| Suggestion cards | Original and proposed line side by side, with removed words struck through and added words highlighted. Each card also shows the requirement, the evidence, the reason, any flags and any style warnings. Buttons: **Accept**, **Edit** (your text is re-checked by the gate), **Reject**, and **Undo** to take a decision back. |
| Accept all that passed | Accepts every waiting suggestion that passes the gate on the current draft, in order. One that conflicts with an earlier edit (for example a merge after its lines were rewritten) is refused and moves to Blocked. |
| Show sections | Filter cards by summary, skills, experience and projects. |
| Working resume | A live preview: your original plus the edits you accepted, with changed and new lines highlighted. Nothing changes until you accept. |
| Blocked | Every suggestion that failed the gate, with the reasons. You can edit one and the gate checks your version. |
| Removed | Everything cut or merged away, each with its reason and a **Restore** button. Restoring a merge brings back all of its lines. |
| Numbers Max would like | Bullets that would be stronger with a figure you have not given, each with a text box. A number you save goes to your profile (other answers), so the gate then allows it; edit the suggestion to use it. **Re-check with my profile** runs the gate again on waiting and blocked suggestions. |
| Keyword coverage | The job post's key terms, each marked **on the resume**, **available from saved answers, not yet used**, **studied only** or **gap**. A term is only marked on the resume when the gate allows it there. Will-learn and "no" terms count as gaps. |

**Drafts** (`src/max/drafts.py`). Each set of suggestions is saved as a draft tied to the job and the resume version. The draft stores every suggestion with its status (waiting, accepted, edited, rejected, restored, blocked), your text and your numbers, so you can come back to it. You can keep several drafts per job. The working resume is always rebuilt from the imported text plus your accepted edits in the order you accepted them. A draft where you rejected everything gives back the imported resume exactly. The imported file and its stored text are never written to.

**Audit log.** Every suggestion, every gate result (when shown, on edit, before applying, on re-check), every decision (accept, edit, reject, undo, restore, accept all), every number you save and every draft save is logged.

## Export and wrap-up (Stage 5)

`src/max/export.py` builds the final PDF from a Max draft's working resume: your import plus the edits you accepted.

**Layout**
- one column, selectable text, Helvetica only (a standard PDF font, not embedded), US Letter
- no tables, images, icons, headers, footers or text boxes
- order: name, one contact line, summary, skills, work experience, projects, education, certifications, publications (any other section goes last, so nothing is dropped)
- section headings and a role's first line are kept with the line after them, so they never sit alone at the bottom of a page

**Header.** Your name and contact details come from the top of your resume, never from code. When PDF text extraction has glued your name to your email, they are split again. The location in the contact line is replaced by your saved **Header location**, even if the resume says something else; the Finish section shows what was replaced.

**Length.** The target comes from your saved **Target length** (1-2 pages if none is saved). After building, the page count is checked. If the PDF is too long, font size and spacing shrink in small steps (11, 10.5, 10, then 9.5 pt, the floor). If it still does not fit, **nothing is cut**: the download is blocked, the longest sections are listed, and you go back to the Max suggestions to cut or merge.

**Final checks.** These run in code before any download button appears, and are shown as a checklist:

| Check | Passes when |
| --- | --- |
| Fact gate on every line | Every line of the final text passes the Stage 4 fact gate with your current profile. For example, if you moved a skill to studied only after accepting an edit, the PDF is blocked. |
| PDF text matches the working resume | The text pulled back out of the PDF contains every line of the working resume, word for word and in order (only spacing, bullet marks and the replaced header location may differ). This also proves the text is selectable. |
| Page count within target | Pages are at most the target. |
| Standard fonts only | Every font is one of the 14 standard PDF fonts and none is embedded. |

If any check fails, the download is blocked and the checklist says why.

**Files.** The file name is `[First]_[Last]_Resume_[Company]_[Role].pdf`, with the name taken from your resume header and only letters, digits, underscores and hyphens kept. **Leave the company out of the file name** gives `[First]_[Last]_Resume.pdf`. When every check passes, the PDF, plain text and DOCX are saved under `data/exports/[job id]/`. Click **Prepare job summary** to save `job_summary.txt` there too. It is one page with:
- the role breakdown
- the requirements table after your answers
- the Removed list
- keyword coverage
- Cassidy's interview and cover-letter sentences

The Finish section also shows a page-by-page preview of the PDF.

**Finalizing.** Downloading the PDF marks the job **finalized** and sets your profile's "last updated" note to the month, year, company and role, for example `12/2026, after the Northfield Parcel Co. IT Operations Analyst resume.` A **Download prompt file** button is then offered, so your backup includes this job's answers. Nothing in your lists is reset; only the job post, links and draft belong to the job.

**Audit log.** Every check result, every build (with the sizes tried), every saved file, finalizing, the "last updated" change and every job deletion are logged.

Profiles imported before Stage 5 kept INPUTS out of the profile. The first export reads "Target length" and "Header location" from your latest stored prompt-file copy and adds them as saved answers. It only adds them, never replaces anything, and logs it.

`python scripts/make_sample_pdf.py` rebuilds [`sample/sample_resume.pdf`](sample/sample_resume.pdf) from `sample/` only, in a temporary workspace, with the same checks.

### Export prompt file

**Profile → Export prompt file** writes your current lists, other answers, not-given-yet items, rules and steps in the same text format you import. Importing that file again gives the same profile.

### Prompt file format

A plain-text file with list sections. Each section is a header line ending in `:` followed by `- ` bullets:

```text
Hands-on (where, and what I did):
- Python (Acme Corp, class project): wrote data-cleaning scripts
- Git (class project)

Studied only:
- Docker, Kubernetes

Will learn:
- Rust

Notes on my past teams and workplaces:
- Acme Corp: support team of 6, on-site

Other answers I have already given:
- Travel: up to 10% is fine
- Not given yet: tickets closed per week; team size

INPUTS
Target resume length: 1-2 pages
Header location: Springfield, OR (use this even if the resume file says something else)

RULES
1. ...

STEP 1. ...
```

`RULES` and `STEP n` blocks are stored as text for the agents to follow. Under `INPUTS`, only "Target (resume) length" and "Header location" are kept (as other answers); job-specific inputs such as the job post and links are not. See [`sample/sample_prompt.txt`](sample/sample_prompt.txt) for a full example.

## Run it with the sample data

Requires Python 3.11 or newer.

```bash
git clone https://github.com/Andyiscool/resume-agent.git
cd resume-agent
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # optional: only needed for Groq/Anthropic keys or to change settings
streamlit run src/app/main.py
```

The site opens at **http://localhost:8502** (set in `.streamlit/config.toml`; it listens on this machine only). If something else already holds that port, Streamlit stops with an error instead of hiding behind it; change `port` in that file.

For Cassidy's analysis with no API key, install [Claude Code](https://claude.com/claude-code) and run `claude` once in a terminal to sign in. The app then calls `claude -p` for you.

Open the site and click **Load sample data** in the sidebar. It loads an invented person's resume, prompt file and a job post at an invented company (`sample/`) into a separate *Sample data* workspace, so it never mixes with your own data. Then open the **Cassidy** tab and click **Run analysis**, and after that the **Max** tab and **Get suggestions from Max**. Switch back to *My data* in the sidebar to work on your own resume.

## LLM providers

`src/common/llm.py` has three providers:

| Provider | Needs | Notes |
| --- | --- | --- |
| `claude-cli` (default) | Claude Code installed and signed in | Runs `claude -p` with the prompt on stdin and reads the reply from stdout. No API key. Timeout `CLAUDE_CLI_TIMEOUT` (default 300 s); model `CLAUDE_CLI_MODEL` (default: Claude Code's own). Clear errors if `claude` is missing or not signed in. |
| `groq` | `GROQ_API_KEY` | Optional. Model `GROQ_MODEL`. |
| `claude` | `ANTHROPIC_API_KEY` | Optional. Model `ANTHROPIC_MODEL`. |

Set `LLM_PROVIDER` in `.env` to choose. Groq and Anthropic are only offered (in the Cassidy tab's provider selector, too) when their key is set; if `LLM_PROVIDER` names one without a key, claude-cli is used. Keys are read only from `.env` or the environment and are never logged.

## Your data stays local

Everything you upload or export lives under `data/`: resume versions, prompt-file copies, the SQLite database (your profile, jobs, analyses, drafts), final files under `data/exports/`, and the audit log. `data/`, `.env`, `.venv/` and `*.db` are git-ignored, so none of it is ever committed.

## Layout

```text
src/common/   llm.py (provider switch), profile.py (SQLite store), prompt_parser.py,
              resume_text.py (PDF/DOCX/TXT extraction), resumes.py (versions),
              jobs.py (job fetch, text extraction, job + analysis store),
              resume_roles.py (employer and project names per resume version),
              prompt_export.py (profile -> prompt file), intake.py (app actions),
              audit.py (append-only log), paths.py
src/cassidy/  analyze.py: job analysis, JSON schema, retry and code checks
              questions.py: Check with me questions, saving answers, sentences
src/max/      resume_doc.py: resume split into sections, roles, projects and lines; protected lines
              gate.py: the fact gate
              suggest.py: Max's prompt, JSON schema, target resolution and ordering
              drafts.py: drafts, decisions, working resume, removed list, numbers, keyword coverage
              export.py: final PDF, length control, final checks, file names, DOCX/TXT, job summary,
              finalizing
src/common/   job_overview.py: the Jobs list (status) and deleting a job
src/app/      Streamlit app (main.py; the Max tab and its Finish section are in max_view.py)
scripts/      make_sample_pdf.py: rebuilds sample/sample_resume.pdf from sample/ only
sample/       invented sample resume, prompt file, job post and the PDF made from them
tests/        pytest suite (uses sample/ only, never data/)
```

## Tests

```bash
pytest
```

The suite runs offline: every LLM provider (including `claude -p`) and every HTTP fetch is mocked, `.env` is not loaded, and every test writes to a temporary directory. A final test checks that `data/` was not touched. Stage 2 tests cover fetch failures falling back to paste, quote verification, studied-only skills never rated as a match, and schema validation with one retry. Stage 3 tests cover:
- already-answered skills never being asked again
- no question joining two skills
- Hands-on without Where or What being saved as skills list only
- skipped questions not being saved as No
- an upgraded answer leaving the skill in exactly one list
- export followed by import giving the same profile

Stage 4 tests (`tests/test_max.py`, mocked model, sample data only) cover:
- a studied-only skill in a proposed line is blocked
- an invented number is blocked
- a hands-on skill placed under the wrong role is blocked
- an edited suggestion is re-checked, and is used only if it passes
- rejecting everything leaves the working resume identical to the import, and the imported file and text are untouched
- an employer, title or date line can never be removed: not by a suggestion, by Accept all, or by a hand-made edit
- Restore brings a cut line back, and restoring a merge brings back both lines
- a skills-list-only entry is allowed in the skills section and blocked in a bullet
- the last bullet, or the last bullet with a result, is never cut
- names, job titles, outcomes and copied job-post phrases are blocked
- a saved number becomes usable
- keyword coverage only counts terms the gate allows
- every suggestion, gate result and decision is audited
- the Max tab renders and its buttons go through the gate

Stage 5 tests (`tests/test_export.py`, sample data only) cover:
- the PDF has selectable text, only standard non-embedded fonts, US Letter pages and no images
- the text extracted from the PDF matches the working resume line for line, in order
- the section order, and the saved header location replacing the resume's
- a resume that is too long is reported with its longest sections and blocked, never silently cut
- the file name is sanitized, the name comes from the resume header, and the company can be left out
- a failed fact gate blocks the download, saves no files and cannot be finalized
- finalizing updates the "last updated" note and leaves every list unchanged
- the job summary has every part
- deleting a job removes its drafts and files but not your profile
- target length and header location are read from INPUTS, including the one-time backfill
- wrapped bullet and skills lines from PDF text are joined
- the committed sample PDF passes all four checks against the sample data
- the Finish section shows the checklist and the downloads
