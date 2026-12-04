from pathlib import Path

SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample"
SAMPLE_PROMPT = SAMPLE_DIR / "sample_prompt.txt"
SAMPLE_RESUME = SAMPLE_DIR / "sample_resume.txt"


def sample_prompt_text() -> str:
    return SAMPLE_PROMPT.read_text(encoding="utf-8")


def sample_resume_text() -> str:
    return SAMPLE_RESUME.read_text(encoding="utf-8")
SAMPLE_JOB = SAMPLE_DIR / "sample_job.txt"


def sample_job_text() -> str:
    return SAMPLE_JOB.read_text(encoding="utf-8")
