from types import SimpleNamespace

import pytest

from src.common import intake, jobs
from src.common.audit import AuditLog
from src.common.paths import my_workspace, sample_workspace
from tests.helpers import sample_job_text


def response(text="", status=200, ctype="text/html; charset=utf-8", url="https://jobs.example.com/123"):
    return SimpleNamespace(text=text, status_code=status, headers={"content-type": ctype}, url=url)


def html_page(body: str, title="Job") -> str:
    return (f"<html><head><title>{title}</title><script>var x = 'not text';</script></head>"
            f"<body><nav>Home | Careers</nav><main>{body}</main><footer>© footer</footer></body></html>")


def serve(monkeypatch, resp_or_exc):
    calls = []

    def fake(url):
        calls.append(url)
        if isinstance(resp_or_exc, Exception):
            raise resp_or_exc
        return resp_or_exc(url) if callable(resp_or_exc) else resp_or_exc

    monkeypatch.setattr(jobs, "_http_get", fake)
    return calls


SAMPLE_HTML = html_page("".join(f"<p>{line}</p>" for line in sample_job_text().splitlines() if line.strip()),
                        title="IT Operations Analyst | Northfield Parcel Co.")


# ------------------------------------------------------------------ fetching
def test_fetch_extracts_readable_text(monkeypatch):
    serve(monkeypatch, response(SAMPLE_HTML))
    page = jobs.fetch_page("https://jobs.example.com/123")
    assert "Triage, resolve and document help-desk tickets" in page.text
    assert "not text" not in page.text and "footer" not in page.text and "Careers" not in page.text


def test_fetch_reads_jobposting_structured_data(monkeypatch):
    desc = "<p>" + "Keep depot laptops running and write Python scripts. " * 20 + "</p>"
    ld = ('{"@context":"https://schema.org","@type":"JobPosting","title":"Depot IT Tech",'
          '"hiringOrganization":{"@type":"Organization","name":"Northfield Parcel Co."},'
          '"jobLocation":{"@type":"Place","address":{"addressLocality":"Riverton","addressRegion":"OR"}},'
          f'"description":{__import__("json").dumps(desc)}}}')
    html = f'<html><head><script type="application/ld+json">{ld}</script></head><body><div id="app"></div></body></html>'
    serve(monkeypatch, response(html))
    page = jobs.fetch_page("https://jobs.example.com/9")
    assert "write Python scripts" in page.text
    assert jobs.read_header(page.text, page) == {
        "title": "Depot IT Tech", "company": "Northfield Parcel Co.", "location": "Riverton, OR"}


@pytest.mark.parametrize("resp,match", [
    (ConnectionError("dns"), "Could not reach"),
    (response(status=404), "HTTP 404"),
    (response(status=403), "refused"),
    (response(status=999), "refused"),
    (response(html_page("<p>Sign in to view this job</p>")), "sign in"),
    (response(html_page("<p>Loading...</p>")), "characters of readable text"),
    (response("%PDF-1.7", ctype="application/pdf"), "not a web page"),
    (response(html_page("<p>Welcome back</p>"), url="https://www.example.com/login?next=/jobs/1"), "login page"),
])
def test_fetch_failures_ask_for_paste(monkeypatch, resp, match):
    serve(monkeypatch, resp)
    with pytest.raises(jobs.FetchError, match=match) as err:
        jobs.fetch_page("https://jobs.example.com/1")
    assert "Paste" in str(err.value)


def test_bad_url_rejected():
    with pytest.raises(jobs.FetchError):
        jobs.normalize_url("not a url")
    assert jobs.normalize_url("jobs.example.com/1") == "https://jobs.example.com/1"


# ------------------------------------------------------------------ intake flow
def test_fetch_failure_falls_back_to_paste(monkeypatch):
    ws = my_workspace()
    serve(monkeypatch, response(status=403))
    read = intake.read_job(ws, url="https://jobs.example.com/1")
    assert read.job is None and read.errors and "Paste" in read.errors[0]
    assert jobs.JobStore(ws.db_path).list() == []  # nothing saved, nothing made up

    # Same URL plus pasted text: the paste is used and no fetch happens.
    calls = serve(monkeypatch, AssertionError("must not fetch when text is pasted"))
    read = intake.read_job(ws, url="https://jobs.example.com/1", pasted=sample_job_text())
    assert calls == [] and not read.errors
    job = read.job
    assert job["source"] == "pasted" and job["source_url"] == "https://jobs.example.com/1"
    assert job["saved_at"] and job["confirmed_at"] is None
    kinds = [e["kind"] for e in AuditLog(ws.audit_path).read()]
    assert kinds == ["job_fetch", "job_saved"]


def test_fetched_job_is_saved_with_url_source(monkeypatch):
    ws = my_workspace()
    serve(monkeypatch, response(SAMPLE_HTML))
    read = intake.read_job(ws, url="https://jobs.example.com/123")
    assert read.job["source"] == "url" and "Northfield Parcel Co." in read.job["text"]
    assert read.header["title"] == "IT Operations Analyst"


def test_website_failure_is_only_a_warning(monkeypatch):
    ws = my_workspace()
    serve(monkeypatch, lambda url: response(status=500) if "northfield" in url else response(SAMPLE_HTML))
    read = intake.read_job(ws, url="https://jobs.example.com/1", website_url="https://northfield.example")
    assert read.job and read.job["website_text"] == "" and read.job["website_url"] == ""
    assert any("Company website not used" in w for w in read.warnings)


def test_header_read_from_pasted_text_and_confirm():
    ws = my_workspace()
    read = intake.read_job(ws, pasted=sample_job_text())
    assert read.header == {"title": "IT Operations Analyst",
                           "company": "Northfield Parcel Co. (invented company for testing)",
                           "location": "Riverton, OR (hybrid, 3 days on-site)"}
    store = jobs.JobStore(ws.db_path)
    assert store.list(confirmed_only=True) == []
    intake.confirm_job(ws, read.job["id"], title="IT Operations Analyst", company="Northfield Parcel Co.",
                       location="Riverton, OR")
    [job] = store.list(confirmed_only=True)
    assert job["company"] == "Northfield Parcel Co." and job["confirmed_at"]
    assert AuditLog(ws.audit_path).read()[-1]["kind"] == "job_confirmed"


def test_header_leaves_unknowns_blank():
    header = jobs.read_header("We are hiring someone great.\nYou will do things.")
    assert header["company"] == "" and header["location"] == ""


def test_empty_input_asks_for_url_or_text():
    read = intake.read_job(my_workspace())
    assert read.job is None and read.errors


def test_sample_load_includes_confirmed_job():
    intake.load_sample(sample_workspace())
    intake.load_sample(sample_workspace())
    [job] = jobs.JobStore(sample_workspace().db_path).list(confirmed_only=True)
    assert job["title"] == "IT Operations Analyst" and job["source"] == "pasted"
