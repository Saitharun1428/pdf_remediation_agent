"""
WCAG 2.1 Level AA checker.

STATUS: Stub (Week 4 deliverable).

Each check returns a `WCAGIssue` (or None if it passes). The Verification
Agent runs all checks, aggregates issues, computes a 0..100 score, and
returns a `VerificationReport`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Union

from models.schemas import WCAGIssue


PathLike = Union[str, Path]


def run_all_checks(pdf_path: PathLike) -> list[WCAGIssue]:
    raise NotImplementedError("WCAG checker is the Week 4 deliverable.")


__all__ = ["run_all_checks"]
