"""
External veraPDF PDF/UA-1 cross-check (PLAN Week 6, item 3).

Runs only when a `verapdf` binary is on PATH *and* Ghostscript is
available for the font-embedding pre-pass — without Ghostscript the
Base-14 test fixtures cannot be made compliant and the failure would
say nothing about regressions. CI machines without the binaries skip.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from dotenv import load_dotenv

from agents.tagging_agent import tag_document
from tools.font_embedder import ghostscript_cmd

load_dotenv()  # GHOSTSCRIPT_CMD may live in .env rather than the shell

VERAPDF = shutil.which("verapdf")

needs_binaries = pytest.mark.skipif(
    VERAPDF is None or ghostscript_cmd() is None,
    reason="veraPDF and Ghostscript binaries required",
)


def _verapdf_ua1(pdf: Path) -> tuple[bool, list[str]]:
    proc = subprocess.run(
        [VERAPDF, "--flavour", "ua1", "--format", "json", str(pdf)],
        capture_output=True,
        text=True,
        timeout=300,
    )
    data = json.loads(proc.stdout)
    result = data["report"]["jobs"][0]["validationResult"]
    if isinstance(result, list):
        result = result[0]
    failed = [
        f"{rule['clause']}/{rule['testNumber']}: {rule['description'][:80]}"
        for rule in result.get("details", {}).get("ruleSummaries", [])
    ]
    return bool(result.get("compliant")), failed


@needs_binaries
def test_tagged_born_digital_is_ua1_compliant(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(born_digital_pdf, output_path=output)
    compliant, failed = _verapdf_ua1(output)
    assert compliant, failed


@needs_binaries
def test_tagged_two_column_is_ua1_compliant(two_column_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(two_column_pdf, output_path=output)
    compliant, failed = _verapdf_ua1(output)
    assert compliant, failed
