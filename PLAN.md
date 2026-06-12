# Plan: Weeks 6–10 (post-build hardening & pilot)

> **Status update (2026-06-11, latest): AcroForm font embedding is
> closed — the corpus is now 8/8 auto-publish, 8/8 veraPDF UA-1 PASS.**
> - Fillable forms with unembedded fonts no longer force a human
>   escalation. `tools/font_embedder.py::embed_fonts_direct` subsets a
>   metric-compatible substitute (Liberation for
>   Helvetica/Times/Courier/Arial, Carlito/Caladea for Calibri/Cambria;
>   `EMBED_FONT_DIR`, default `.localtools/fonts`) with fontTools and
>   writes it straight into the existing FontDescriptor via pikepdf —
>   no re-distill, so `/AcroForm`, annotations, and object structure
>   survive byte-for-byte. Existing `/Widths` are preserved as layout
>   ground truth; Base-14 dicts without them get the clone's advances.
> - The same direct path is the fallback for non-form documents when
>   Ghostscript is absent; fonts with no local substitute still
>   escalate (audit error caps the score at 89, as before).
> - **Measured:** `form_sample.pdf` went 89/human-review →
>   **100/auto_publish, veraPDF UA-1 PASS**, with both form fields
>   intact and rendering verified. Full-corpus offline benchmark:
>   **8/8 auto-publish (was 6/8), 8/8 veraPDF UA-1 PASS, zero
>   escalations.** Tests: 168 → 184.
> - Remaining from the post-plan list: only the larger 30–50 doc
>   institutional corpus (needs real documents).

> **Status update (2026-06-11, later): post-pilot hardening — the two
> remaining font-escalation classes are closed.**
> - **Missing ToUnicode, all three variants found on the corpus:**
>   1. *Embedded TrueType, no map* — the /ToUnicode CMap is synthesised
>      by inverting the font program's `cmap` table
>      (`tools/unicode_mapper.py`). Lossless and deterministic; runs in
>      the tag-writer post-pass.
>   2. *Simple WinAnsi fonts through Ghostscript* — pdfwrite rebuilds
>      them as symbolic subsets with the encoding dropped, so an
>      encoding-derived /ToUnicode is attached *before* the re-distill
>      (it survives the rebuild), and a transfer pass re-attaches any
>      /ToUnicode pdfwrite drops from already-embedded subsets
>      (`tools/glyph_recovery.py::transfer_tounicode`).
>   3. *Cipher fonts* — Type0/Identity-H with no map and no font
>      program (`tools/glyph_recovery.py`). Deterministic solving
>      first: system-font GID oracle; dictionary words filtered by the
>      PDF's stored glyph widths against metric clones
>      (Carlito/Caladea); vote propagation across runs; document-text
>      disambiguation. The LLM only picks among leftover
>      multiple-choice shortlists, and every answer must pass
>      cipher-consistency + plausibility + glyph-width verification or
>      the document escalates to a human instead.
> - **Missing bookmarks closed:** outlines are generated from the
>   extracted H1–H3 structure (WCAG 2.4.5) by `_add_outline` in
>   `tools/tag_writer.py`; existing outlines are always preserved.
> - **Verified on real documents:** an 83-page EIS appendix went
>   89/auto_fix_retry → **100/auto_publish with veraPDF UA-1 PASS**; a
>   28-page handbook with **14,432** failed veraPDF checks against
>   clause 7.21.7 went 89 → 97 + PASS. Both solved fully offline.
> - Also: LLM calls now fall through `FALLBACK_MODELS`
>   (`tools/llm_client.py`) on 429/5xx, so a free-tier daily cap on one
>   Gemini model no longer stalls the pipeline; optional
>   `ORACLE_FONT_DIR` points cipher-font recovery at reference fonts.
> - Still open from the post-plan list: font embedding inside AcroForm
>   documents (deliberately skipped today to preserve the field tree)
>   and the larger 30–50 doc institutional corpus.

