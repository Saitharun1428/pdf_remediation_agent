"""
API contract + ingestion constraint tests.

Covers the remediation-agent spec:
- ingestion constraints reject bad uploads with clear reasons
- success condition: auto-published docs are downloadable
- exception condition: low-score/error docs are routed to the Human
  Reviewer Queue with error logs + work order, and are NOT downloadable
"""

from __future__ import annotations

from pathlib import Path

import fitz
import pikepdf
import pytest
from fastapi.testclient import TestClient

import api.main as api_main
from pipeline import review_queue
from tools.ingest_guard import sanitize_filename, validate_upload


@pytest.fixture()
def client(tmp_path, monkeypatch):
    """TestClient with isolated upload/remediated/review-queue storage."""
    monkeypatch.setattr(api_main, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(api_main, "REMEDIATED_DIR", tmp_path / "remediated")
    api_main.UPLOAD_DIR.mkdir()
    api_main.REMEDIATED_DIR.mkdir()
    monkeypatch.setattr(review_queue, "DEFAULT_STORE", tmp_path / "rq.json")
    api_main._jobs.clear()
    return TestClient(api_main.app)


def _upload(client, path: Path, name: str | None = None):
    with open(path, "rb") as fh:
        return client.post(
            "/upload",
            files={"file": (name or path.name, fh, "application/pdf")},
        )


# ---------------------------------------------------------------------------
# Ingestion constraints
# ---------------------------------------------------------------------------


def test_rejects_non_pdf(client, tmp_path):
    bad = tmp_path / "notes.pdf"
    bad.write_text("hello, I am a text file")
    r = _upload(client, bad)
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "not_pdf"


def test_rejects_empty_file(client, tmp_path):
    bad = tmp_path / "empty.pdf"
    bad.write_bytes(b"")
    r = _upload(client, bad)
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "empty"


def test_rejects_corrupt_pdf(client, tmp_path):
    bad = tmp_path / "corrupt.pdf"
    bad.write_bytes(b"%PDF-1.7\nthis is not really a pdf body" * 10)
    r = _upload(client, bad)
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "corrupt"


def test_rejects_password_protected_pdf(client, tmp_path, born_digital_pdf):
    locked = tmp_path / "locked.pdf"
    with pikepdf.open(str(born_digital_pdf)) as pdf:
        pdf.save(
            str(locked),
            encryption=pikepdf.Encryption(owner="o-secret", user="u-secret"),
        )
    r = _upload(client, locked)
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "encrypted"


def test_sanitizes_traversal_filenames(client, born_digital_pdf):
    r = _upload(client, born_digital_pdf, name="../../etc/passwd.pdf")
    assert r.status_code == 200
    assert r.json()["filename"] == "passwd.pdf"
    stored = Path(api_main._jobs[r.json()["job_id"]]["path"])
    assert stored.parent.resolve() == api_main.UPLOAD_DIR.resolve()


def test_sanitize_filename_unit():
    assert sanitize_filename("../../x/y/report.pdf") == "report.pdf"
    assert sanitize_filename("we\x00ird\nname") == "weirdname.pdf"
    assert sanitize_filename("") == "upload.pdf"
    assert sanitize_filename("no_extension") == "no_extension.pdf"


def test_validate_upload_page_cap(born_digital_pdf):
    verdict = validate_upload(born_digital_pdf, max_pages=1)
    assert not verdict.ok
    assert verdict.code == "too_many_pages"


def test_validate_upload_size_cap(born_digital_pdf):
    verdict = validate_upload(born_digital_pdf, max_bytes=10)
    assert not verdict.ok
    assert verdict.code == "too_large"


def test_accepts_valid_pdf(client, born_digital_pdf):
    r = _upload(client, born_digital_pdf)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "queued"
    assert body["page_count"] == 3


# ---------------------------------------------------------------------------
# Success condition: publish + download
# ---------------------------------------------------------------------------


def test_publish_flow_returns_downloadable_file(client, born_digital_pdf):
    job_id = _upload(client, born_digital_pdf).json()["job_id"]
    r = client.post(f"/process/{job_id}?dry_run=true")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "published"
    assert body["score"] >= 90
    assert body["download_url"] == f"/download/{job_id}"

    dl = client.get(body["download_url"])
    assert dl.status_code == 200
    assert dl.headers["content-type"] == "application/pdf"
    assert dl.content[:5] == b"%PDF-"


# ---------------------------------------------------------------------------
# Exception condition: human reviewer queue
# ---------------------------------------------------------------------------


def test_escalated_doc_routes_to_review_queue_not_download(client, scanned_pdf):
    # The synthetic scan escalates at OCR (confidence too low).
    job_id = _upload(client, scanned_pdf).json()["job_id"]
    r = client.post(f"/process/{job_id}?dry_run=true")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "needs_review"
    assert body["review_id"]
    assert body["download_url"] is None
    assert body["errors"]

    # Download must be refused.
    dl = client.get(f"/download/{job_id}")
    assert dl.status_code == 403

    # The ORIGINAL file + error log must be in the review queue.
    q = client.get("/review-queue").json()
    item = next(i for i in q if i["review_id"] == body["review_id"])
    assert item["status"] == "open"
    assert item["error_log"]
    assert "OCR" in item["error_log"][0]


def test_review_item_lifecycle(client, scanned_pdf):
    job_id = _upload(client, scanned_pdf).json()["job_id"]
    review_id = client.post(f"/process/{job_id}?dry_run=true").json()["review_id"]

    r = client.post(
        f"/review-queue/{review_id}/status", json={"status": "in_progress"}
    )
    assert r.json()["status"] == "in_progress"
    r = client.post(
        f"/review-queue/{review_id}/status", json={"status": "resolved"}
    )
    assert r.json()["status"] == "resolved"

    r = client.post(
        f"/review-queue/{review_id}/status", json={"status": "bogus"}
    )
    assert r.status_code == 400


def test_unknown_job_returns_404(client):
    assert client.post("/process/nope").status_code == 404
    assert client.get("/download/nope").status_code == 404


def test_jobs_listing_reflects_status(client, born_digital_pdf):
    job_id = _upload(client, born_digital_pdf).json()["job_id"]
    client.post(f"/process/{job_id}?dry_run=true")
    listing = client.get("/jobs").json()
    me = next(j for j in listing if j["job_id"] == job_id)
    assert me["status"] == "published"
    assert me["score"] >= 90


def test_remediated_title_excludes_job_id(client, born_digital_pdf):
    # Real-corpus bug: the stored name is "{job_id}_{filename}", and the
    # job-id was leaking into the document's XMP title.
    job_id = _upload(client, born_digital_pdf, name="course syllabus.pdf").json()["job_id"]
    client.post(f"/process/{job_id}?dry_run=true")
    out = api_main._jobs[job_id]["output"]
    with pikepdf.open(out) as pdf:
        with pdf.open_metadata() as meta:
            title = meta.get("{http://purl.org/dc/elements/1.1/}title", "")
    assert job_id not in title.lower().replace(" ", "")
    assert "syllabus" in title.lower()
