"""
Priority queue for incoming PDFs.

STATUS: Stub (Week 5 deliverable, when the FastAPI backend lands).

Priority order (from the brief):
  1. Documents assigned to current-semester courses (LMS lookup)
  2. Documents with active student accommodation requests
  3. High-traffic documents (50+ library views in last 6 months)
  4. Forms (short, high-impact, used by everyone)
  5. Historical / archive documents (lowest urgency)

For Week 5 we'll back this with Redis (sorted set keyed on priority +
arrival time) and surface it through a FastAPI endpoint.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Union


PathLike = Union[str, Path]


@dataclass(frozen=True)
class QueuedJob:
    pdf_path: Path
    priority: int  # lower number = higher priority
    reason: str    # which rule put it at this priority


def enqueue(pdf_path: PathLike, *, priority: int = 5, reason: str = "default") -> QueuedJob:
    raise NotImplementedError("Priority queue is the Week 5 deliverable.")


def dequeue() -> QueuedJob:
    raise NotImplementedError("Priority queue is the Week 5 deliverable.")


__all__ = ["QueuedJob", "enqueue", "dequeue"]
