"""
Ingestion constraint guard.

Every uploaded document passes through ``validate_upload`` before it may
enter the pipeline. Each constraint maps to a real failure mode observed
in PDF remediation work:

- **not-a-PDF** — wrong file type or renamed extension (magic-byte check)
- **empty / truncated** — zero-byte or cut-off uploads
- **corrupt** — files that no PDF parser can open
- **encrypted / password-protected** — cannot be remediated without the
  password; assistive-technology extraction may also be forbidden
- **zero pages** — structurally valid but empty documents
- **oversized** — protects the service from disk/memory exhaustion
- **page-count cap** — keeps single jobs inside a predictable time/cost
  budget; large documents should be split or batch-scheduled
- **unsafe filename** — path traversal (``../``), null bytes, control
  characters

The guard never mutates the file. It returns a structured verdict the API
turns into either an HTTP 4xx (reject) or a queue entry.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Union

import pikepdf

PathLike = Union[str, Path]

# Defaults — overridable per call so deployments can tune them.
MAX_FILE_BYTES = 100 * 1024 * 1024   # 100 MB
MAX_PAGES = 500

_PDF_MAGIC = b"%PDF-"
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._ \-()]")


@dataclass
class UploadVerdict:
    ok: bool
    reason: Optional[str] = None          # human-readable rejection reason
    code: Optional[str] = None            # machine code, e.g. "encrypted"
    page_count: int = 0
    file_bytes: int = 0
    encrypted: bool = False
    warnings: list[str] = field(default_factory=list)


def sanitize_filename(name: str) -> str:
    """Strip directories, control characters, and shell-hostile characters.

    ``../../etc/passwd.pdf`` becomes ``passwd.pdf``; an empty or fully
    hostile name becomes ``upload.pdf``.
    """
    base = Path(name.replace("\\", "/")).name  # drop any directory parts
    base = base.replace("\x00", "")
    base = "".join(c for c in base if c.isprintable())
    base = _SAFE_NAME_RE.sub("_", base).strip(" .")
    if not base or base.lower() in {".pdf", "pdf"}:
        base = "upload.pdf"
    if not base.lower().endswith(".pdf"):
        base += ".pdf"
    # Keep names comfortably inside filesystem limits.
    if len(base) > 150:
        stem, ext = base[:-4], base[-4:]
        base = stem[:146] + ext
    return base


def validate_upload(
    path: PathLike,
    *,
    max_bytes: int = MAX_FILE_BYTES,
    max_pages: int = MAX_PAGES,
) -> UploadVerdict:
    """Run every ingestion constraint against a file already on disk."""
    path = Path(path)

    if not path.exists():
        return UploadVerdict(ok=False, code="missing", reason="File not found.")

    size = path.stat().st_size
    if size == 0:
        return UploadVerdict(
            ok=False, code="empty", reason="Uploaded file is empty (0 bytes).",
            file_bytes=0,
        )
    if size > max_bytes:
        return UploadVerdict(
            ok=False, code="too_large",
            reason=f"File is {size / 1e6:.1f} MB; the limit is "
                   f"{max_bytes / 1e6:.0f} MB. Split the document and retry.",
            file_bytes=size,
        )

    with path.open("rb") as fh:
        head = fh.read(1024)
    if _PDF_MAGIC not in head:
        return UploadVerdict(
            ok=False, code="not_pdf",
            reason="File is not a PDF (missing %PDF header).",
            file_bytes=size,
        )

    encrypted = False
    try:
        with pikepdf.open(str(path)) as pdf:
            encrypted = pdf.is_encrypted
            page_count = len(pdf.pages)
    except pikepdf.PasswordError:
        return UploadVerdict(
            ok=False, code="encrypted",
            reason="PDF is password-protected. Remove the password and "
                   "re-upload, or send it to manual remediation with the "
                   "password.",
            file_bytes=size, encrypted=True,
        )
    except Exception as exc:  # noqa: BLE001 — any parse failure = corrupt
        return UploadVerdict(
            ok=False, code="corrupt",
            reason=f"PDF could not be parsed ({type(exc).__name__}). The "
                   "file is corrupt or truncated.",
            file_bytes=size,
        )

    if page_count == 0:
        return UploadVerdict(
            ok=False, code="zero_pages",
            reason="PDF contains no pages.",
            file_bytes=size, page_count=0,
        )
    if page_count > max_pages:
        return UploadVerdict(
            ok=False, code="too_many_pages",
            reason=f"PDF has {page_count} pages; the per-job limit is "
                   f"{max_pages}. Split the document and retry.",
            file_bytes=size, page_count=page_count,
        )

    verdict = UploadVerdict(
        ok=True, page_count=page_count, file_bytes=size, encrypted=encrypted
    )
    if encrypted:
        # Opened without a password (owner-encrypted only). Remediation can
        # proceed but the permission flags may forbid AT extraction.
        verdict.warnings.append(
            "Document is owner-encrypted; verify accessibility permission "
            "flags after remediation."
        )
    return verdict


__all__ = [
    "UploadVerdict",
    "validate_upload",
    "sanitize_filename",
    "MAX_FILE_BYTES",
    "MAX_PAGES",
]
