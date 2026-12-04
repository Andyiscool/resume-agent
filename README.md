# resume-agent

A single-user Streamlit site that reviews a resume you wrote against a job post. Two agents do the work:

- **Cassidy, career advisor.** Reads the job post, breaks down the role, matches it to your resume, finds the gaps, and asks you every question she has in one form.
- **Max, resume editor.** Suggests line-by-line edits to *your* resume. Each suggestion names the job requirement it supports and the fact it rests on. You accept, edit or reject each one.

> **Status: Stage 2.** Intake (resume and job post), Profile and Cassidy's job analysis work. Cassidy's questions form and Max arrive in a later stage.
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
| **Intake: Resume** | Upload a resume (PDF, DOCX or TXT). Each upload is saved as a timestamped version, its text is extracted and shown so you can check it, and you choose which version is active. |
| **Cassidy** | Analyses a confirmed job against the active resume and your profile (see below). Pick the job and the provider, then **Run analysis** / **Re-run analysis**. A progress message shows while the model works; claude-cli can take a minute or two. |
| **Profile** | Import your resume prompt file (plain text). Shows everything loaded from it, grouped by list: hands-on, studied only, will learn, no, notes on past teams, other answers, not given yet, and the rules and steps the agents will follow. Importing again replaces the previous import. |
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
              intake.py (import actions), audit.py (append-only log), paths.py
src/cassidy/  analyze.py: job analysis, JSON schema, retry and code checks
src/max/      resume editor (later stage)
src/app/      Streamlit app (main.py)
sample/       invented sample resume, prompt file and job post
tests/        pytest suite (uses sample/ only, never data/)
```

## Tests

```bash
pytest
```

The suite runs offline: every LLM provider (including `claude -p`) and every HTTP fetch is mocked, `.env` is not loaded, and every test writes to a temporary directory. A final test checks that `data/` was not touched. Stage 2 tests cover fetch failures falling back to paste, quote verification, studied-only skills never rated as a match, and schema validation with one retry.
