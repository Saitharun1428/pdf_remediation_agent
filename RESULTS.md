# Measured results — Weeks 7–10 (2026-06-11)

> **Post-pilot update (2026-06-11, evening): both holdouts are closed.**
> The Nonprofits handbook was solved by cipher-font Unicode recovery
> (89 → 97 + veraPDF PASS, see PLAN.md), and `form_sample.pdf` by
> AcroForm-safe direct font embedding — a fontTools subset of a
> metric-compatible substitute written into the live FontDescriptor,
> leaving the field tree untouched (89 → **100/auto_publish + veraPDF
> UA-1 PASS**, both fields verified live). Offline re-run of this same
> corpus: **8/8 auto-publish, 8/8 veraPDF UA-1 PASS, zero
> escalations.** The per-document table below is preserved as the
> measured pilot baseline.

Everything below was measured on this machine with real binaries:
Tesseract 5.5.2, Ghostscript 10.07.1, veraPDF 1.30.2 (`--flavour ua1`),
Gemini 2.5 Flash (live API). Corpus: 8 PDFs / 78 pages in
`samples/corpus/` — real Word-exported handbooks, fillable forms,
practice files from accessibility training sets, plus the synthetic
samples (including an image-only scan).

## Headline numbers (live pipeline run)

| Metric | Result | PLAN.md success criterion |
|---|---|---|
| veraPDF UA-1 pass rate of auto-published docs | **6/6 (100%)** | ≥ 80% |
| Measured Gemini spend | **$0.0010 total ≈ $0.000013/page** | ≤ $0.10/page |
| Silently dropped documents | **0** (6 published, 2 escalated) | zero |
| Mean verification score | 97.2 / 100 | — |
| Wall time, full API pilot (upload→process→route) | 28 s for 8 docs | — |

Per-document:

| Document | Pages | Route | Score | Decision | veraPDF UA-1 |
|---|---:|---|---:|---|---|
| Advanced_PDF_Form_Sample.pdf | 6 | tag | 100 | auto-publish | **pass** |
| Basic_PDF_Practice_File.pdf | 4 | tag | 100 | auto-publish | **pass** |
| Employee-Handbook.pdf | 42 | tag | 100 | auto-publish | **pass** |
| Sample Employee Handbook (Nonprofits) | 17 | tag | 89 | human review | fail (ToUnicode) |
| born_digital_sample.pdf | 3 | tag | 100 | auto-publish | **pass** |
| form_sample.pdf | 1 | form | 89 | human review | fail (font embed) |
| scanned_sample.pdf | 2 | **ocr** | 100 | auto-publish | **pass** |
| with_image_sample.pdf | 1 | tag | 100 | auto-publish | **pass** |

The two held documents are *correct* escalations, not failures:

- **Nonprofits handbook** — its embedded Palatino fonts carry no
  ToUnicode/Encoding maps, so extracted text is garbage. Synthesising
  Unicode maps is font surgery a human must approve; the work order
  names the exact fonts.
- **form_sample** — unembedded Helvetica inside a fillable form.
  Ghostscript's re-distill drops `/AcroForm` (verified empirically),
  so the pipeline deliberately refuses to trade the field tree for a
  font and routes to a human instead.

## What the veraPDF cross-check found (and fixed)

The first real veraPDF run failed **8/8** tagged outputs while the
self-graded checker averaged 91/100 — exactly the "grading its own
homework" risk PLAN.md called out. Defect classes, all fixed in
`d94d1c6`:

1. **Heading levels (7.4.2)** — every document. The absolute font-size
   table mapped 11 pt body text to H5. Now classified relative to the
   document's dominant body size, then normalised to a legal sequence.
2. **Tagged content inside Artifact (7.1)** — 300–600 violations per
   Word-exported document. Pre-existing marked content is stripped
   during the rewrite (optional-content pairs kept).
3. **Unembedded fonts (7.21.4.1)** — fixed via Ghostscript re-distill
   (`tools/font_embedder.py`); pdfwrite's default `/NeverEmbed` list had
   to be cleared for Base-14 fonts.
4. **CIDFont dictionary defects (7.21.3.2, 7.21.4.2)** — explicit
   `/CIDToGIDMap /Identity`, incomplete `/CIDSet` removed.
5. **XMP rdf:about mismatch (7.1/9, 5/1)** — legacy Acrobat metadata
   and pikepdf-written properties described different RDF resources;
   veraPDF reported title/identifier missing although both existed.
6. **Scanned pages unreadable (7.1 marked content)** — image-only pages
   have no text operators to tag. `tools/text_layer.py` writes the OCR
   text invisibly (render mode 3) before tagging; the scan now scores
   100 and passes veraPDF.
7. **Alt text missing from Figures (7.3)** — descriptions were joined
   by (page, image index) and the indexes drifted between working
   copies. Descriptions now carry their bbox and match geometrically.

Additionally, a verification rule change: **any independent-audit error
caps the score at 89** — a hard PDF/UA failure can no longer
auto-publish on WCAG arithmetic alone.

## Pilot through the API (Weeks 9–10 contract)

`uvicorn api.main:app` + the same corpus through
`POST /upload → POST /process/{job} → GET /download/{job}`:

- 6 documents published; downloads served the remediated file.
- 2 documents `needs_review`; `GET /download` correctly refused
  with **HTTP 403** (publish-only contract), original + error log +
  pre-filled work order landed in the persistent review queue.
- Reviewer workflow exercised: a stale `in_progress` queue entry was
  closed via `POST /review-queue/{id}/status` → `resolved` after
  re-running it (the document now scores 100 under the hardened
  pipeline — the system's own improvement cleared the human's backlog
  item).
- Zero documents in any other state: every input ended published,
  escalated, or resolved.

## Cost reality check

The README's economics assumed ~$0.04/page. Measured: **$0.0010 for 78
pages** (~75× cheaper), because triage heuristics resolve most
documents without an LLM call and alt-text is the only per-image spend.
Even pricing in OCR compute and human review of the ~25% escalation
rate, the order of magnitude vs the $3–12/page manual rate stands.

## Test suite

118 tests (was 101): UA-hardening regression tests for each veraPDF
defect class, plus an external veraPDF cross-check suite that runs
whenever `verapdf` + Ghostscript are on PATH and skips cleanly on CI
machines without them (closes PLAN Week 6 item 3).

## Reproducing

```bash
# binaries (any install method works; these are what was used here)
verapdf --version        # 1.30.2, flavour ua1
gs --version             # 10.07.1   (GHOSTSCRIPT_CMD in .env also works)
tesseract --version      # 5.5.2     (TESSERACT_CMD in .env also works)

python benchmark.py samples/corpus/            # live (needs GEMINI_API_KEY)
python benchmark.py samples/corpus/ --dry-run  # offline heuristics
pytest -q                                      # 118 tests
```
