"""
Pikepdf-based tag writer.

STATUS: Stub (Week 5 deliverable).

Will translate a `TaggedDocument` structure tree into real PDF /StructTreeRoot
objects using pikepdf, including:
  - role mapping registration
  - /MarkInfo /Marked true
  - /Lang on the catalog
  - /ParentTree wiring so screen readers find each marked content sequence
"""

from __future__ import annotations

from pathlib import Path
from typing import Union

from models.schemas import TaggedDocument


PathLike = Union[str, Path]


def write_tagged_pdf(
    source_pdf: PathLike,
    tagged: TaggedDocument,
    output_pdf: PathLike,
) -> None:
    raise NotImplementedError("Tag writer is the Week 5 deliverable.")


__all__ = ["write_tagged_pdf"]
