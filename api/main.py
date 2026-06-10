"""
FastAPI service for the PDF accessibility remediation pipeline.

Implements the remediation-agent contract:

1. **Ingestion** — ``POST /upload`` accepts a PDF, runs every ingestion
   constraint (type, size, corruption, encryption, page caps, filename
   safety), and enqueues it by priority.
2. **Analysis & processing** — ``POST /process/{job_id}`` runs the full
   agent pipeline and produces a verification (confidence) score.
3. **Validation & routing** —
   - *Success*: score reaches the auto-publish threshold with no errors →
     the remediated file is returned to the end-user via
     ``GET /download/{job_id}``.
   - *Exception*: low score, agent error, escalation, or validation
     failure → the **original** file plus the error log and a pre-filled
     work order are routed to the persistent Human Reviewer Queue
     (``GET /review-queue``). The remediated file is never returned.

Endpoints:
  POST /upload                      — validate + enqueue a PDF
  POST /process/{job_id}            — run the pipeline on a queued job
  GET  /download/{job_id}           — download a published remediated PDF
  GET  /jobs                        — list all jobs and statuses
  GET  /queue                       — priority queue contents
  GET  /review-queue                — human reviewer queue
  POST /review-queue/{id}/status    — claim / resolve a review item
  GET  /estimate-cost, /triage, /health
"""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agents.triage_agent import triage
from models.schemas import PipelineState
from pipeline import priority_queue, review_queue
from pipeline.escalation import build_work_order
from pipeline.orchestrator import run_pipeline
from tools import llm_client
from tools.ingest_guard import sanitize_filename, validate_upload
from tools.pdf_parser import extract_features


UPLOAD_DIR = Path("uploads")
UPLOAD_DIR.mkdir(exist_ok=True)
REMEDIATED_DIR = Path("remediated")
REMEDIATED_DIR.mkdir(exist_ok=True)

AUTO_PUBLISH_DECISION = "auto_publish"

