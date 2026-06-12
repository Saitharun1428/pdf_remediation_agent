# PDF Accessibility Remediation Agent

> An AI pipeline that turns inaccessible university PDFs into WCAG 2.1 AA
> compliant documents — at **~$0.04 per page** instead of the manual
> **$3–$12 per page** industry rate.

[![Python](https://img.shields.io/badge/python-3.9%2B-blue)](https://www.python.org/)
[![Status: Weeks 1–10 complete, hardening post-pilot](https://img.shields.io/badge/build-Weeks%201--10%20complete%2C%20hardening%20post--pilot-brightgreen)](#-five-week-roadmap)
[![veraPDF UA-1](https://img.shields.io/badge/veraPDF%20UA--1-6%2F6%20published%20pass-brightgreen)](RESULTS.md)
[![License](https://img.shields.io/badge/license-MIT-green)](#license)

> **Measured, not promised:** the full benchmark + pilot results
> (live Gemini run, veraPDF 1.30.2 cross-check, API contract pilot)
> are in [`RESULTS.md`](RESULTS.md). Short version: 6/8 corpus docs
> auto-publish, **all 6 pass veraPDF PDF/UA-1**, the 2 holdouts
> escalate with named font defects, zero documents dropped, and the
> live Gemini spend was $0.0010 for 78 pages.

---

## Why this exists

In April 2024, the U.S. Department of Justice revised ADA Title II to require
**WCAG 2.1 Level AA** compliance for all public-entity digital content.
Universities have to clear backlogs of **10,000+ PDF documents per campus**
by **April 2026** (large institutions) or 2027 (smaller). The manual industry
rate is **$3–$12 per page**, putting compliance out of reach for most schools.

| Approach | Cost per page | 10,000-doc backlog (220k pages) |
|---|---:|---:|
| Manual remediation (Allyant, Accessible.org) | $7 – $12 | $1.5M – $2.6M |
| Semi-automated tools (Equidox, CommonLook) | $3 – $5 | $660k – $1.1M + seat licences |
| **This system** | **~$0.04** | **~$9,600** |

The market gap this fills: **context-aware AI** + **adversarial verification**
+ a **priority queue tied to real student accommodation requests**. No
turnkey SaaS does all three today.

---

## The 5-agent pipeline

```mermaid
flowchart TD
    Input[PDF Input] --> Triage[Agent 1: Triage<br/>doc_type + complexity + route]
    Triage --> OCR[Agent 2: OCR<br/>Tesseract / Textract]
    Triage --> Tag[Agent 3: Tagging<br/>H1/P/Table/Figure]
    Triage --> Alt[Agent 4: Alt Text<br/>Gemini Vision]
    OCR --> Verify[Agent 5: Verify<br/>WCAG 2.1 AA score]
    Tag --> Verify
    Alt --> Verify
    Verify --> Publish[Auto-publish &ge;90]
    Verify --> Human[Human Review &lt;70<br/>pre-filled work order]
```

Each agent owns one responsibility, exposes a typed Pydantic contract, and
self-corrects (or escalates) when confidence drops.

---

## Deep font repair

Fonts were the failure class keeping real documents out of auto-publish:
veraPDF clause 7.21 (font embedding + Unicode mapping) accounted for both
pilot holdouts. The tagging agent now repairs fonts in layers —
deterministic methods first — and escalates to a human whenever a repair
cannot be verified.

- **Embedding** — documents with unembedded fonts are re-distilled
  through Ghostscript so every rendered font is embedded (PDF/UA-1
  7.21.4.1). AcroForm PDFs never go through pdfwrite (it does not
  reliably preserve the field tree); they get **direct embedding**
  instead: a metric-compatible substitute (Liberation for
  Helvetica/Times/Courier/Arial, Carlito for Calibri) is subset with
  fontTools and written straight into the existing FontDescriptor via
  pikepdf, leaving every other object — including `/AcroForm` —
  untouched. The same direct path doubles as the fallback when
  Ghostscript is not installed. Fonts with no local substitute still
  escalate to a human.
- **ToUnicode synthesis** ([`tools/unicode_mapper.py`](tools/unicode_mapper.py)) —
  Type0/Identity-H fonts whose embedded TrueType program carries a
  `cmap` table get their /ToUnicode CMap by inverting that table:
  lossless and deterministic, no LLM involved. Simple WinAnsi fonts
  get an encoding-derived /ToUnicode attached *before* the Ghostscript
  re-distill so the mapping survives the rebuild (pdfwrite tends to
  re-emit them as symbolic subsets with the encoding dropped), and a
  transfer pass re-attaches any /ToUnicode pdfwrite drops from
  embedded subsets.
- **Cipher-font recovery** ([`tools/glyph_recovery.py`](tools/glyph_recovery.py)) —
  the hardest case: a Type0/Identity-H font with no Unicode map and no
  embedded font program, so its text is a glyph-ID substitution
  cipher. Recovery is deterministic first: a system-font GID oracle
  when the named font is installed; otherwise dictionary words
  filtered by the PDF's stored glyph widths against metric clones
  (Carlito for Calibri, Caladea for Cambria), vote propagation across
  text runs, and document-text disambiguation. The LLM is asked only
  to pick among the leftover multiple-choice shortlists, and every
  answer — model or not — must pass cipher-consistency, plausibility,
  and glyph-width verification before a partial /ToUnicode covering
  exactly the used codes is written. When verification fails, the
  document escalates to a human instead of publishing a guess.
- **Bookmarks** — documents without an outline get one generated from
  the H1–H3 structure the tagging agent already extracts (WCAG 2.4.5).
  Existing outlines are always preserved.
- **Model fallback** — a 429 or transient 5xx from the configured
  Gemini model falls through `FALLBACK_MODELS` in
  [`tools/llm_client.py`](tools/llm_client.py) (sibling models with
  separate free-tier quota buckets), so a daily cap on one model
  doesn't stall the pipeline.

Measured effect on real documents: an 83-page EIS appendix went from
89/auto_fix_retry to **100/auto_publish with veraPDF UA-1 PASS**; a
28-page handbook with **14,432** failed veraPDF checks against clause
7.21.7 went 89 → 97 with veraPDF PASS. Both solved fully offline.

---

## Quick start

### 1. Prerequisites

- **Python 3.9+**
- **Ghostscript** *(optional but recommended)* — powers the
  font-embedding pre-pass PDF/UA-1 requires. Without it, documents
  with unembedded fonts escalate to human review instead of
  publishing. `brew install ghostscript` / `apt-get install
  ghostscript`, or set `GHOSTSCRIPT_CMD` in `.env`.
- **veraPDF** *(optional)* — external PDF/UA-1 validation used by the
  benchmark and the cross-check tests ([verapdf.org](https://verapdf.org)).
- **Tesseract OCR** (required for Week 2 `ocr` command)
  - Windows: `choco install tesseract` *or* installer from
    [UB-Mannheim](https://github.com/UB-Mannheim/tesseract/wiki)
  - Then add to `.env` if not on PATH:
    `TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe`
  - macOS: `brew install tesseract`
  - Linux: `sudo apt-get install tesseract-ocr`

### 2. Install

```bash
git clone <this-repo>
cd pdf_remediation_agent
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS / Linux:
source .venv/bin/activate
pip install -r requirements.txt
```

### 3. Configure (optional)

```bash
cp .env.example .env
# Open .env and add GEMINI_API_KEY=... (free at https://aistudio.google.com/apikey)
# Week 1 works fine WITHOUT a key — the triage agent runs on pure heuristics.
```

Other optional settings in `.env`:

- `GHOSTSCRIPT_CMD` — path to the Ghostscript binary when `gs` is not
  on PATH (enables the font-embedding re-distill).
- `ORACLE_FONT_DIR` — directory of reference fonts for cipher-font
  Unicode recovery, searched in addition to the system font folders.
  Genuine Office fonts (e.g. Calibri, Cambria) act as GID oracles;
  metric clones (Carlito, Caladea) verify recovered mappings by glyph
  width.
- `EMBED_FONT_DIR` — directory of substitute `.ttf` files for the
  AcroForm-safe direct font embedder (Liberation Sans/Serif/Mono,
  Carlito, Caladea). `.localtools/fonts` and `ORACLE_FONT_DIR` are
  searched by default.

### 4. Run

```bash
# Classify a PDF (works with or without a Gemini key):
python cli.py triage path/to/file.pdf

# Machine-readable output:
python cli.py triage path/to/file.pdf --json

# Skip the Gemini verifier even if a key is configured:
python cli.py triage path/to/file.pdf --dry-run

# OCR a scanned PDF (requires Tesseract — see Prerequisites):
python cli.py ocr path/to/scanned.pdf
python cli.py ocr path/to/scanned.pdf --json --preview 10

# Alt text for images (requires GEMINI_API_KEY for vision):
python cli.py alttext path/to/file.pdf

# Tag a PDF (structure tree + tagged output):
python cli.py tag path/to/file.pdf

# Verify WCAG 2.1 AA compliance:
python cli.py verify path/to/tagged.pdf

# Independent PDF/UA-1 structural audit (exit code 1 on failure — CI friendly):
python cli.py audit path/to/tagged.pdf

# Full pipeline: triage → OCR → alt text → tagging → verification:
python cli.py pipeline path/to/file.pdf

# Preview pipeline cost before spending:
python cli.py estimate-cost path/to/file.pdf

# Inspect raw heuristics for debugging:
python cli.py features path/to/file.pdf
```

### 5. Run the tests

```bash
pytest -v
```

The test suite builds every fixture PDF in-memory with PyMuPDF, so it
needs zero sample files on disk and runs in seconds.

---

## What's built today (Weeks 1–10 complete; hardening continues)

| Component | Status | File |
|---|---|---|
| Pydantic contracts for all 5 agents | Done | [`models/schemas.py`](models/schemas.py) |
| PyMuPDF feature extractor | Done | [`tools/pdf_parser.py`](tools/pdf_parser.py) |
| Gemini wrapper + cost estimator | Done | [`tools/llm_client.py`](tools/llm_client.py) |
| **Agent 1 — Triage** | **Done** | [`agents/triage_agent.py`](agents/triage_agent.py) |
| **Agent 2 — OCR (Tesseract + escalation)** | **Done** | [`agents/ocr_agent.py`](agents/ocr_agent.py) |
| Tesseract engine (page render, line blocks) | Done | [`tools/tesseract_engine.py`](tools/tesseract_engine.py) |
| AWS Textract client | Done | [`tools/textract_client.py`](tools/textract_client.py) |
| **Agent 3 — Tagging** | **Done** | [`agents/tagging_agent.py`](agents/tagging_agent.py) |
| Pikepdf tag writer | Done | [`tools/tag_writer.py`](tools/tag_writer.py) |
| **Agent 4 — Alt Text (Gemini Vision)** | **Done** | [`agents/alttext_agent.py`](agents/alttext_agent.py) |
| **Agent 5 — Verification** | **Done** | [`agents/verification_agent.py`](agents/verification_agent.py) |
| WCAG 2.1 AA checker | Done | [`tools/wcag_checker.py`](tools/wcag_checker.py) |
| Human work order builder | Done | [`pipeline/escalation.py`](pipeline/escalation.py) |
| CLI (all commands) | Done | [`cli.py`](cli.py) |
| Full pipeline orchestrator | Done | [`pipeline/orchestrator.py`](pipeline/orchestrator.py) |
| Priority queue | Done | [`pipeline/priority_queue.py`](pipeline/priority_queue.py) |
| FastAPI service | Done | [`api/main.py`](api/main.py) |
| React dashboard | Done | [`web/dist/index.html`](web/dist/index.html) |
| Docker compose | Done | [`docker-compose.yml`](docker-compose.yml) |
| **Independent PDF/UA-1 audit** (Week 6) | **Done** | [`tools/pdfua_audit.py`](tools/pdfua_audit.py) |
| **Form field remediation** (tooltips + tab order, Week 6) | **Done** | [`tools/form_fixer.py`](tools/form_fixer.py) |
| **MCID content tagging + populated /ParentTree** (Week 8) | **Done** | [`tools/tag_writer.py`](tools/tag_writer.py) |
| **Link/annotation tagging** (OBJR, /Contents, /Tabs /S, Week 8) | **Done** | [`tools/tag_writer.py`](tools/tag_writer.py) |
| **Table header scope + multi-column reading order** (Week 8) | **Done** | [`agents/tagging_agent.py`](agents/tagging_agent.py) |
| **Font embedding pre-pass** (Ghostscript, Week 7) | **Done** | [`tools/font_embedder.py`](tools/font_embedder.py) |
| **AcroForm-safe direct font embedding** (fontTools subset into the live FontDescriptor, post-pilot) | **Done** | [`tools/font_embedder.py`](tools/font_embedder.py) |
| **Invisible OCR text layer for scans** (Week 7) | **Done** | [`tools/text_layer.py`](tools/text_layer.py) |
| **veraPDF cross-check test suite** (skips w/o binary) | **Done** | [`tests/test_verapdf_crosscheck.py`](tests/test_verapdf_crosscheck.py) |
| **Cipher-font Unicode recovery** (deterministic solver + verified LLM fallback, post-pilot) | **Done** | [`tools/glyph_recovery.py`](tools/glyph_recovery.py) |
| **ToUnicode synthesis + encoding-derived maps** (post-pilot) | **Done** | [`tools/unicode_mapper.py`](tools/unicode_mapper.py) |
| **Bookmark auto-generation from H1–H3** (WCAG 2.4.5, post-pilot) | **Done** | [`tools/tag_writer.py`](tools/tag_writer.py) |

### OCR behaviour (Agent 2)

- Renders each page at 200 DPI, runs Tesseract, merges words into **line-level blocks**
- Each block carries: text, PDF-space bounding box, confidence, estimated font size
- **Escalation:** if > 10% of pages have average confidence below 85%, sets
  `escalated=True` and stops the pipeline (human review)
- Auto-handles rotated pages (90° / 180° / 270°)

### Triage classification rules

1. AcroForm widgets present → `form` → `form_pipeline`
2. `scan_confidence ≥ 0.85` → `scanned_image` → `ocr_pipeline`
3. `0.5 ≤ scan_confidence < 0.85` → `human_escalation` *(or Gemini verifier when key is set)*
4. Multi-column / has tables / > 5 images → `complex` → `tag_pipeline`
5. Otherwise → `born_digital` → `tag_pipeline`

The Gemini verifier only fires in the ambiguous middle band (0.35–0.85),
adds **~$0.0003 per PDF** on paid tier ($0 on free tier), and any failure
falls back gracefully to the heuristic verdict.

---

## Five-week roadmap

| Week | Focus | Deliverable | Status |
|---|---|---|---|
| **1** | Triage Agent | Classifies any PDF in seconds | Done |
| **2** | OCR + Text Agent | Tesseract OCR with spatial layout + confidence escalation | Done |
| **3** | Alt Text Agent | Gemini Vision with context-aware descriptions | Done |
| **4** | Verification Agent | WCAG 2.1 AA checklist; 0–100 score; pre-filled human work orders | Done |
| **5** | Glue + UI | Tagging Agent + orchestrator + FastAPI + React dashboard + Docker compose | Done |
| **6** | Hardening | Independent PDF/UA-1 audit (caught 4 real tag-writer defect classes the self-graded checker missed) + form field remediation (tooltips, tab order) | Done |
| **7** | Real-corpus benchmark | Live Gemini run + **real veraPDF 1.30.2 cross-check**. First run failed 8/8 — seven defect classes found and fixed (headings, artifact nesting, font embedding, CIDFont dicts, XMP, OCR text layer, alt-text joins). See [`RESULTS.md`](RESULTS.md) | **Done** |
| **8** | Hardening II | MCID marked-content tagging + populated ParentTree (gap closed), link/annotation tagging, TH scope, multi-column reading order, title/lang overrides; audit extended | Done |
| **9–10** | Pilot | Full API contract exercised: 6 published (downloads served), 2 escalated (download refused 403, work orders queued), reviewer endpoint resolves items, zero dropped; 118 tests | **Done** |
| **Post-pilot** | Hardening III | [Deep font repair](#deep-font-repair): ToUnicode synthesis (three variants), cipher-font Unicode recovery, auto-generated bookmarks, LLM model fallback. Measured: 83-page EIS appendix 89 → 100/auto-publish + veraPDF PASS; 28-page handbook (14,432 failed 7.21.7 checks) 89 → 97 + PASS | **Ongoing** |
| **Post-pilot II** | AcroForm fonts | Direct font embedding for fillable forms (the last pilot holdout): metric-compatible substitutes subset into the existing FontDescriptor, field tree untouched. Corpus now **8/8 auto-publish, 8/8 veraPDF UA-1 PASS**; 184 tests | **Done** |

---

## Cost guardrails

- Every CLI command prints estimated spend before any network call.
- `--dry-run` skips the Gemini API entirely (heuristics only).
- Gemini 2.5 Flash has a **free tier** — testing 5–10 PDFs costs $0.00.
- Get a free key at [Google AI Studio](https://aistudio.google.com/apikey).

Expected per-document Gemini spend on the **paid tier** (typical 22-page academic PDF, 8 images):

| Stage | Estimated cost |
|---|---:|
| Triage | $0.0003 |
| Tagging | $0.02 |
| Alt text (8 images) | $0.01 |
| Verification | $0.002 |
| **Total** | **~$0.03 / PDF** |

**Measured** on the 8-doc / 78-page corpus (live run, 2026-06-11):
**$0.0010 total** — triage heuristics resolve most documents without
an LLM call, so real spend lands well under the estimate
(see [`RESULTS.md`](RESULTS.md)).

---

## Project layout

```
pdf_remediation_agent/
├── agents/              # All 5 agents implemented
├── api/                 # FastAPI service
├── tools/               # PDF parser, Gemini wrapper, Textract, tag writer, WCAG checker
├── models/schemas.py    # Pydantic contracts shared by every agent
├── pipeline/            # Orchestrator + queue + escalation
├── web/dist/            # React dashboard (static)
├── samples/             # Sample PDFs + generator script
├── tests/               # pytest suite using in-memory PDFs
├── cli.py               # `python cli.py --help`
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── .env.example
└── README.md
```

### Run the API + dashboard

The v2 service implements the full remediation-agent contract:

1. **Ingestion** — `POST /upload` validates every constraint before a file
   enters the queue: PDF magic bytes, ≤100 MB, not corrupt/truncated, not
   password-protected, ≥1 and ≤500 pages, filename sanitised against path
   traversal.
2. **Processing** — `POST /process/{job_id}` runs the 5-agent pipeline and
   produces a verification score.
3. **Routing** — score ≥90 with zero errors → **published**: the remediated
   file is returned via `GET /download/{job_id}`. Anything else → the
   **original** file, the error log, and a pre-filled work order go to the
   persistent Human Reviewer Queue (`GET /review-queue`,
   `POST /review-queue/{id}/status`); the remediated file is never
   auto-delivered.

The dashboard (drag-drop upload → score ring → download or reviewer queue)
is a single static file with no build step: [`web/dist/index.html`](web/dist/index.html).


```bash
# Start locally
uvicorn api.main:app --reload --port 8000

# Or with Docker
docker compose up --build
```

Open http://localhost:8000 for the dashboard.

---

## Tech stack

| Concern | Choice | Notes |
|---|---|---|
| Language | Python 3.11+ | |
| PDF parsing | [PyMuPDF](https://pymupdf.readthedocs.io/) | Fast, robust, table detection built in |
| Tag writing | [pikepdf](https://pikepdf.readthedocs.io/) | Week 5 — writes real PDF/UA structure trees |
| OCR | Tesseract (default) + AWS Textract (opt-in) | Week 2 |
| LLM | Gemini 2.5 Flash | Free tier available; ~10x cheaper than Claude Sonnet 4 |
| Vision | Gemini Vision (multimodal) | Week 3 — context-aware alt text |
| Data contracts | Pydantic v2 | Type-safe inter-agent messages |
| CLI | Typer | |
| Tests | pytest + in-memory PDF fixtures | No on-disk samples required |

Heavy infra (FastAPI, React, Celery, Postgres, Redis, Docker, LangGraph)
is intentionally deferred to Week 5 so Week 1 isn't drowning in setup.

---

## Key differentiators

1. **Context-aware alt text** — Agent 4 reads the surrounding paragraph
   *before* describing an image. "A bar chart" becomes "Bar chart
   showing enrollment by department 2018–2023; engineering grew 40%,
   liberal arts declined 12%."
2. **Adversarial verification** — Agent 5 actively tries to fail the
   document before shipping, not rubber-stamp it.
3. **Confidence-based escalation** — every agent knows what it can't
   handle and says so, rather than producing confident garbage.
4. **Priority queue tied to real data** — clears documents students
   need *now*, not alphabetically.
5. **Pre-filled human work orders** — when the system escalates, it
   tells the human exactly what's wrong and where, cutting review time
   by ~80%.

---

## License

MIT. See [`LICENSE`](LICENSE).
