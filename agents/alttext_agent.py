"""
Agent 4 — Alt Text (Vision).

For every non-decorative image in the PDF:
  1. Extract the image and its surrounding paragraph context.
  2. Send image + context to Gemini Vision.
  3. Classify and describe the image.
  4. Return an ``AltTextResult`` with token usage and cost.
"""

from __future__ import annotations

import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Union

import fitz  # PyMuPDF
from PIL import Image

from models.schemas import (
    AltTextResult,
    BoundingBox,
    ImageDescription,
    ImageKind,
)
from tools import llm_client


PathLike = Union[str, Path]

DECORATIVE_AREA_RATIO = 0.02  # image covers < 2% of page -> likely decorative
MIN_MEANINGFUL_AREA_RATIO = 0.05

_VISION_SYSTEM_PROMPT = """\
You are an accessibility specialist writing alt text for academic PDFs.
Given an image and its surrounding paragraph context, classify the image and
write concise, context-aware alt text.

Respond ONLY with JSON:
{
  "kind": "decorative" | "photograph" | "graph_chart" | "diagram" | "equation",
  "alt_text": "<description or empty string if decorative>",
  "mathml": "<optional MathML/LaTeX description for equations, else null>"
}

Rules:
- Read the surrounding context BEFORE describing the image.
- decorative: logos, borders, purely visual flourishes -> alt_text=""
- graph_chart: read axes, identify trends, narrate key data points
- Keep alt text under 250 characters unless the image is a complex chart.
"""


@dataclass(frozen=True)
class _ExtractedImage:
    page: int
    image_index: int
    png_bytes: bytes
    rect: fitz.Rect
    area_ratio: float
    context_before: str
    context_after: str


def _page_area(page: fitz.Page) -> float:
    return max(page.rect.width * page.rect.height, 1.0)


def _block_text(block: dict) -> str:
    if block.get("type") != 0:
        return ""
    parts: list[str] = []
    for line in block.get("lines", []):
        for span in line.get("spans", []):
            text = (span.get("text") or "").strip()
            if text:
                parts.append(text)
    return " ".join(parts).strip()


def _collect_text_blocks(page: fitz.Page) -> list[tuple[float, float, str]]:
    """Return (y_mid, x0, text) for each text block on the page."""
    blocks: list[tuple[float, float, str]] = []
    for block in page.get_text("dict").get("blocks", []):
        text = _block_text(block)
        if not text:
            continue
        bbox = block.get("bbox", (0, 0, 0, 0))
        y_mid = (bbox[1] + bbox[3]) / 2.0
        blocks.append((y_mid, bbox[0], text))
    blocks.sort(key=lambda item: (item[0], item[1]))
    return blocks


def _surrounding_context(page: fitz.Page, img_rect: fitz.Rect) -> tuple[str, str]:
    """Return the nearest text block above and below the image."""
    img_y_mid = (img_rect.y0 + img_rect.y1) / 2.0
    blocks = _collect_text_blocks(page)

    before = ""
    after = ""
    for y_mid, _x0, text in blocks:
        if y_mid < img_y_mid - 5:
            before = text
        elif y_mid > img_y_mid + 5 and not after:
            after = text
            break
    return before, after


def _image_to_png_bytes(doc: fitz.Document, xref: int) -> bytes:
    extracted = doc.extract_image(xref)
    raw = extracted["image"]
    ext = extracted.get("ext", "png")
    if ext in {"png", "jpeg", "jpg"}:
        try:
            img = Image.open(io.BytesIO(raw))
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="PNG")
            return buf.getvalue()
        except Exception:
            pass
    # Fallback: render via pixmap
    pix = fitz.Pixmap(doc, xref)
    if pix.n - pix.alpha > 3:
        pix = fitz.Pixmap(fitz.csRGB, pix)
    return pix.tobytes("png")


def _extract_images(pdf_path: Path) -> list[_ExtractedImage]:
    images: list[_ExtractedImage] = []
    with fitz.open(str(pdf_path)) as doc:
        for page_index in range(doc.page_count):
            page = doc[page_index]
            page_area = _page_area(page)
            seen_xrefs: set[int] = set()
            img_idx = 0
            for img_info in page.get_images(full=True):
                xref = img_info[0]
                if xref in seen_xrefs:
                    continue
                seen_xrefs.add(xref)
                rects = page.get_image_rects(xref)
                if not rects:
                    continue
                rect = rects[0]
                area_ratio = (rect.width * rect.height) / page_area
                try:
                    png_bytes = _image_to_png_bytes(doc, xref)
                except Exception:
                    continue
                ctx_before, ctx_after = _surrounding_context(page, rect)
                images.append(
                    _ExtractedImage(
                        page=page_index,
                        image_index=img_idx,
                        png_bytes=png_bytes,
                        rect=rect,
                        area_ratio=area_ratio,
                        context_before=ctx_before,
                        context_after=ctx_after,
                    )
                )
                img_idx += 1
    return images


