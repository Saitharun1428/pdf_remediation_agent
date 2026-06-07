"""
Agent 4 — Alt Text (Vision).

STATUS: Stub (Week 3 deliverable).

For every non-decorative image in the PDF:
  1. Extract the image and its surrounding paragraph context (the
     paragraph immediately before and immediately after the figure).
  2. Send image + context to Claude Vision.
  3. Classify the image:
        - decorative      -> alt_text=""  (tag as <Artifact>)
        - photograph      -> describe relevant academic content
        - graph_chart     -> read axes, identify trend, narrate data
        - diagram         -> describe structure and relationships
        - equation        -> convert to MathML / LaTeX description
  4. Return an `AltTextResult` listing every image plus token usage and
     estimated cost (so the dashboard can surface spend per document).

The differentiator vs naive captioning: surrounding-paragraph context is
ALWAYS read before writing the alt text. That turns "A bar chart" into
"Bar chart showing university enrollment by department 2018-2023..."
"""

from __future__ import annotations

from pathlib import Path
from typing import Union

from models.schemas import AltTextResult


PathLike = Union[str, Path]


def describe_images(
    pdf_path: PathLike,
    *,
    use_llm: bool = True,
) -> AltTextResult:
    """Produce context-aware alt text for every image in the PDF."""
    raise NotImplementedError("Alt-text agent is the Week 3 deliverable.")


__all__ = ["describe_images"]
