"""
Human-escalation helpers.

STATUS: Stub (Week 4 deliverable, alongside the Verification Agent).

Generates the Markdown work order shown in the project brief:

    Document: lecture_notes_week4.pdf
    Score: 62/100
    Issues Found:
      - Page 4, Figure 2: Alt text missing
      - Page 7, Table 1: Header row not tagged
      - Page 12, Figure 5: Alt text too generic ("a diagram")
    Estimated fix time: 12 minutes

The format is intentionally plain Markdown so it pastes cleanly into
Linear, Jira, Notion, or a GitHub issue.
"""

from __future__ import annotations

from models.schemas import VerificationReport


def build_work_order(report: VerificationReport) -> str:
    raise NotImplementedError("Work order builder is the Week 4 deliverable.")


__all__ = ["build_work_order"]
