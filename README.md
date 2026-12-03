# resume-agent

A single-user Streamlit site that reviews a resume you wrote against a job post. Two agents do the work:

- **Cassidy, career advisor.** Reads the job post, breaks down the role, matches it to your resume, finds the gaps, and asks you every question she has in one form.
- **Max, resume editor.** Suggests line-by-line edits to *your* resume. Each suggestion names the job requirement it supports and the fact it rests on. You accept, edit or reject each one.

> **Status: Stage 1.** The Intake and Profile tabs work. Cassidy and Max arrive in a later stage.

## The rule: no unconfirmed claim reaches the resume

The tool is built around one rule: **nothing goes on your resume unless you have confirmed it.**

- Max never changes the resume without your approval, edit by edit.
- Max never adds a skill, employer, date, tool or number you have not confirmed.
- Your profile sorts every skill into **hands-on** (where you used it and what you did), **studied only**, **will learn** or **no**. Only hands-on skills can reach a resume. Studied-only, will-learn and "no" skills never do.
- Anything you have not answered yet is tracked as **not given yet** rather than guessed.
- Every import, every agent call and every answer you save is written to an append-only audit log.

## What works in Stage 1

| Tab | What it does |
| --- | --- |
| **Intake** | Upload a resume (PDF, DOCX or TXT). Each upload is saved as a timestamped version, its text is extracted and shown so you can check it, and you choose which version is active. |
| **Profile** | Import your resume prompt file (plain text). Shows everything loaded from it, grouped by list: hands-on, studied only, will learn, no, notes on past teams, other answers, not given yet, and the rules and steps the agents will follow. Importing again replaces the previous import. |
| Cassidy, Max | "Coming in a later stage." |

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
cp .env.example .env        # optional in Stage 1: add a Groq or Anthropic key for later stages
streamlit run src/app/main.py
```

Open the site and click **Load sample data** in the sidebar. It loads an invented person's resume and prompt file (`sample/`) into a separate *Sample data* workspace, so it never mixes with your own data. Switch back to *My data* in the sidebar to work on your own resume.

## LLM providers

`src/common/llm.py` switches between **Groq** (default) and **Claude**. Set `LLM_PROVIDER=groq` or `LLM_PROVIDER=claude` in `.env`, plus `GROQ_API_KEY` or `ANTHROPIC_API_KEY`. Models can be overridden with `GROQ_MODEL` / `ANTHROPIC_MODEL`. Keys are read only from `.env` or the environment and are never logged.

## Your data stays local

Everything you upload lives under `data/` (resume versions, prompt-file copies, the SQLite profile database and the audit log). `data/`, `.env`, `.venv/` and `*.db` are git-ignored, so none of it is ever committed.

## Layout

```text
src/common/   llm.py (provider switch), profile.py (SQLite store), prompt_parser.py,
              resume_text.py (PDF/DOCX/TXT extraction), resumes.py (versions),
              intake.py (import actions), audit.py (append-only log), paths.py
src/cassidy/  career advisor (later stage)
src/max/      resume editor (later stage)
src/app/      Streamlit app (main.py)
sample/       invented sample resume and prompt file
tests/        pytest suite (uses sample/ only, never data/)
```

## Tests

```bash
pytest
```

The suite runs offline: LLM calls are mocked, `.env` is not loaded, and every test writes to a temporary directory. A final test checks that `data/` was not touched.
