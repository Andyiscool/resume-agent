# resume-agent

A single-user Streamlit site that reviews a resume you wrote against a job post. Two agents do the work:

- **Cassidy, career advisor.** Reads the job post, breaks down the role, matches it to your resume, finds the gaps, and asks you every question she has in one form.
- **Max, resume editor.** Suggests line-by-line edits to *your* resume. Each suggestion names the job requirement it supports and the fact it rests on. You accept, edit or reject each one.

> **Status: Stage 3.** Intake (resume and job post), Profile, Cassidy's job analysis and her "Check with me" question form work. Max (resume edits) arrives in a later stage.
>
> **No API key needed:** if [Claude Code](https://claude.com/claude-code) is installed and signed in, the app uses your local `claude -p` command. Groq and Anthropic keys are optional.

## The rule: no unconfirmed claim reaches the resume

The tool is built around one rule: **nothing goes on your resume unless you have confirmed it.**

- Max never changes the resume without your approval, edit by edit.
- Max never adds a skill, employer, date, tool or number you have not confirmed.
- Your profile sorts every skill into **hands-on** (where you used it and what you did), **studied only**, **will learn** or **no**. Only hands-on skills can reach a resume. Studied-only, will-learn and "no" skills never do.
- Anything you have not answered yet is tracked as **not given yet** rather than guessed.
- Every import, every agent call and every answer you save is written to an append-only audit log.

## What works so far

| Tab | What it does |
| --- | --- |
| **Intake: Job** | Give the official job post URL (and optionally the company website), or paste the job text. The URL is fetched once, server-side, and its readable text is extracted. If the fetch fails, hits a login wall or returns too little text, the app says so and asks you to paste the text. The title, company and location that were read are shown with a **This is the right job** button. Each job is saved with its source (URL or pasted) and date. |
| **Intake: Resume** | Upload a resume (PDF, DOCX or TXT). Each upload is saved as a timestamped version, its text is extracted and shown so you can check it, and you choose which version is active. Under the active resume, **Roles and projects found** lists the employer names (not titles, dates or locations) and project names (the part before any dash, pipe or tech list). They are extracted once in code from the resume's structure, with the model only as a fallback when code finds nothing. You can rename, remove or add names. |
| **Cassidy** | Analyses a confirmed job against the active resume and your profile (see below). Pick the job and the provider, then **Run analysis** / **Re-run analysis**. A progress message shows while the model works; claude-cli can take a minute or two. |
| **Cassidy: Check with me** | One form with every question Cassidy has about this job (see below). Your answers are saved to your profile, the match is re-checked, and you get interview and cover-letter sentences for skills you studied or will learn. |
| **Profile** | Import your resume prompt file (plain text), or **Export prompt file** to download your current lists in the same format as a backup. Shows everything loaded from it, grouped by list: hands-on, studied only, will learn, no, notes on past teams, other answers, not given yet, and the rules and steps the agents will follow. Importing again replaces the previous import. |
| Max | "Coming in a later stage." |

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

RULES
1. ...

STEP 1. ...
```

`RULES` and `STEP n` blocks are stored as text for the agents to follow. See [`sample/sample_prompt.txt`](sample/sample_prompt.txt) for a full example.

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

Open the site and click **Load sample data** in the sidebar. It loads an invented person's resume, prompt file and a job post at an invented company (`sample/`) into a separate *Sample data* workspace, so it never mixes with your own data. Then open the **Cassidy** tab and click **Run analysis**. Switch back to *My data* in the sidebar to work on your own resume.

## LLM providers

`src/common/llm.py` has three providers:

| Provider | Needs | Notes |
| --- | --- | --- |
| `claude-cli` (default) | Claude Code installed and signed in | Runs `claude -p` with the prompt on stdin and reads the reply from stdout. No API key. Timeout `CLAUDE_CLI_TIMEOUT` (default 300 s); model `CLAUDE_CLI_MODEL` (default: Claude Code's own). Clear errors if `claude` is missing or not signed in. |
| `groq` | `GROQ_API_KEY` | Optional. Model `GROQ_MODEL`. |
| `claude` | `ANTHROPIC_API_KEY` | Optional. Model `ANTHROPIC_MODEL`. |

Set `LLM_PROVIDER` in `.env` to choose. Groq and Anthropic are only offered (in the Cassidy tab's provider selector, too) when their key is set; if `LLM_PROVIDER` names one without a key, claude-cli is used. Keys are read only from `.env` or the environment and are never logged.

## Your data stays local

Everything you upload lives under `data/` (resume versions, prompt-file copies, the SQLite database with your profile, jobs and analyses, and the audit log). `data/`, `.env`, `.venv/` and `*.db` are git-ignored, so none of it is ever committed.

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
src/max/      resume editor (later stage)
src/app/      Streamlit app (main.py)
sample/       invented sample resume, prompt file and job post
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