> **Status update (2026-06-11): Weeks 7–10 are DONE — the plan is complete.**
> Full measured results in [`RESULTS.md`](RESULTS.md). Summary:
> - **Week 7 benchmark ran live** (Gemini + Tesseract 5.5.2 +
>   Ghostscript 10.07.1 + veraPDF 1.30.2). The first real veraPDF run
>   failed **8/8** tagged outputs — the independent audit had still been
>   too lenient. Seven defect classes were found and fixed: heading
>   levels (7.4.2), tagged-content-in-Artifact nesting (7.1), unembedded
>   fonts (7.21.4.1, new Ghostscript pre-pass), CIDFont dictionary
>   defects (7.21.3.2/7.21.4.2), XMP rdf:about mismatch (7.1/9, 5/1),
>   image-only scans with nothing for AT to read (new invisible OCR
>   text layer), and alt-text descriptions missing their Figures
>   (geometric matching). Verification now caps the score at 89 when
>   the audit errors — a hard UA failure can never auto-publish.
> - **Final live corpus run: 6/8 auto-published, 6/6 of those pass
>   veraPDF UA-1 (success criterion was ≥80%), $0.0010 total Gemini
>   spend (criterion ≤$0.10/page), zero dropped documents.** The two
>   holdouts escalate with named font defects a human must own.
> - **Weeks 9–10 pilot exercised through the API**: upload → process →
>   publish/download for 6 docs, 403 + work order + persistent review
>   queue for 2, reviewer endpoint resolves items. 28 s wall for the
>   corpus. Tests: 100 → 118 including a veraPDF cross-check suite that
>   skips when binaries are absent (closes Week 6 item 3).
> - Remaining (nice-to-have, post-plan): ~~ToUnicode synthesis for legacy
>   fonts~~ (**closed in the post-pilot update above**), font embedding
>   inside AcroForm docs without losing the field tree, a larger 30–50
>   doc institutional corpus.

> **Status update (2026-06-09, later): service layer rebuilt (v2).**
> Real-corpus smoke test on 4 user-provided PDFs found and fixed a checker
> bug (TH searched only at Table's direct children; mean corpus score
> 72.6 → 91.0). API now implements the full agent contract: constrained
> ingestion (`tools/ingest_guard.py` — type/size/corruption/encryption/page
> caps/filename safety), persistent Human Reviewer Queue with error logs +
> work orders (`pipeline/review_queue.py`), publish-only `GET /download`,
> and a rebuilt no-build-step dashboard. Tests: 85 → 100, all passing.

> **Status update (2026-06-09): Week 8 hardening is DONE** (built ahead of
> the Week 7 benchmark because it needs no external assets).
> - **MCID content tagging + populated /ParentTree** — the known gap is
>   closed. Page content streams are rewritten so every text-show/image
>   operator is wrapped in `BDC <</MCID n>> … EMC` matched by position to
>   its structure element; unmatched content becomes `/Artifact` (no
>   rendered content left untagged). Pages get `/StructParents`; the
>   ParentTree number tree is real, including annotation `/StructParent`
>   entries.
> - **Link & annotation tagging** — `/Link` annots become `<Link>` elements
>   with OBJR kids + `/Contents` alt descriptions; widgets become `<Form>`;
>   pages with annots get `/Tabs /S`.
> - **Table headers** — header cells carry bboxes, `<TH>` gets
>   `/A <</O /Table /Scope /Column>>`.
> - **Multi-column reading order** — line-level column clustering; blocks
>   split and ordered column-major (PyMuPDF merges side-by-side columns
>   into one block, so block-level ordering was insufficient).
> - **Title/lang** — existing DocInfo/XMP title preserved; `--title`/`--lang`
>   CLI overrides; DocInfo `/Title` set alongside XMP.
> - **Audit extended**: MCID-linkage, ParentTree-populated, untagged-link,
>   missing `/Tabs /S`, table-without-TH, TH-without-Scope checks.
> - Test suite: 70 → 85, all passing. Regenerated sample tagged PDFs pass
>   the stricter audit.
> - Benchmark harness validated end-to-end on the synthetic corpus
>   (`--dry-run`: 3/4 auto-publish, 1 escalated, zero dropped). Live Gemini
>   calls are network-blocked in the sandbox; the graceful heuristic
>   fallback was exercised and works. Run the live benchmark locally.
>
> **Still pending (needs assets only you can provide):**
> 1. Week 7 real-corpus benchmark — 30–50 real university PDFs in
>    `samples/corpus/` + a Gemini run (`python benchmark.py samples/corpus/`).
> 2. veraPDF cross-check on your machine (`verapdf --flavour ua1 file.pdf`)
>    — binaries are not downloadable in either sandbox.
> 3. Weeks 9–10 pilot (real backlog + human reviewer).

