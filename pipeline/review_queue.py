"""
Human Reviewer Queue.

When a document cannot be auto-published — verification score below
threshold, agent error, escalation, or validation failure — the *original*
file, the error log, and a pre-filled work order land here. Remediated
output is never returned to the end-user for these documents.

The queue is a small JSON-file store so it survives API restarts without
needing Postgres/Redis (which stay deferred to production). All writes are
atomic (tmp file + rename) and guarded by a process-level lock.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

_LOCK = threading.Lock()
DEFAULT_STORE = Path("review_queue.json")


@dataclass
class ReviewItem:
    review_id: str
    source_pdf: str               # path to the ORIGINAL uploaded file
    filename: str
    reason: str                   # short routing reason, e.g. "score 62 < 70"
    error_log: list[str] = field(default_factory=list)
    work_order_markdown: Optional[str] = None
    score: Optional[int] = None
    status: str = "open"          # open | in_progress | resolved
    created_at: float = field(default_factory=time.time)
    resolved_at: Optional[float] = None


def _load(store: Path) -> list[dict]:
    if not store.exists():
        return []
    try:
        return json.loads(store.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []


def _save(store: Path, items: list[dict]) -> None:
    tmp = store.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, indent=2), encoding="utf-8")
    os.replace(tmp, store)


def submit(
    source_pdf: str,
    *,
    reason: str,
    error_log: Optional[list[str]] = None,
    work_order_markdown: Optional[str] = None,
    score: Optional[int] = None,
    store: Optional[Path] = None,
) -> ReviewItem:
    """Route a document to the human reviewer queue."""
    store = store or DEFAULT_STORE
    item = ReviewItem(
        review_id=str(uuid.uuid4())[:8],
        source_pdf=source_pdf,
        filename=Path(source_pdf).name,
        reason=reason,
        error_log=list(error_log or []),
        work_order_markdown=work_order_markdown,
        score=score,
    )
    with _LOCK:
        items = _load(store)
        items.append(asdict(item))
        _save(store, items)
    return item


def list_items(
    *, status: Optional[str] = None, store: Optional[Path] = None
) -> list[ReviewItem]:
    store = store or DEFAULT_STORE
    with _LOCK:
        items = [ReviewItem(**d) for d in _load(store)]
    if status:
        items = [i for i in items if i.status == status]
    return sorted(items, key=lambda i: i.created_at)


def update_status(
    review_id: str, status: str, *, store: Optional[Path] = None
) -> Optional[ReviewItem]:
    """Move an item through open -> in_progress -> resolved."""
    store = store or DEFAULT_STORE
    if status not in {"open", "in_progress", "resolved"}:
        raise ValueError(f"invalid status: {status}")
    with _LOCK:
        items = _load(store)
        for d in items:
            if d["review_id"] == review_id:
                d["status"] = status
                d["resolved_at"] = time.time() if status == "resolved" else None
                _save(store, items)
                return ReviewItem(**d)
    return None


def clear(*, store: Optional[Path] = None) -> None:
    """Test helper — empty the queue."""
    store = store or DEFAULT_STORE
    with _LOCK:
        _save(store, [])


__all__ = ["ReviewItem", "submit", "list_items", "update_status", "clear"]
