"""
Tests for priority queue.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from models.schemas import DocType
from pipeline.priority_queue import (
    EnqueueContext,
    clear,
    compute_priority,
    dequeue,
    enqueue,
    peek_all,
    queue_size,
)


@pytest.fixture(autouse=True)
def _clean_queue():
    clear()
    yield
    clear()


def test_enqueue_and_dequeue(tmp_path):
    pdf = tmp_path / "test.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    job = enqueue(pdf, priority=3, reason="test")
    assert job.priority == 3
    assert queue_size() == 1
    dequeued = dequeue()
    assert dequeued.pdf_path == pdf
    assert queue_size() == 0


def test_priority_order(tmp_path):
    low = tmp_path / "low.pdf"
    high = tmp_path / "high.pdf"
    low.write_bytes(b"%PDF")
    high.write_bytes(b"%PDF")
    enqueue(low, priority=5)
    enqueue(high, priority=1)
    first = dequeue()
    assert first.priority == 1


def test_compute_priority_course_assigned():
    p, reason = compute_priority(EnqueueContext(course_assigned=True))
    assert p == 1
    assert "course" in reason.lower()


def test_compute_priority_accommodation():
    p, _ = compute_priority(EnqueueContext(accommodation_request=True))
    assert p == 2


def test_compute_priority_form():
    p, reason = compute_priority(EnqueueContext(doc_type=DocType.FORM))
    assert p == 4


def test_dequeue_empty_raises():
    with pytest.raises(IndexError):
        dequeue()


def test_peek_all_non_destructive(tmp_path):
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF")
    enqueue(pdf, priority=2)
    assert len(peek_all()) == 1
    assert queue_size() == 1