app = FastAPI(
    title="PDF Accessibility Remediation Agent",
    version="2.0.0",
    description="AI pipeline for WCAG 2.1 AA PDF remediation",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory job store. Jobs are transient bookkeeping; the review queue —
# the part that must survive restarts — is persisted by pipeline.review_queue.
_jobs: dict[str, dict] = {}


class JobResponse(BaseModel):
    job_id: str
    filename: str
    status: str
    priority: int
    reason: str
    page_count: int = 0
    warnings: list[str] = []


class ProcessResponse(BaseModel):
    job_id: str
    status: str                      # published | needs_review | escalated
    score: Optional[int] = None
    decision: Optional[str] = None
    download_url: Optional[str] = None
    review_id: Optional[str] = None
    errors: list[str] = []
    state: PipelineState


@app.get("/health")
def health():
    return {
        "status": "ok",
        "gemini_available": llm_client.is_available(),
        "queue_size": priority_queue.queue_size(),
        "open_reviews": len(review_queue.list_items(status="open")),
    }


@app.post("/upload", response_model=JobResponse)
async def upload_pdf(file: UploadFile = File(...)):
    """Ingestion: accept, constrain, and enqueue a PDF."""
    safe_name = sanitize_filename(file.filename or "upload.pdf")
    job_id = str(uuid.uuid4())[:8]
    dest = UPLOAD_DIR / f"{job_id}_{safe_name}"
    with dest.open("wb") as f:
        shutil.copyfileobj(file.file, f)

    verdict = validate_upload(dest)
    if not verdict.ok:
        dest.unlink(missing_ok=True)
        raise HTTPException(
            status_code=400,
            detail={"code": verdict.code, "reason": verdict.reason},
        )

    feats = extract_features(dest)
    from models.schemas import DocType
    from pipeline.priority_queue import EnqueueContext

    doc_type = DocType.FORM if feats.has_acroform else None
    ctx = EnqueueContext(doc_type=doc_type)
    job = priority_queue.enqueue(dest, context=ctx)

    _jobs[job_id] = {
        "path": str(dest),
        "filename": safe_name,
        "status": "queued",
        "priority": job.priority,
        "reason": job.reason,
        "page_count": verdict.page_count,
        "score": None,
        "decision": None,
        "output": None,
        "review_id": None,
        "errors": [],
        "warnings": verdict.warnings,
    }

    return JobResponse(
        job_id=job_id,
        filename=safe_name,
        status="queued",
        priority=job.priority,
        reason=job.reason,
        page_count=verdict.page_count,
        warnings=verdict.warnings,
    )


@app.get("/jobs")
def list_jobs():
    return [
        {
            "job_id": jid,
            "filename": j["filename"],
            "status": j["status"],
            "priority": j["priority"],
            "page_count": j.get("page_count", 0),
            "score": j.get("score"),
            "decision": j.get("decision"),
            "review_id": j.get("review_id"),
            "errors": j.get("errors", []),
        }
        for jid, j in _jobs.items()
    ]


@app.get("/queue")
def list_queue():
    jobs = priority_queue.peek_all()
    return [
        {"pdf_path": str(j.pdf_path), "priority": j.priority, "reason": j.reason}
        for j in jobs
    ]


def _route_to_review(
    job_id: str, job_info: dict, state: PipelineState, reason: str
) -> str:
    """Exception condition: original file + logs + work order → review queue."""
    work_order = None
    score = None
    if state.verification is not None:
        score = state.verification.score
        work_order = state.verification.work_order_markdown or build_work_order(
            state.verification
        )
    item = review_queue.submit(
        job_info["path"],
        reason=reason,
        error_log=state.errors,
        work_order_markdown=work_order,
        score=score,
    )
    job_info["status"] = "needs_review"
    job_info["review_id"] = item.review_id
    return item.review_id


@app.post("/process/{job_id}", response_model=ProcessResponse)
def process_job(job_id: str, dry_run: bool = False):
    """Analysis, validation, and routing for one queued job."""
    if job_id not in _jobs:
        raise HTTPException(404, f"Job {job_id} not found")

    job_info = _jobs[job_id]
    pdf_path = Path(job_info["path"])
    job_info["status"] = "processing"

    output_path = REMEDIATED_DIR / f"{job_id}_{Path(job_info['filename']).stem}_remediated.pdf"

    # Derive the document title from the user's original filename — not the
    # stored name, which carries the internal job-id prefix.
    clean_title = Path(job_info["filename"]).stem.replace("_", " ").strip()

    try:
        state = run_pipeline(
            pdf_path, use_llm=not dry_run, output_path=output_path,
            title=clean_title or None,
        )
    except Exception as exc:  # noqa: BLE001 — never crash the API on a job
        state = PipelineState(source_pdf=str(pdf_path))
        state.errors.append(f"Pipeline crashed: {exc!r}")

    job_info["errors"] = state.errors
    score = state.verification.score if state.verification else None
    decision = state.verification.decision if state.verification else None
    job_info["score"] = score
    job_info["decision"] = decision

    published = (
        not state.errors
        and state.verification is not None
        and state.verification.decision == AUTO_PUBLISH_DECISION
        and output_path.exists()
    )

    if published:
        # Success condition: remediated file goes back to the end-user.
        job_info["status"] = "published"
        job_info["output"] = str(output_path)
        return ProcessResponse(
            job_id=job_id,
            status="published",
            score=score,
            decision=decision,
            download_url=f"/download/{job_id}",
            errors=[],
            state=state,
        )

    # Exception condition: never return the file; route to human review.
    if state.errors:
        reason = state.errors[0][:140]
    elif score is not None:
        reason = f"Verification score {score}/100 below auto-publish threshold"
    else:
        reason = "Pipeline produced no verification result"
    review_id = _route_to_review(job_id, job_info, state, reason)

    return ProcessResponse(
        job_id=job_id,
        status="needs_review",
        score=score,
        decision=decision,
        review_id=review_id,
        errors=state.errors,
        state=state,
    )


@app.get("/download/{job_id}")
def download_remediated(job_id: str):
    """Return the remediated file — published jobs only."""
    if job_id not in _jobs:
        raise HTTPException(404, f"Job {job_id} not found")
    job_info = _jobs[job_id]
    if job_info["status"] != "published" or not job_info.get("output"):
        raise HTTPException(
            403,
            "This document was not auto-published; it is in the human "
            "reviewer queue and cannot be downloaded.",
        )
    output = Path(job_info["output"])
    if not output.exists():
        raise HTTPException(410, "Remediated file no longer exists on disk.")
    return FileResponse(
        str(output),
        media_type="application/pdf",
        filename=f"{Path(job_info['filename']).stem}_remediated.pdf",
    )


@app.get("/review-queue")
def list_review_queue(status: Optional[str] = None):
    return [
        {
            "review_id": i.review_id,
            "filename": i.filename,
            "reason": i.reason,
            "score": i.score,
            "status": i.status,
            "error_log": i.error_log,
            "work_order_markdown": i.work_order_markdown,
            "created_at": i.created_at,
        }
        for i in review_queue.list_items(status=status)
    ]


class ReviewStatusUpdate(BaseModel):
    status: str  # open | in_progress | resolved


@app.post("/review-queue/{review_id}/status")
def update_review_status(review_id: str, body: ReviewStatusUpdate):
    try:
        item = review_queue.update_status(review_id, body.status)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if item is None:
        raise HTTPException(404, f"Review item {review_id} not found")
    return {"review_id": item.review_id, "status": item.status}


@app.get("/estimate-cost")
def estimate_cost(filename: str):
    matches = list(UPLOAD_DIR.glob(f"*_{filename}"))
    if not matches:
        raise HTTPException(404, "File not found")
    feats = extract_features(matches[0])
    pages = max(1, feats.page_count)
    images = max(0, feats.image_count)
    budget = {
        "triage": llm_client.estimate_cost(2000, 300),
        "tagging": llm_client.estimate_cost(pages * 1500, pages * 250),
        "alt_text": llm_client.estimate_cost(
            images * 3000 + llm_client.estimate_tokens_from_images(images),
            images * 200,
        ),
        "verify": llm_client.estimate_cost(5000, 1000),
    }
    total = sum(e.cost_usd for e in budget.values())
    return {"pages": pages, "images": images, "stages": budget, "total_usd": round(total, 4)}


@app.get("/triage")
def triage_pdf(filename: str):
    matches = list(UPLOAD_DIR.glob(f"*_{filename}"))
    if not matches:
        raise HTTPException(404, "File not found")
    result = triage(matches[0], use_llm=llm_client.is_available())
    return result.model_dump()


# Serve the dashboard static files if present
WEB_DIR = Path(__file__).parent.parent / "web" / "dist"
if WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="static")


def create_app() -> FastAPI:
    return app
