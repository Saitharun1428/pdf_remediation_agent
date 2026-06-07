"""
Simple sequential pipeline runner.

Runs the full agent chain: Triage -> OCR (if needed) -> Alt Text -> Tagging -> Verification.
"""

from __future__ import annotations

from pathlib import Path
from typing import Union

from agents.alttext_agent import describe_images
from agents.ocr_agent import run_ocr
from agents.tagging_agent import tag_document
from agents.triage_agent import triage
from agents.verification_agent import verify
from models.schemas import PipelineState, RouteTo


PathLike = Union[str, Path]


def run_pipeline(
    pdf_path: PathLike,
    *,
    use_llm: bool = True,
    ocr_engine: str = "tesseract",
    output_path: Path | None = None,
) -> PipelineState:
    """Run as many pipeline stages as are currently implemented."""
    pdf_path = Path(pdf_path)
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

    ocr_result = None
    if route == RouteTo.OCR_PIPELINE.value:
        try:
            state.ocr = run_ocr(pdf_path, engine=ocr_engine)  # type: ignore[arg-type]
            ocr_result = state.ocr
        except Exception as exc:  # noqa: BLE001
            state.errors.append(f"OCR agent failed: {exc!r}")
            return state

        if state.ocr.escalated:
            state.errors.append(
                f"OCR escalated to human review: {state.ocr.escalation_reason}"
            )
            return state

    # Alt text (all routes that proceed to tagging)
    if route in (
        RouteTo.OCR_PIPELINE.value,
        RouteTo.TAG_PIPELINE.value,
        RouteTo.FORM_PIPELINE.value,
    ):
        try:
            state.alt_text = describe_images(pdf_path, use_llm=use_llm)
        except Exception as exc:  # noqa: BLE001
            state.errors.append(f"Alt-text agent failed: {exc!r}")
            return state

        # Tagging
        try:
            if output_path is None:
                output_path = pdf_path.with_name(f"{pdf_path.stem}_tagged.pdf")
            state.tagged = tag_document(
                pdf_path,
                ocr_result=ocr_result,
                alt_text=state.alt_text,
                output_path=output_path,
            )
        except Exception as exc:  # noqa: BLE001
            state.errors.append(f"Tagging agent failed: {exc!r}")
            return state

        # Verification on the tagged output
        try:
            verify_path = state.tagged.output_pdf if state.tagged else str(pdf_path)
            state.verification = verify(verify_path)
            if state.verification.decision == "human_review":
                state.errors.append(
                    f"Verification score {state.verification.score}/100 — "
                    "routed to human review."
                )
        except Exception as exc:  # noqa: BLE001
            state.errors.append(f"Verification agent failed: {exc!r}")
            return state

    return state


__all__ = ["run_pipeline"]
