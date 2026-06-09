"""
Command-line entry point.

Usage:
    python cli.py triage path/to/file.pdf
    python cli.py triage path/to/file.pdf --dry-run         # never call Gemini
    python cli.py triage path/to/file.pdf --json            # machine-readable
    python cli.py features path/to/file.pdf                 # raw heuristics
    python cli.py ocr path/to/scanned.pdf              # OCR a scanned PDF
    python cli.py pipeline path/to/file.pdf            # triage + OCR if needed
"""

from __future__ import annotations

from pathlib import Path

import typer

from agents.alttext_agent import describe_images
from agents.ocr_agent import run_ocr
from agents.tagging_agent import tag_document
from agents.triage_agent import triage
from agents.verification_agent import verify
from pipeline.orchestrator import run_pipeline
from tools import llm_client, tesseract_engine
from tools.pdf_parser import extract_features


app = typer.Typer(
    add_completion=False,
    help="PDF Accessibility Remediation Agent — CLI",
    no_args_is_help=True,
)


# ---------------------------------------------------------------------------
# Pretty-printers
# ---------------------------------------------------------------------------


def _print_kv(label: str, value: object, width: int = 26) -> None:
    typer.echo(f"  {label.ljust(width)} {value}")


def _print_section(title: str) -> None:
    typer.echo("")
    typer.secho(title, bold=True)
    typer.echo("-" * len(title))


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


@app.command("triage")
def triage_cmd(
    pdf: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True,
                               help="Path to the PDF to triage."),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Heuristics only; never call the Gemini API."
    ),
    as_json: bool = typer.Option(
        False, "--json", help="Print the TriageResult as machine-readable JSON."
    ),
    sample_pages: int = typer.Option(
        3, "--sample-pages", min=1, max=20,
        help="How many pages from the front to inspect.",
    ),
) -> None:
    """Classify a PDF and print the routing decision."""
    result = triage(pdf, use_llm=not dry_run, sample_pages=sample_pages)

    if as_json:
        typer.echo(result.model_dump_json(indent=2))
        return

    _print_section(f"Triage result — {pdf.name}")
    _print_kv("doc_type", result.doc_type)
    _print_kv("route_to", result.route_to)
    _print_kv("complexity_score", f"{result.complexity_score}/5")
    _print_kv("page_count", result.page_count)
    _print_kv("has_images", result.has_images)
    _print_kv("has_tables", result.has_tables)
    _print_kv("is_multi_column", result.is_multi_column)
    _print_kv("scan_confidence", result.scan_confidence)
    _print_kv("estimated_processing_time", result.estimated_processing_time)
    _print_kv("used_llm_verifier", result.used_llm_verifier)
    if result.escalation_reason:
        typer.echo("")
        typer.secho(f"  escalation_reason: {result.escalation_reason}", fg=typer.colors.YELLOW)


@app.command("features")
def features_cmd(
    pdf: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
    sample_pages: int = typer.Option(3, "--sample-pages", min=1, max=20),
) -> None:
    """Dump the raw PDF feature signals (debugging aid)."""
    feats = extract_features(pdf, sample_pages=sample_pages)
    _print_section(f"PDF features — {pdf.name}")
    for field, value in feats.__dict__.items():
        _print_kv(field, value)


