"""
Agent 1 — Triage.

Reads a PDF and emits a `TriageResult` describing what kind of document
it is and which downstream pipeline should handle it.

Two-phase classification:
  1. Heuristic phase — fast, free, deterministic. Uses signals from
     `tools.pdf_parser.extract_features()`. Sufficient for the vast
     majority of documents.
  2. Optional Gemini verifier — only runs when `use_llm=True` AND
     an API key is configured AND the heuristic confidence is in the
     ambiguous middle band (0.35..0.85 scan score). Sends the first page
     text and asks Gemini to confirm or override the routing decision.
     Adds ~$0.0003 per PDF on paid tier; $0 on free tier.

Design choice: the heuristic path NEVER calls the network and NEVER fails
because Gemini is unavailable. That keeps Week 1 fully functional with
zero credentials.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional, Union

from models.schemas import DocType, RouteTo, TriageResult
from tools import llm_client
from tools.pdf_parser import PdfFeatures, extract_features


PathLike = Union[str, Path]


# ---------------------------------------------------------------------------
# Heuristic classification
# ---------------------------------------------------------------------------


def _format_time(seconds: float) -> str:
    """Render seconds as a short human string like '12s' or '2m 30s'."""
    seconds = max(1, int(round(seconds)))
    if seconds < 60:
        return f"{seconds}s"
    minutes, sec = divmod(seconds, 60)
    return f"{minutes}m {sec}s" if sec else f"{minutes}m"


def _estimate_processing_seconds(feats: PdfFeatures, doc_type: DocType) -> float:
    """Very rough wall-clock estimate so the dashboard has something to show."""
    per_page = {
        DocType.BORN_DIGITAL: 0.5,
        DocType.FORM: 1.0,
        DocType.SCANNED_IMAGE: 4.0,   # OCR is the slow path
        DocType.COMPLEX: 6.0,
    }[doc_type]
    return max(per_page, feats.page_count * per_page)


def _complexity_score(feats: PdfFeatures, doc_type: DocType) -> int:
    """Pack a few signals into a 1..5 difficulty score."""
    score = 1
    if feats.is_multi_column:
        score += 1
    if feats.has_tables:
        score += 1
    if feats.image_count > 5:
        score += 1
    if doc_type == DocType.SCANNED_IMAGE:
        score += 1
    if doc_type == DocType.COMPLEX:
        score = max(score, 4)
    return max(1, min(score, 5))


def _classify_heuristic(feats: PdfFeatures) -> tuple[DocType, RouteTo, Optional[str]]:
    """Pure rule-based routing — no network, deterministic.

    Decision order matters: forms beat scans beat complex beat plain prose.
    """
    # 1. Forms — interactive fields override everything else.
    if feats.has_acroform:
        return DocType.FORM, RouteTo.FORM_PIPELINE, None

    # 2. High-confidence scans go straight to OCR.
    if feats.scan_confidence >= 0.85:
        return DocType.SCANNED_IMAGE, RouteTo.OCR_PIPELINE, None

    # 3. Ambiguous middle band — we know the heuristic is uncertain.
    #    The Gemini verifier (if enabled) can move us out of this branch;
    #    otherwise we escalate to a human review queue with a clear reason.
    if 0.5 <= feats.scan_confidence < 0.85:
        return (
            DocType.SCANNED_IMAGE,
            RouteTo.HUMAN_ESCALATION,
            f"Uncertain scan quality (confidence {feats.scan_confidence:.2f}); "
            "low text density combined with high image coverage.",
        )

    # 4. Born-digital, but complex layout (multi-column / tables / many images)
    #    is routed as 'complex' so a heavier tagging pass can handle it.
    if feats.is_multi_column or feats.has_tables or feats.image_count > 5:
        return DocType.COMPLEX, RouteTo.TAG_PIPELINE, None

    # 5. Default: born-digital prose.
    return DocType.BORN_DIGITAL, RouteTo.TAG_PIPELINE, None


# ---------------------------------------------------------------------------
# Optional Gemini verifier
# ---------------------------------------------------------------------------


_VERIFIER_SYSTEM_PROMPT = """\
You are a PDF accessibility triage assistant. You will be given a short text
snippet from the first page of a PDF plus a list of detected features.
Your job is to confirm or override the heuristic classification.

