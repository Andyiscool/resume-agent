"""Build sample/sample_resume.pdf from the invented sample data only.

Uses sample/sample_resume.txt and sample/sample_prompt.txt in a temporary
workspace (never data/), runs the same final checks as the app, and writes the
PDF only if they all pass.

    python scripts/make_sample_pdf.py
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["RESUME_AGENT_DATA_DIR"] = tempfile.mkdtemp(prefix="resume-agent-sample-")
os.environ["RESUME_AGENT_NO_DOTENV"] = "1"

from src.common.paths import SAMPLE_DIR  # noqa: E402
from src.common.profile import ProfileStore  # noqa: E402
from src.common.prompt_parser import parse_prompt  # noqa: E402
from src.max import export as ex  # noqa: E402
from src.max import gate  # noqa: E402


def main() -> None:
    prompt = (SAMPLE_DIR / "sample_prompt.txt").read_text(encoding="utf-8")
    resume = (SAMPLE_DIR / "sample_resume.txt").read_text(encoding="utf-8")
    store = ProfileStore(Path(os.environ["RESUME_AGENT_DATA_DIR"]) / "profile.db")
    store.replace_import(parse_prompt(prompt), "sample_prompt.txt", prompt)
    facts = gate.build_facts(store, resume)
    target = ex.target_length(store)
    final = ex.build_final(facts.original, ex.header_location(store))
    fitted = ex.fit(final, target["max"])
    checks = ex.run_checks(final, facts.original, facts, fitted["pdf"], fitted["pages"], target)
    for c in checks:
        print(("PASS " if c["ok"] else "FAIL ") + c["check"] + ": " + c["detail"])
    if not all(c["ok"] for c in checks):
        sys.exit(1)
    out = SAMPLE_DIR / "sample_resume.pdf"
    out.write_bytes(fitted["pdf"])
    print(f"wrote {out.relative_to(ROOT)} ({fitted['pages']} page, {fitted['font_pt']:g} pt)")


if __name__ == "__main__":
    main()
