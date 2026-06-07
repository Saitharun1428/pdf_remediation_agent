"""
AWS Textract client wrapper.

STATUS: Stub — requires AWS credentials and boto3 (not installed by default).

When implemented, this will be the production OCR engine for scanned academic
content. Until then, use ``engine='tesseract'`` in ``run_ocr()``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Union

from models.schemas import OCRResult


PathLike = Union[str, Path]


def extract(
    pdf_path: PathLike,
    *,
    region: str = "us-east-1",
    confidence_threshold: float = 0.85,
) -> OCRResult:
    """Extract text via AWS Textract (not yet implemented)."""
    has_creds = bool(
        os.getenv("AWS_ACCESS_KEY_ID", "").strip()
        and os.getenv("AWS_SECRET_ACCESS_KEY", "").strip()
    )
    if not has_creds:
        raise RuntimeError(
            "AWS Textract requires AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY "
            "in .env. For local development, use engine='tesseract' instead."
        )
    raise NotImplementedError(
        "AWS Textract integration is planned for a future release. "
        "Use engine='tesseract' for now."
    )


__all__ = ["extract"]
