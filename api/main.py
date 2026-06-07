"""
FastAPI service for the PDF accessibility remediation pipeline.

Endpoints:
  POST /upload          — upload a PDF and enqueue it
  POST /process/{id}    — run the full pipeline on a queued job
  GET  /queue           — list queued jobs
  GET  /health          — health check
"""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agents.triage_agent import triage
from models.schemas import PipelineState
from pipeline import priority_queue
from pipeline.orchestrator import run_pipeline
from tools import llm_client
from tools.pdf_parser import extract_features


UPLOAD_DIR = Path("uploads")
UPLOAD_DIR.mkdir(exist_ok=True)

app = FastAPI(
    title="PDF Accessibility Remediation Agent",
    version="1.0.0",
    description="AI pipeline for WCAG 2.1 AA PDF remediation",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory job store
_jobs: dict[str, dict] = {}


class JobResponse(BaseModel):
    job_id: str
    filename: str
    status: str
    priority: int
    reason: str


class ProcessResponse(BaseModel):
    job_id: str
    state: PipelineState


@app.get("/health")
def health():
    return {
        "status": "ok",
        "gemini_available": llm_client.is_available(),
        "queue_size": priority_queue.queue_size(),
    }


@app.post("/upload", response_model=JobResponse)
async def upload_pdf(file: UploadFile = File(...)):
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(400, "Only PDF files are accepted")

    job_id = str(uuid.uuid4())[:8]
    dest = UPLOAD_DIR / f"{job_id}_{file.filename}"
    with dest.open("wb") as f:
        shutil.copyfileobj(file.file, f)

    feats = extract_features(dest)
    from models.schemas import DocType
    from pipeline.priority_queue import EnqueueContext

    doc_type = DocType.FORM if feats.has_acroform else None
    ctx = EnqueueContext(doc_type=doc_type)
    job = priority_queue.enqueue(dest, context=ctx)

    _jobs[job_id] = {
        "path": str(dest),
        "filename": file.filename,
        "status": "queued",
        "priority": job.priority,
        "reason": job.reason,
    }

    return JobResponse(
        job_id=job_id,
        filename=file.filename,
        status="queued",
        priority=job.priority,
        reason=job.reason,
    )


@app.get("/queue")
def list_queue():
    jobs = priority_queue.peek_all()
    return [
        {"pdf_path": str(j.pdf_path), "priority": j.priority, "reason": j.reason}
        for j in jobs
    ]


@app.post("/process/{job_id}", response_model=ProcessResponse)
def process_job(job_id: str, dry_run: bool = False):
    if job_id not in _jobs:
        raise HTTPException(404, f"Job {job_id} not found")

    job_info = _jobs[job_id]
    pdf_path = Path(job_info["path"])
    job_info["status"] = "processing"

    state = run_pipeline(pdf_path, use_llm=not dry_run)
    job_info["status"] = "completed" if not state.errors else "needs_review"
    job_info["state"] = state.model_dump()

    return ProcessResponse(job_id=job_id, state=state)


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


# Serve the React dashboard static files if present
WEB_DIR = Path(__file__).parent.parent / "web" / "dist"
if WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="static")


def create_app() -> FastAPI:
    return app
