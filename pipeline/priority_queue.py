"""
Priority queue for incoming PDFs.

In-memory heap implementation for Week 5. Redis-backed sorted set can replace
this when the FastAPI backend runs in production.
"""

from __future__ import annotations

import heapq
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Union

from models.schemas import DocType


PathLike = Union[str, Path]

# Module-level queue state (thread-safe)
_lock = threading.Lock()
_queue: list[tuple[int, int, "QueuedJob"]] = []
_counter = 0


@dataclass(frozen=True)
class QueuedJob:
    pdf_path: Path
    priority: int  # lower number = higher priority
    reason: str    # which rule put it at this priority


@dataclass
class EnqueueContext:
    """Optional metadata used to compute priority."""

    course_assigned: bool = False
    accommodation_request: bool = False
    library_views_6mo: int = 0
    doc_type: DocType | None = None
    is_archive: bool = False


def compute_priority(ctx: EnqueueContext) -> tuple[int, str]:
    """Return (priority, reason) using the 5-tier rules from the brief."""
    if ctx.course_assigned:
        return 1, "Assigned to current-semester course"
    if ctx.accommodation_request:
        return 2, "Active student accommodation request"
    if ctx.library_views_6mo >= 50:
        return 3, f"High-traffic document ({ctx.library_views_6mo} views)"
    if ctx.doc_type == DocType.FORM:
        return 4, "Interactive form (high-impact)"
    if ctx.is_archive:
        return 6, "Historical / archive document"
    return 5, "Default priority"


def enqueue(
    pdf_path: PathLike,
    *,
    priority: int | None = None,
    reason: str = "default",
    context: EnqueueContext | None = None,
) -> QueuedJob:
    """Add a PDF to the priority queue."""
    global _counter
    pdf_path = Path(pdf_path)

    if context is not None:
        priority, reason = compute_priority(context)
    elif priority is None:
        priority = 5

    job = QueuedJob(pdf_path=pdf_path, priority=priority, reason=reason)

    with _lock:
        _counter += 1
        heapq.heappush(_queue, (priority, _counter, job))

    return job


def dequeue() -> QueuedJob:
    """Remove and return the highest-priority job."""
    with _lock:
        if not _queue:
            raise IndexError("Priority queue is empty")
        _priority, _seq, job = heapq.heappop(_queue)
    return job


def queue_size() -> int:
    with _lock:
        return len(_queue)


def peek_all() -> list[QueuedJob]:
    """Return all jobs sorted by priority (non-destructive)."""
    with _lock:
        return [job for _p, _s, job in sorted(_queue)]


def clear() -> None:
    """Empty the queue (for testing)."""
    global _queue, _counter
    with _lock:
        _queue = []
        _counter = 0


__all__ = [
    "QueuedJob",
    "EnqueueContext",
    "enqueue",
    "dequeue",
    "compute_priority",
    "queue_size",
    "peek_all",
    "clear",
]