def _bbox_of(img: _ExtractedImage) -> BoundingBox:
    return BoundingBox(
        x0=img.rect.x0,
        y0=img.rect.y0,
        x1=img.rect.x1,
        y1=img.rect.y1,
        page=img.page,
    )


def _heuristic_describe(img: _ExtractedImage) -> ImageDescription:
    """Offline fallback when no LLM key is available."""
    if img.area_ratio < DECORATIVE_AREA_RATIO:
        return ImageDescription(
            page=img.page,
            image_index=img.image_index,
            kind=ImageKind.DECORATIVE,
            alt_text="",
            surrounding_context_used=bool(img.context_before or img.context_after),
            bbox=_bbox_of(img),
        )

    context = " ".join(filter(None, [img.context_before, img.context_after])).lower()
    if any(kw in context for kw in ("chart", "graph", "figure", "plot", "data")):
        kind = ImageKind.GRAPH_CHART
        alt_text = "Chart or graph related to the surrounding text."
    elif any(kw in context for kw in ("diagram", "flow", "structure", "model")):
        kind = ImageKind.DIAGRAM
        alt_text = "Diagram illustrating concepts described in the surrounding text."
    elif any(kw in context for kw in ("equation", "formula", "math")):
        kind = ImageKind.EQUATION
        alt_text = "Mathematical equation referenced in the surrounding text."
    else:
        kind = ImageKind.PHOTOGRAPH
        alt_text = "Image related to the surrounding paragraph content."

    if img.context_before or img.context_after:
        snippet = (img.context_before or img.context_after)[:80]
        alt_text = f"{alt_text} Context: {snippet}"

    return ImageDescription(
        page=img.page,
        image_index=img.image_index,
        kind=kind,
        alt_text=alt_text[:250],
        surrounding_context_used=bool(img.context_before or img.context_after),
        bbox=_bbox_of(img),
    )


def _llm_describe(img: _ExtractedImage) -> Optional[ImageDescription]:
    """Ask Gemini Vision to classify and describe. Returns None on failure."""
    context_parts = []
    if img.context_before:
        context_parts.append(f"Paragraph before:\n{img.context_before[:800]}")
    if img.context_after:
        context_parts.append(f"Paragraph after:\n{img.context_after[:800]}")
    context_block = "\n\n".join(context_parts) or "(no surrounding text found)"

    prompt = (
        f"Page {img.page + 1}, image index {img.image_index}.\n"
        f"Image covers {img.area_ratio:.1%} of the page area.\n\n"
        f"Surrounding context:\n{context_block}"
    )

    try:
        response = llm_client.complete(
            prompt=prompt,
            system=_VISION_SYSTEM_PROMPT,
            max_tokens=400,
            json_mode=True,
            images=[img.png_bytes],
        )
        raw = response.text.strip()
        if raw.startswith("```"):
            raw = raw.strip("`")
            if raw.lower().startswith("json"):
                raw = raw[4:]
        data = json.loads(raw)
        kind = ImageKind(data["kind"])
        alt_text = str(data.get("alt_text", "")).strip()
        if kind == ImageKind.DECORATIVE:
            alt_text = ""
        return ImageDescription(
            page=img.page,
            image_index=img.image_index,
            kind=kind,
            alt_text=alt_text[:500],
            mathml=data.get("mathml"),
            surrounding_context_used=bool(img.context_before or img.context_after),
            bbox=_bbox_of(img),
        ), response
    except Exception:
        return None


def describe_images(
    pdf_path: PathLike,
    *,
    use_llm: bool = True,
) -> AltTextResult:
    """Produce context-aware alt text for every image in the PDF."""
    pdf_path = Path(pdf_path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    extracted = _extract_images(pdf_path)
    descriptions: list[ImageDescription] = []
    total_in = 0
    total_out = 0
    total_cost = 0.0

    llm_enabled = use_llm and llm_client.is_available()

    for img in extracted:
        desc: Optional[ImageDescription] = None
        if llm_enabled:
            result = _llm_describe(img)
            if result is not None:
                desc, response = result
                total_in += response.input_tokens
                total_out += response.output_tokens
                total_cost += response.cost_usd
        if desc is None:
            desc = _heuristic_describe(img)
        descriptions.append(desc)

    return AltTextResult(
        source_pdf=str(pdf_path),
        descriptions=descriptions,
        total_input_tokens=total_in,
        total_output_tokens=total_out,
        estimated_cost_usd=round(total_cost, 6),
    )


__all__ = ["describe_images"]
