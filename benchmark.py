"""
Week 7 — real-corpus benchmark runner.

Runs every PDF in a folder through the full pipeline, optionally
cross-checks tagged outputs with veraPDF (if installed), and writes
a results CSV + summary suitable for updating the README's cost and
accuracy claims.

Usage:
    python benchmark.py samples/corpus/
    python benchmark.py samples/corpus/ --dry-run      # no Gemini calls
    python benchmark.py samples/corpus/ --out results/ # custom output dir

Notes:
    - Failures on individual PDFs never stop the run; they are recorded.
    - veraPDF is used automatically when `verapdf` is on PATH
      (install: https://verapdf.org — run with --flavour ua1).
"""

from __future__ import annotations

import csv
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import typer

from pipeline.orchestrator import run_pipeline

app = typer.Typer(add_completion=False)


def _verapdf_check(pdf: Path) -> str:
    """Return 'pass', 'fail', or 'n/a' from a local veraPDF install."""
    exe = shutil.which("verapdf")
    if not exe:
        return "n/a"
    try:
        proc = subprocess.run(
            [exe, "--flavour", "ua1", "--format", "json", str(pdf)],
            capture_output=True, text=True, timeout=120,
        )
        data = json.loads(proc.stdout)
        jobs = data.get("report", {}).get("jobs", [])
        if jobs:
            result = jobs[0].get("validationResult", [])
            if isinstance(result, list):
                result = result[0] if result else {}
            return "pass" if result.get("compliant") else "fail"
    except Exception:
        return "error"
    return "error"


def _page_count(pdf: Path) -> int:
    try:
        import fitz

        with fitz.open(str(pdf)) as doc:
            return doc.page_count
    except Exception:
        return 0


@app.command()
def run(
    corpus: Path = typer.Argument(..., exists=True, file_okay=False,
                                  help="Folder of PDFs to benchmark."),
    dry_run: bool = typer.Option(False, "--dry-run",
                                 help="Skip all Gemini API calls."),
    out: Path = typer.Option(Path("benchmark_results"), "--out"),
) -> None:
    pdfs = sorted(p for p in corpus.rglob("*.pdf")
                  if "_tagged" not in p.stem)
    if not pdfs:
        typer.secho(f"No PDFs found in {corpus}", fg=typer.colors.RED)
        raise typer.Exit(1)

    out.mkdir(parents=True, exist_ok=True)
    tagged_dir = out / "tagged"
    tagged_dir.mkdir(exist_ok=True)
    csv_path = out / "results.csv"

    has_verapdf = shutil.which("verapdf") is not None
    typer.echo(f"Benchmarking {len(pdfs)} PDFs "
               f"(LLM: {'OFF' if dry_run else 'on'}, "
               f"veraPDF: {'on' if has_verapdf else 'not installed'})\n")

    rows: list[dict] = []
    for i, pdf in enumerate(pdfs, 1):
        t0 = time.perf_counter()
        tagged_out = tagged_dir / f"{pdf.stem}_tagged.pdf"
        row: dict = {"file": pdf.name, "pages": _page_count(pdf)}
        try:
            state = run_pipeline(pdf, use_llm=not dry_run,
                                 output_path=tagged_out)
            v = state.verification
            row.update(
                doc_type=state.triage.doc_type if state.triage else "?",
                route=state.triage.route_to if state.triage else "?",
                score=v.score if v else "",
                decision=v.decision if v else "escalated",
                issues=len(v.issues) if v else "",
                form_tooltips=(state.form_fix.tooltips_added
                               if state.form_fix else ""),
                alt_texts=(len(state.alt_text.descriptions)
                           if state.alt_text else ""),
                cost_usd=(state.alt_text.estimated_cost_usd
                          if state.alt_text else 0) or 0,
                errors="; ".join(state.errors),
                verapdf=(_verapdf_check(tagged_out)
                         if tagged_out.exists() else "n/a"),
            )
        except Exception as exc:  # noqa: BLE001 — keep the run going
            row.update(doc_type="CRASH", route="", score="", decision="crash",
                       issues="", form_tooltips="", alt_texts="", cost_usd=0,
                       errors=repr(exc), verapdf="n/a")
        row["seconds"] = round(time.perf_counter() - t0, 2)
        rows.append(row)
        typer.echo(f"  [{i}/{len(pdfs)}] {pdf.name[:48]:48s} "
                   f"score={row.get('score', '')!s:>4s} "
                   f"decision={row['decision']:<14s} "
                   f"verapdf={row['verapdf']}")

    with csv_path.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    # ---- summary ----------------------------------------------------------
    scored = [r for r in rows if isinstance(r.get("score"), int)]
    published = [r for r in scored if r["decision"] == "auto_publish"]
    total_pages = sum(r["pages"] for r in rows) or 1
    total_cost = sum(float(r.get("cost_usd") or 0) for r in rows)
    vera_pass = sum(1 for r in rows if r["verapdf"] == "pass")
    vera_run = sum(1 for r in rows if r["verapdf"] in ("pass", "fail"))

    typer.echo("\n" + "=" * 60)
    typer.echo(f"  documents            {len(rows)}  ({total_pages} pages)")
    typer.echo(f"  auto-published       {len(published)}/{len(rows)} "
               f"({100 * len(published) // len(rows)}%)")
    if scored:
        typer.echo(f"  mean score           "
                   f"{sum(r['score'] for r in scored) / len(scored):.1f}/100")
    typer.echo(f"  escalated/crashed    "
               f"{sum(1 for r in rows if r['decision'] in ('escalated', 'crash'))}")
    if vera_run:
        typer.echo(f"  veraPDF UA-1 pass    {vera_pass}/{vera_run}")
    typer.echo(f"  Gemini spend         ${total_cost:.4f} total  "
               f"(${total_cost / total_pages:.4f}/page)")
    typer.echo(f"  results              {csv_path}")
    typer.echo("=" * 60)


if __name__ == "__main__":
    app()