Respond ONLY with a compact JSON object of the form:
{
  "doc_type": "scanned_image" | "born_digital" | "form" | "complex",
  "route_to": "ocr_pipeline" | "tag_pipeline" | "form_pipeline" | "human_escalation",
  "reason": "<one short sentence>"
}
"""


def _verify_with_llm(
    feats: PdfFeatures,
    first_page_text: str,
    heuristic_doc_type: DocType,
    heuristic_route: RouteTo,
) -> Optional[tuple[DocType, RouteTo, str]]:
    """Ask Gemini to confirm/override. Returns None on any failure
    so the caller can fall back to the heuristic verdict."""
    snippet = (first_page_text or "")[:1500]
    user_prompt = (
        "Detected features:\n"
        f"  page_count: {feats.page_count}\n"
        f"  has_text_layer: {feats.has_text_layer}\n"
        f"  text_layer_ratio: {feats.text_layer_ratio:.3f}\n"
        f"  image_area_ratio: {feats.image_area_ratio:.3f}\n"
        f"  image_count: {feats.image_count}\n"
        f"  has_tables: {feats.has_tables}\n"
        f"  is_multi_column: {feats.is_multi_column}\n"
        f"  scan_confidence: {feats.scan_confidence:.3f}\n"
        f"  has_acroform: {feats.has_acroform}\n\n"
        f"Heuristic guess: doc_type={heuristic_doc_type.value}, "
        f"route_to={heuristic_route.value}\n\n"
        "First page text snippet (may be empty for scans):\n"
        f"---\n{snippet}\n---"
    )

    try:
        response = llm_client.complete(
            prompt=user_prompt,
            system=_VERIFIER_SYSTEM_PROMPT,
            max_tokens=200,
            json_mode=True,
        )
        raw = response.text.strip()
        if raw.startswith("```"):
            raw = raw.strip("`")
            if raw.lower().startswith("json"):
                raw = raw[4:]
        data = json.loads(raw)
        return (
            DocType(data["doc_type"]),
            RouteTo(data["route_to"]),
            str(data.get("reason", "")).strip() or "Gemini verifier confirmed.",
        )
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def triage(
    pdf_path: PathLike,
    *,
    use_llm: bool = True,
    sample_pages: int = 3,
) -> TriageResult:
    """Classify a PDF and return a `TriageResult`.

    Parameters
    ----------
    pdf_path : str | Path
        Path to the input PDF.
    use_llm : bool, default True
        If False, the Gemini verifier is never invoked even when an API
        key is present. Useful for offline / `--dry-run` mode.
    sample_pages : int, default 3
        How many pages from the front of the PDF to inspect.
    """
    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    started = time.perf_counter()
    feats = extract_features(pdf_path, sample_pages=sample_pages)

    doc_type, route_to, escalation_reason = _classify_heuristic(feats)
    used_llm = False

    # Gemini verifier runs only in the ambiguous middle band where the
    # heuristic just admitted it isn't sure.
    in_ambiguous_band = 0.35 <= feats.scan_confidence < 0.85
    if use_llm and in_ambiguous_band and llm_client.is_available():
        import fitz
        with fitz.open(str(pdf_path)) as doc:
            first_page_text = doc[0].get_text("text") if doc.page_count else ""
        verified = _verify_with_llm(feats, first_page_text, doc_type, route_to)
        if verified is not None:
            doc_type, route_to, escalation_reason = verified
            used_llm = True

    estimated_seconds = _estimate_processing_seconds(feats, doc_type)
    elapsed = time.perf_counter() - started

    if route_to != RouteTo.HUMAN_ESCALATION:
        escalation_reason = None

    return TriageResult(
        doc_type=doc_type,
        complexity_score=_complexity_score(feats, doc_type),
        has_tables=feats.has_tables,
        has_images=feats.image_count > 0,
        is_multi_column=feats.is_multi_column,
        estimated_processing_time=_format_time(estimated_seconds + elapsed),
        route_to=route_to,
        escalation_reason=escalation_reason,
        page_count=feats.page_count,
        scan_confidence=round(feats.scan_confidence, 3),
        used_llm_verifier=used_llm,
    )


__all__ = ["triage"]