@app.command("ocr")
def ocr_cmd(
    pdf: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True,
                              help="Path to the scanned PDF to OCR."),
    engine: str = typer.Option("tesseract", "--engine", help="OCR engine: tesseract or textract."),
    as_json: bool = typer.Option(False, "--json", help="Print OCRResult as JSON."),
    preview: int = typer.Option(5, "--preview", min=0, max=50,
                                help="Show first N text lines (0 to hide)."),
    dpi: int = typer.Option(200, "--dpi", min=72, max=400, help="Render DPI for Tesseract."),
) -> None:
    """Extract text from a scanned PDF with spatial layout preserved."""
    if engine == "tesseract" and not tesseract_engine.is_available():
        typer.secho(
            "Tesseract not found. Install it or set TESSERACT_CMD in .env.\n"
            "  Windows: choco install tesseract\n"
            "  Or: https://github.com/UB-Mannheim/tesseract/wiki",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(code=1)

    result = run_ocr(pdf, engine=engine, dpi=dpi)  # type: ignore[arg-type]

    if as_json:
        typer.echo(result.model_dump_json(indent=2))
        return

    _print_section(f"OCR result — {pdf.name}")
    _print_kv("engine", result.engine)
    _print_kv("page_count", result.page_count)
    _print_kv("block_count", len(result.blocks))
    _print_kv("avg_confidence", result.avg_confidence)
    _print_kv("low_confidence_page_ratio", result.low_confidence_page_ratio)
    _print_kv("escalated", result.escalated)
    if result.escalation_reason:
        typer.secho(f"  escalation_reason: {result.escalation_reason}", fg=typer.colors.YELLOW)

    if preview > 0 and result.blocks:
        typer.echo("")
        typer.secho(f"  First {preview} lines:", bold=True)
        for block in result.blocks[:preview]:
            conf_pct = f"{block.confidence:.0%}"
            typer.echo(f"    p{block.bbox.page + 1} [{conf_pct}] {block.text[:80]}")


@app.command("pipeline")
def pipeline_cmd(
    pdf: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
    dry_run: bool = typer.Option(False, "--dry-run", help="Skip Gemini verifier in triage."),
    ocr_engine: str = typer.Option("tesseract", "--ocr-engine"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Run triage and invoke downstream agents based on routing."""
    state = run_pipeline(pdf, use_llm=not dry_run, ocr_engine=ocr_engine)

    if as_json:
        typer.echo(state.model_dump_json(indent=2))
        return

    _print_section(f"Pipeline — {pdf.name}")
    if state.triage:
        _print_kv("doc_type", state.triage.doc_type)
        _print_kv("route_to", state.triage.route_to)
    if state.ocr:
        _print_kv("ocr_blocks", len(state.ocr.blocks))
        _print_kv("ocr_avg_confidence", state.ocr.avg_confidence)
        _print_kv("ocr_escalated", state.ocr.escalated)
    if state.form_fix:
        _print_kv("form_fields", state.form_fix.fields_total)
        _print_kv("form_tooltips_added", state.form_fix.tooltips_added)
        _print_kv("form_tab_order_pages", state.form_fix.tab_order_pages)
    if state.alt_text:
        _print_kv("alt_text_images", len(state.alt_text.descriptions))
    if state.tagged:
        _print_kv("tagged_output", state.tagged.output_pdf)
        _print_kv("structure_elements", len(state.tagged.structure))
    if state.verification:
        _print_kv("verification_score", f"{state.verification.score}/100")
        _print_kv("decision", state.verification.decision)
    if state.errors:
        typer.echo("")
        for err in state.errors:
            typer.secho(f"  ! {err}", fg=typer.colors.YELLOW)
    if not state.errors:
        typer.secho("  Pipeline stage(s) completed without errors.", fg=typer.colors.GREEN)


@app.command("alttext")
def alttext_cmd(
    pdf: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True,
                               help="Path to the PDF to describe images in."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Heuristics only; skip Gemini Vision."),
    as_json: bool = typer.Option(False, "--json", help="Print AltTextResult as JSON."),
) -> None:
    """Generate context-aware alt text for every image in a PDF."""
    result = describe_images(pdf, use_llm=not dry_run)

    if as_json:
        typer.echo(result.model_dump_json(indent=2))
        return

    _print_section(f"Alt text — {pdf.name}")
    _print_kv("image_count", len(result.descriptions))
    _print_kv("total_input_tokens", result.total_input_tokens)
    _print_kv("total_output_tokens", result.total_output_tokens)
    _print_kv("estimated_cost_usd", f"${result.estimated_cost_usd:.4f}")
    if result.descriptions:
        typer.echo("")
        for desc in result.descriptions:
            typer.echo(f"  p{desc.page + 1} [{desc.kind}] {desc.alt_text[:80] or '(decorative)'}")


@app.command("tag")
def tag_cmd(
    pdf: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True,
                              help="Path to the PDF to tag."),
    output: Path = typer.Option(None, "--output", "-o", help="Output tagged PDF path."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Skip Gemini for alt text."),
    as_json: bool = typer.Option(False, "--json"),
    title: str = typer.Option(None, "--title", help="Document title (defaults to existing metadata or filename)."),
    lang: str = typer.Option(None, "--lang", help="Document language, e.g. en-US (defaults to existing /Lang or en-US)."),
) -> None:
    """Build structure tags and write a tagged PDF."""
    alt = describe_images(pdf, use_llm=not dry_run)
    result = tag_document(pdf, alt_text=alt, output_path=output, title=title, lang=lang)

    if as_json:
        typer.echo(result.model_dump_json(indent=2))
        return

    _print_section(f"Tagged — {pdf.name}")
    _print_kv("output_pdf", result.output_pdf)
    _print_kv("structure_elements", len(result.structure))
    _print_kv("reading_order_ok", result.reading_order_ok)
    if result.reading_order_warnings:
        for w in result.reading_order_warnings:
            typer.secho(f"  ! {w}", fg=typer.colors.YELLOW)


@app.command("verify")
def verify_cmd(
    pdf: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True,
                              help="Path to the tagged PDF to verify."),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Score a PDF against WCAG 2.1 AA and print the verification report."""
    result = verify(pdf)

    if as_json:
        typer.echo(result.model_dump_json(indent=2))
        return

    _print_section(f"Verification — {pdf.name}")
    _print_kv("score", f"{result.score}/100")
    _print_kv("decision", result.decision)
    if result.estimated_fix_minutes:
        _print_kv("estimated_fix_minutes", result.estimated_fix_minutes)
    if result.issues:
        typer.echo("")
        typer.secho("  Issues:", bold=True)
        for issue in result.issues:
            loc = f"p{issue.page} " if issue.page else ""
            typer.echo(f"    {loc}[{issue.severity}] {issue.description}")
    if result.work_order_markdown:
        typer.echo("")
        typer.secho("  Work order:", bold=True)
        typer.echo(result.work_order_markdown)


@app.command("audit")
def audit_cmd(
    pdf: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True,
                              help="Path to the PDF to audit."),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Independent PDF/UA-1 structural audit (machine-checkable ISO 14289 rules)."""
    from tools.pdfua_audit import audit_pdf, format_report

    report = audit_pdf(pdf)

    if as_json:
        import json

        typer.echo(json.dumps(
            {
                "pdf": report.pdf_path,
                "passed": report.passed,
                "findings": [
                    {"rule": f.rule, "severity": f.severity, "message": f.message}
                    for f in report.findings
                ],
            },
            indent=2,
        ))
    else:
        typer.echo(format_report(report))

    raise typer.Exit(code=0 if report.passed else 1)


@app.command("estimate-cost")
def estimate_cost_cmd(
    pdf: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True),
    model: str = typer.Option(llm_client.DEFAULT_MODEL, "--model"),
) -> None:
    """Estimate the per-document Gemini spend for the *full* pipeline.

    Numbers come from the project brief's per-agent token budget and are
    intentionally conservative (rounded up).
    """
    feats = extract_features(pdf)
    pages = max(1, feats.page_count)
    images = max(0, feats.image_count)

    budget = {
        "Triage (Agent 1)": (2_000, 300),
        "Tagging (Agent 3)": (pages * 1_500, pages * 250),
        "Alt text (Agent 4)": (
            images * 3_000 + llm_client.estimate_tokens_from_images(images),
            images * 200,
        ),
        "Verify (Agent 5)": (5_000, 1_000),
    }

    _print_section(f"Estimated Gemini cost — {pdf.name} ({pages} pages, {images} images)")
    total = 0.0
    for stage, (in_tok, out_tok) in budget.items():
        est = llm_client.estimate_cost(in_tok, out_tok, model=model)
        total += est.cost_usd
        typer.echo(f"  {stage.ljust(22)} ~{in_tok:>7,} in / {out_tok:>6,} out  ${est.cost_usd:7.4f}")
    typer.echo("  " + "-" * 60)
    typer.secho(f"  TOTAL per document   ${total:.4f}", bold=True)
    typer.echo(f"  Model: {model}")
    if not llm_client.is_available():
        typer.secho(
            "\n  Note: GEMINI_API_KEY is not set — this is an estimate only.",
            fg=typer.colors.CYAN,
        )
    else:
        typer.secho(
            "\n  Note: Gemini 2.5 Flash has a free tier — actual cost may be $0.00.",
            fg=typer.colors.CYAN,
        )


@app.command("version")
def version_cmd() -> None:
    """Print the project version."""
    typer.echo("pdf_remediation_agent 1.0.0 (Week 5 — complete pipeline)")


if __name__ == "__main__":
    app()
