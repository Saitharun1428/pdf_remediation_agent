"""
Agent 5 — Verification.

STATUS: Stub (Week 4 deliverable).

Runs the WCAG 2.1 Level AA checklist against a tagged PDF, scores the
document 0..100, and decides one of:

  90..100  -> auto_publish
  70..89   -> auto_fix_retry  (fix the auto-fixable issues, re-verify, then publish)
  < 70     -> human_review    (emit a pre-filled work order)

Checklist items (see project brief for full list):
  - Document language set
  - Title metadata present
  - All <Figure> tags have non-empty alt text
  - No empty heading tags
  - Tables have header rows tagged (<TH> + scope)
  - Tab order matches visual order
  - Color is not the sole means of conveying information
  - Reading order is logical
  - Bookmarks present for documents > 9 pages
  - Form fields have associated labels

Adversarial design: this agent actively tries to FAIL the document before
shipping. Generic checks pass too easily; we want red flags surfaced.

Optional dependency: PAC 3 (PDF Accessibility Checker) CLI if installed,
otherwise pure-pikepdf checks.
"""

from __future__ import annotations

from pathlib import Path
from typing import Union

from models.schemas import VerificationReport


PathLike = Union[str, Path]


def verify(pdf_path: PathLike) -> VerificationReport:
    """Score a tagged PDF against WCAG 2.1 AA and return a routing decision."""
    raise NotImplementedError("Verification agent is the Week 4 deliverable.")


__all__ = ["verify"]
