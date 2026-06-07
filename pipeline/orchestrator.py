"""
Simple sequential pipeline runner.

Week 2: runs Triage → OCR when routed to ``ocr_pipeline``.
Later weeks add Tagging, Alt Text, and Verification.
"""

from __future__ import annotations

from pathlib import Path
from typing import Union

from agents.ocr_agent import run_ocr
from agents.triage_agent import triage
from models.schemas import PipelineState, RouteTo


PathLike = Union[str, Path]


def run_pipeline(
    pdf_path: PathLike,
    *,
    use_llm: bool = True,
    ocr_engine: str = "tesseract",
) -> PipelineState:
    """Run as many pipeline stages as are currently implemented."""
    state = PipelineState(source_pdf=str(pdf_path))

    try:
        state.triage = triage(pdf_path, use_llm=use_llm)
    except FileNotFoundError as exc:
        state.errors.append(str(exc))
        return state
    except Exception as exc:  # noqa: BLE001
        state.errors.append(f"Triage agent failed: {exc!r}")
        return state

    route = state.triage.route_to

    if route == RouteTo.HUMAN_ESCALATION.value:
        state.errors.append(
            "Routed to human review: "
            f"{state.triage.escalation_reason or 'unspecified reason'}"
        )
        return state

    if route == RouteTo.OCR_PIPELINE.value:
        try:
            state.ocr = run_ocr(pdf_path, engine=ocr_engine)  # type: ignore[arg-type]
        except Exception as exc:  # noqa: BLE001
            state.errors.append(f"OCR agent failed: {exc!r}")
            return state

        if state.ocr.escalated:
            state.errors.append(
                f"OCR escalated to human review: {state.ocr.escalation_reason}"
            )
            return state

    # Week 3+: Tagging, Alt Text, Verification for tag_pipeline / form_pipeline

    return state


__all__ = ["run_pipeline"]