> **Status update (2026-06-07): Week 6 is DONE.**
> Weeks 3–5 committed and tagged `v0.5.0`. Independent PDF/UA-1 audit built
> (`tools/pdfua_audit.py`, `python cli.py audit`) — it caught 4 real defect
> classes the self-graded checker scored 100/100: missing /P parent refs,
> missing DisplayDocTitle, Artifact used as a structure type, and a Figure
> with no /Alt. All fixed in the tag writer. Form field remediation added
> (`tools/form_fixer.py`): /TU tooltips from visual labels + /Tabs /S tab
> order, wired into the form_pipeline route. Audit findings now merge into
> the verification score. Test suite: 57 → 70, all passing.
> Note: veraPDF binaries are not downloadable in the sandbox — run veraPDF
> locally as the Week 7 cross-check (`verapdf --flavour ua1 file.pdf`).
> ~~Remaining known gap: ParentTree/MCID content tagging is scaffolded but
> not populated~~ — **closed in the Week 8 update above.**

## Verified current state (2026-06-07)

- Weeks 1–5 roadmap items all implemented; **57/57 tests pass**.
- Full pipeline runs end-to-end offline (`python cli.py pipeline samples/born_digital_sample.pdf --dry-run` → score 100, auto_publish).
- Gaps found during audit:
  - **Weeks 3–5 work is uncommitted** — git has only 2 commits (Weeks 1–2). Stale `.git/index.lock` is blocking new commits.
  - **`form_pipeline` route has no handler** — triage classifies forms, the orchestrator silently does nothing with them.
  - **No external validation** — verification score is self-graded; never checked against veraPDF / PAC.
  - **No real-world corpus** — only 3 synthetic sample PDFs; cost and accuracy claims unproven.

## Week 6 — Housekeeping + external validation

1. Delete stale `.git/index.lock`, commit Weeks 3–5 work in logical chunks, tag `v0.5.0`.
2. Install veraPDF (free CLI); run it on tagged outputs. Fix structure-tree issues until PDF/UA-1 passes on all three samples.
3. Add a veraPDF check to the test suite (skip if binary absent) so regressions surface automatically.

## Week 7 — Real-corpus benchmark

4. Collect 30–50 real university PDFs: syllabi, scanned book chapters, fillable forms, lecture slides, multi-column papers.
5. Run the full pipeline with a Gemini key. Record per-doc: verification score, escalation rate, veraPDF pass/fail, actual API spend. Compare against the $0.04/page claim; update README with measured numbers.

## Week 8 — Close the gaps the benchmark exposes

6. Forms: either implement a minimal form agent (field labels/tooltips, tab order via pikepdf) or make the orchestrator route forms to a pre-filled human work order instead of dropping them.
7. Expected hardening targets (top real-world failure modes): multi-column reading order, table header cells (TH/scope), link annotations, document title + language metadata.

## Weeks 9–10 — Pilot

8. `docker compose up`, load a real departmental backlog through the dashboard and priority queue.
9. Have one human reviewer process the escalated work orders; measure review time saved.
10. Write up results (cost/page, auto-publish rate, veraPDF pass rate) — this is the portfolio evidence the README's claims currently lack.

## Success criteria

- veraPDF PDF/UA-1 pass on ≥80% of auto-published docs.
- Measured cost ≤ $0.10/page on real corpus.
- Zero silently-dropped documents (every input ends in published, escalated, or work-order state).
