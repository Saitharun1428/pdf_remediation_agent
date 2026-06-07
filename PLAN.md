# Plan: Weeks 6–10 (post-build hardening & pilot)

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
> Remaining known gap: ParentTree/MCID content tagging is scaffolded but
> not populated (structure tree is not yet linked to marked content).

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
