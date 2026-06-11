"""
Inter-agent data contracts.

These Pydantic v2 models define the exact JSON shape that flows between the
five agents in the pipeline. Locking them down now (even for agents that are
still stubs) means later weeks slot in without ambiguity.

Naming follows the project brief verbatim wherever possible so that the JSON
emitted at the boundary matches the spec.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Agent 1 — Triage
# ---------------------------------------------------------------------------


class DocType(str, Enum):
    SCANNED_IMAGE = "scanned_image"
    BORN_DIGITAL = "born_digital"
    FORM = "form"
    COMPLEX = "complex"


class RouteTo(str, Enum):
    OCR_PIPELINE = "ocr_pipeline"
    TAG_PIPELINE = "tag_pipeline"
    FORM_PIPELINE = "form_pipeline"
    HUMAN_ESCALATION = "human_escalation"


class TriageResult(BaseModel):
    """Output of Agent 1 — matches the JSON schema in the project brief."""

    model_config = ConfigDict(use_enum_values=True)

    doc_type: DocType
    complexity_score: int = Field(ge=1, le=5)
    has_tables: bool
    has_images: bool
    is_multi_column: bool
    estimated_processing_time: str = Field(
        description="Human-readable estimate, e.g. '12s' or '2m 30s'."
    )
    route_to: RouteTo
    escalation_reason: Optional[str] = None

    # Internal signals — useful for debugging and tests. Not part of the
    # public spec but harmless to ship.
    page_count: int = Field(default=0, ge=0)
    scan_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    used_llm_verifier: bool = False


# ---------------------------------------------------------------------------
# Agent 2 — OCR + Text Extraction
# ---------------------------------------------------------------------------


class BoundingBox(BaseModel):
    """Pixel-space bbox: (x0, y0) is top-left, (x1, y1) is bottom-right."""

    x0: float
    y0: float
    x1: float
    y1: float
    page: int = Field(ge=0)


class OCRBlock(BaseModel):
    """One coherent text region (paragraph, heading candidate, table cell)."""

    text: str
    bbox: BoundingBox
    confidence: float = Field(ge=0.0, le=1.0)
    font_size: Optional[float] = None
    is_bold: bool = False
    rotation: int = 0


class OCRResult(BaseModel):
    """Output of Agent 2."""

    source_pdf: str
    blocks: list[OCRBlock] = Field(default_factory=list)
    page_count: int = Field(ge=0)
    avg_confidence: float = Field(ge=0.0, le=1.0)
    low_confidence_page_ratio: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Fraction of pages where confidence dropped below 0.85.",
    )
    engine: Literal["tesseract", "textract"] = "tesseract"
    escalated: bool = False
    escalation_reason: Optional[str] = None


# ---------------------------------------------------------------------------
# Agent 3 — Structure Tagging
# ---------------------------------------------------------------------------


# PDF/UA tag names — kept as a Literal so typos surface at type-check time.
StructureTagName = Literal[
    "H1", "H2", "H3", "H4", "H5", "H6",
    "P", "L", "LI", "Lbl", "LBody",
    "Table", "TR", "TH", "TD",
    "Figure", "Caption",
    "Artifact",
    "Link",
    "TOC", "TOCI",
]


class StructureTag(BaseModel):
    """One node in the logical structure tree."""

    name: StructureTagName
    text: Optional[str] = None
    bbox: Optional[BoundingBox] = None
    children: list["StructureTag"] = Field(default_factory=list)
    alt_text: Optional[str] = None  # only for <Figure>
    lang: Optional[str] = None
    scope: Optional[Literal["Column", "Row", "Both"]] = Field(
        default=None,
        description="Header scope — only meaningful for <TH> cells.",
    )


class TaggedDocument(BaseModel):
    """Output of Agent 3."""

    source_pdf: str
    output_pdf: str
    structure: list[StructureTag] = Field(default_factory=list)
    reading_order_ok: bool = True
    reading_order_warnings: list[str] = Field(default_factory=list)


# Pydantic v2: forward refs for self-referential models
StructureTag.model_rebuild()


# ---------------------------------------------------------------------------
# Agent 4 — Alt Text (Vision)
# ---------------------------------------------------------------------------


class ImageKind(str, Enum):
    DECORATIVE = "decorative"
    PHOTOGRAPH = "photograph"
    GRAPH_CHART = "graph_chart"
    DIAGRAM = "diagram"
    EQUATION = "equation"


class ImageDescription(BaseModel):
    """Alt text + classification for a single image in the PDF."""

    page: int = Field(ge=0)
    image_index: int = Field(ge=0)
    kind: ImageKind
    alt_text: str = Field(
        description="Empty string if kind == decorative; the image is then "
                    "tagged as <Artifact> instead of <Figure>."
    )
    mathml: Optional[str] = None  # only for equations
    surrounding_context_used: bool = False
    bbox: Optional[BoundingBox] = Field(
        default=None,
        description="Placement rect on the page. Lets the tagging agent "
                    "match descriptions geometrically: indexes drift when "
                    "the two agents enumerate different working copies.",
    )


class AltTextResult(BaseModel):
    """Output of Agent 4."""

    source_pdf: str
    descriptions: list[ImageDescription] = Field(default_factory=list)
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    estimated_cost_usd: float = 0.0


# ---------------------------------------------------------------------------
# Agent 5 — Verification
# ---------------------------------------------------------------------------


class Severity(str, Enum):
    CRITICAL = "critical"
    MAJOR = "major"
    MINOR = "minor"
    INFO = "info"


class WCAGIssue(BaseModel):
    """One failed (or warned) WCAG 2.1 AA check."""

    rule_id: str = Field(description="e.g. 'WCAG-1.1.1' or 'PDFUA-7.3'.")
    description: str
    severity: Severity
    page: Optional[int] = None
    location_hint: Optional[str] = None
    auto_fixable: bool = False


class VerificationReport(BaseModel):
    """Output of Agent 5 — drives auto-publish vs human-review routing."""

    source_pdf: str
    score: int = Field(ge=0, le=100)
    issues: list[WCAGIssue] = Field(default_factory=list)
    passed_checks: list[str] = Field(default_factory=list)
    decision: Literal["auto_publish", "auto_fix_retry", "human_review"]
    estimated_fix_minutes: Optional[int] = None
    work_order_markdown: Optional[str] = Field(
        default=None,
        description="Pre-filled human work order when decision == 'human_review'.",
    )


# ---------------------------------------------------------------------------
# Pipeline-level state object (Week 5: feeds LangGraph)
# ---------------------------------------------------------------------------


class FormFixResult(BaseModel):
    """Output of the form-field remediation step (form_pipeline route)."""

    source_pdf: str
    fields_total: int = 0
    tooltips_added: int = 0
    tab_order_pages: int = 0
    field_names: list[str] = Field(default_factory=list)


class PipelineState(BaseModel):
    """The blob that flows through the orchestrator. Each agent fills in one
    slot. Optional fields mean 'this agent hasn't run yet'."""

    source_pdf: str
    triage: Optional[TriageResult] = None
    ocr: Optional[OCRResult] = None
    form_fix: Optional[FormFixResult] = None
    tagged: Optional[TaggedDocument] = None
    alt_text: Optional[AltTextResult] = None
    verification: Optional[VerificationReport] = None
    errors: list[str] = Field(default_factory=list)
