"""
Simple sequential pipeline runner.

Runs the full agent chain:
Triage -> OCR (if scanned) -> Form fix (if form) -> Alt Text -> Tagging -> Verification.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Union

from agents.alttext_agent import describe_images
from agents.ocr_agent import run_ocr
from agents.tagging_agent import tag_document
from agents.triage_agent import triage
from agents.verification_agent import verify
from models.schemas import FormFixResult, PipelineState, RouteTo
from tools.form_fixer import fix_form_fields
from tools.text_layer import add_text_layer


PathLike = Union[str, Path]


def run_pipeline(
    pdf_path: PathLike,
    *,
    use_llm: bool = True,
    ocr_engine: str = "tesseract",
    output_path: Path | None = None,
    title: str | None = None,
    lang: str | None = None,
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

    tagging_input = pdf_path
    _tmp_dir: tempfile.TemporaryDirectory | None = None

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

        # Write the recognised text invisibly into a working copy: an
        # image-only page has no text operators, so without this the
        # tagged output is unreadable by assistive technology no matter
        # what the structure tree says.
        try:
            _tmp_dir = tempfile.TemporaryDirectory(prefix="remediate_")
            text_copy = Path(_tmp_dir.name) / pdf_path.name
            if add_text_layer(pdf_path, text_copy, state.ocr):
                tagging_input = text_copy
        except Exception as exc:  # noqa: BLE001
            state.errors.append(f"OCR text layer failed: {exc!r}")
            return state

    # Form remediation (form route only): tooltips + tab order, applied to a
    # working copy *before* tagging so the tagged output keeps the fixes.
    if route == RouteTo.FORM_PIPELINE.value:
        try:
            _tmp_dir = tempfile.TemporaryDirectory(prefix="formfix_")
            fixed_copy = Path(_tmp_dir.name) / pdf_path.name
            fix_report = fix_form_fields(pdf_path, fixed_copy)
            tagging_input = fixed_copy
            state.form_fix = FormFixResult(
                source_pdf=str(pdf_path),
                fields_total=fix_report.fields_total,
                tooltips_added=fix_report.tooltips_added,
                tab_order_pages=fix_report.tab_order_pages,
                field_names=fix_report.field_names,
            )
        except Exception as exc:  # noqa: BLE001
            state.errors.append(f"Form fixer failed: {exc!r}")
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
                tagging_input,
                ocr_result=ocr_result,
                alt_text=state.alt_text,
                output_path=output_path,
                title=title,
                lang=lang,
                use_llm=use_llm,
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
