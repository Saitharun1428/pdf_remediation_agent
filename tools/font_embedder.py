"""
Font embedding pre-pass.

PDF/UA-1 (ISO 14289-1, 7.21.4.1) requires every font used for rendering
to be embedded. Two strategies:

1. **Ghostscript re-distill** (``embed_fonts``) — pdfwrite embeds
   substitutes for unembedded (typically Base-14) fonts while preserving
   text, geometry, and annotations. It does NOT preserve ``/AcroForm``,
   so it must never run on fillable forms.

2. **Direct embedding** (``embed_fonts_direct``) — surgical: a
   metric-compatible substitute font program (Liberation for
   Helvetica/Times/Courier/Arial, Carlito for Calibri) is subset with
   fontTools and written straight into the existing FontDescriptor via
   pikepdf. Nothing else in the file is rewritten, so the AcroForm
   field tree, annotations, and object structure all survive. Used for
   fillable forms and as a fallback when Ghostscript is unavailable.

Both are optional infrastructure, like Tesseract and veraPDF: when
neither can fix a font the PDF/UA audit reports it and the document
escalates to human review rather than publishing non-compliant.

Set ``GHOSTSCRIPT_CMD`` in ``.env`` when the binary is not on PATH, and
``EMBED_FONT_DIR`` to a directory of substitute ``.ttf`` files
(``.localtools/fonts`` is searched by default; ``ORACLE_FONT_DIR`` is
also consulted for the Carlito/Caladea metric clones).
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional, Union

import pikepdf

PathLike = Union[str, Path]

_FONT_FILE_KEYS = ("/FontFile", "/FontFile2", "/FontFile3")


def find_unembedded_fonts(pdf_path: PathLike) -> list[str]:
    """BaseFont names of fonts used for rendering that are not embedded."""
    names: set[str] = set()
    with pikepdf.open(str(pdf_path)) as pdf:
        for obj in pdf.objects:
            try:
                if not isinstance(obj, pikepdf.Dictionary):
                    continue
                if str(obj.get("/Type", "")) != "/Font":
                    continue
                subtype = str(obj.get("/Subtype", ""))
                if subtype == "/Type3":
                    continue  # glyph procedures are embedded by definition
                font = obj
                if subtype == "/Type0":
                    descendants = obj.get("/DescendantFonts", None)
                    if descendants is None or len(descendants) == 0:
                        continue
                    font = descendants[0]
                descriptor = font.get("/FontDescriptor", None)
                if descriptor is None or not any(
                    key in descriptor for key in _FONT_FILE_KEYS
                ):
                    names.add(str(font.get("/BaseFont", "?")).lstrip("/"))
            except Exception:
                continue
    return sorted(names)


def has_form_fields(pdf_path: PathLike) -> bool:
    """True when the document carries an AcroForm field tree.

    Ghostscript's pdfwrite does not reliably preserve /AcroForm, so the
    font-embedding re-distill must never run on fillable forms — losing
    the field tree is worse than an unembedded font, which the audit
    catches and escalates.
    """
    try:
        with pikepdf.open(str(pdf_path)) as pdf:
            acro = pdf.Root.get("/AcroForm", None)
            if acro is None:
                return False
            fields = acro.get("/Fields", None)
            return fields is not None and len(fields) > 0
    except Exception:
        return False


def ghostscript_cmd() -> Optional[str]:
    """Path to the Ghostscript binary, or None when unavailable."""
    cmd = os.getenv("GHOSTSCRIPT_CMD", "").strip()
    if cmd and Path(cmd).is_file():
        return cmd
    return shutil.which("gs")


def embed_fonts(
    source_pdf: PathLike, output_pdf: PathLike, *, timeout: int = 300
) -> bool:
    """Re-distill ``source_pdf`` so all fonts are embedded.

    Returns False (and writes nothing usable) when Ghostscript is
    unavailable or the conversion fails — callers fall back to the
    original file.
    """
    gs = ghostscript_cmd()
    if gs is None:
        return False
    source_pdf = Path(source_pdf)
    output_pdf = Path(output_pdf)
    cmd = [
        gs,
        "-dBATCH",
        "-dNOPAUSE",
        "-dQUIET",
        "-dSAFER",
        "-sDEVICE=pdfwrite",
        "-dCompatibilityLevel=1.7",
        "-dEmbedAllFonts=true",
        "-dSubsetFonts=true",
        "-dCompressFonts=true",
        "-dPreserveAnnots=true",
        "-o",
        str(output_pdf),
        # pdfwrite ships the Base-14 fonts in its default /NeverEmbed
        # list; EmbedAllFonts alone does not override it.
        "-c",
        "<</NeverEmbed []>> setdistillerparams",
        "-f",
        str(source_pdf),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except Exception:
        return False
    if (
        proc.returncode != 0
        or not output_pdf.exists()
        or output_pdf.stat().st_size == 0
    ):
        return False
    return True


# ---------------------------------------------------------------------------
# Direct (AcroForm-safe) embedding
# ---------------------------------------------------------------------------

# Normalised family name -> substitute file stem. Liberation fonts are
# metric-compatible with the Arial/Times New Roman/Courier New metrics,
# which Monotype made identical to Helvetica/Times/Courier by design;
# Carlito/Caladea are the Calibri/Cambria metric clones.
_SUBSTITUTE_FAMILIES = {
    "helvetica": "LiberationSans",
    "arial": "LiberationSans",
    "liberationsans": "LiberationSans",
    "times": "LiberationSerif",
    "timesroman": "LiberationSerif",
    "timesnewroman": "LiberationSerif",
    "liberationserif": "LiberationSerif",
    "courier": "LiberationMono",
    "couriernew": "LiberationMono",
    "liberationmono": "LiberationMono",
    "calibri": "Carlito",
    "carlito": "Carlito",
    "cambria": "Caladea",
    "caladea": "Caladea",
}

_SUBSET_TAG_RE = re.compile(r"^[A-Z]{6}\+")


def _font_dirs() -> list[Path]:
    dirs: list[Path] = []
    for env in ("EMBED_FONT_DIR", "ORACLE_FONT_DIR"):
        value = os.getenv(env, "").strip()
        if value:
            dirs.append(Path(value))
    dirs.append(Path(__file__).resolve().parent.parent / ".localtools" / "fonts")
    return [d for d in dirs if d.is_dir()]


def find_substitute_font(base_font: str) -> Optional[Path]:
    """Path to a metric-compatible ``.ttf`` for ``base_font``, or None."""
    name = _SUBSET_TAG_RE.sub("", base_font.lstrip("/"))
    plain = re.sub(r"[^a-z]", "", name.split(",")[0].split("-")[0].lower())
    lowered = name.lower()
    family = None
    for key in sorted(_SUBSTITUTE_FAMILIES, key=len, reverse=True):
        if plain.startswith(key):
            family = _SUBSTITUTE_FAMILIES[key]
            break
    if family is None:
        return None
    bold = "bold" in lowered
    italic = "italic" in lowered or "oblique" in lowered
    variant = (
        "BoldItalic" if bold and italic
        else "Bold" if bold
        else "Italic" if italic
        else "Regular"
    )
    for directory in _font_dirs():
        candidate = directory / f"{family}-{variant}.ttf"
        if candidate.is_file():
            return candidate
    return None


def _encoding_unicode_map(font: pikepdf.Dictionary) -> Optional[dict[int, str]]:
    """code -> unicode string for a simple font, or None if symbolic/unknown.

    A missing /Encoding on a Base-14 Type1 font implies StandardEncoding;
    WinAnsi agrees with it across the ASCII range that such documents
    actually use, and the substitute font dict is written with an explicit
    /WinAnsiEncoding so viewers and validators see a consistent picture.
    """
    try:
        from fontTools.agl import toUnicode
    except Exception:  # pragma: no cover - fontTools is a hard dependency
        return None

    enc = font.get("/Encoding", None)
    base = "/WinAnsiEncoding"
    differences = None
    if isinstance(enc, pikepdf.Name):
        base = str(enc)
    elif isinstance(enc, pikepdf.Dictionary):
        base = str(enc.get("/BaseEncoding", "/WinAnsiEncoding"))
        differences = enc.get("/Differences", None)
    elif enc is not None:
        return None
    if base not in ("/WinAnsiEncoding", "/MacRomanEncoding", "/StandardEncoding"):
        return None

    codec = "mac_roman" if base == "/MacRomanEncoding" else "cp1252"
    mapping: dict[int, str] = {}
    for code in range(32, 256):
        try:
            mapping[code] = bytes([code]).decode(codec)
        except UnicodeDecodeError:
            continue
    if differences is not None:
        code = 0
        for item in differences:
            if isinstance(item, pikepdf.Name):
                uni = toUnicode(str(item).lstrip("/"))
                if uni:
                    mapping[code] = uni
                code += 1
            else:
                try:
                    code = int(item)
                except (TypeError, ValueError):
                    return None
    return mapping


def _subset_font_program(ttf_path: Path, unicodes: set[int]) -> "object":
    """Subset ``ttf_path`` to ``unicodes``; returns a fontTools TTFont."""
    from fontTools import subset
    from fontTools.ttLib import TTFont

    options = subset.Options()
    options.notdef_outline = True
    options.recalc_timestamp = False
    options.drop_tables += ["DSIG", "FFTM"]
    subsetter = subset.Subsetter(options)
    subsetter.populate(unicodes=sorted(unicodes))
    font = TTFont(str(ttf_path))
    subsetter.subset(font)
    return font


def _descriptor_values(tt: "object") -> dict:
    """FontDescriptor numbers (1000/em space) from a fontTools TTFont."""
    head = tt["head"]
    scale = 1000.0 / head.unitsPerEm
    hhea = tt["hhea"]
    os2 = tt["OS/2"] if "OS/2" in tt else None
    post = tt["post"] if "post" in tt else None
    italic_angle = float(post.italicAngle) if post is not None else 0.0
    ascent = round(hhea.ascent * scale)
    descent = round(hhea.descent * scale)
    cap_height = ascent
    if os2 is not None and getattr(os2, "sCapHeight", 0):
        cap_height = round(os2.sCapHeight * scale)
    weight = getattr(os2, "usWeightClass", 400) if os2 is not None else 400
    flags = 32  # nonsymbolic
    if italic_angle:
        flags |= 64
    return {
        "Flags": flags,
        "FontBBox": [
            round(head.xMin * scale),
            round(head.yMin * scale),
            round(head.xMax * scale),
            round(head.yMax * scale),
        ],
        "ItalicAngle": italic_angle,
        "Ascent": ascent,
        "Descent": descent,
        "CapHeight": cap_height,
        "StemV": 165 if weight >= 600 else 85,
    }


def _subset_tag(seed: str) -> str:
    digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()
    return "".join(chr(ord("A") + int(digest[i], 16) % 26) for i in range(6))


def _embed_into_font(pdf: pikepdf.Pdf, font: pikepdf.Dictionary) -> bool:
    """Embed a substitute program into one simple font dict. True on success."""
    base_font = str(font.get("/BaseFont", "")).lstrip("/")
    substitute = find_substitute_font(base_font)
    if substitute is None:
        return False
    enc_map = _encoding_unicode_map(font)
    if not enc_map:
        return False

    unicodes = {ord(ch) for text in enc_map.values() for ch in text}
    unicodes.add(0x20)
    tt = _subset_font_program(substitute, unicodes)
    try:
        ps_name = tt["name"].getDebugName(6) or substitute.stem
    except Exception:
        ps_name = substitute.stem
    ps_name = ps_name.replace(" ", "")

    buf = io.BytesIO()
    tt.save(buf)
    data = buf.getvalue()

    scale = 1000.0 / tt["head"].unitsPerEm
    cmap = tt.getBestCmap()
    hmtx = tt["hmtx"]

    def width_of(code: int) -> int:
        glyph = cmap.get(ord(enc_map[code][0])) if code in enc_map else None
        if glyph is None:
            return 0
        return round(hmtx[glyph][0] * scale)

    font_file = pikepdf.Stream(pdf, data)
    font_file["/Length1"] = len(data)

    values = _descriptor_values(tt)
    new_name = f"{_subset_tag(base_font + ps_name)}+{ps_name}"
    descriptor = font.get("/FontDescriptor", None)
    if descriptor is None:
        descriptor = pdf.make_indirect(pikepdf.Dictionary())
        font["/FontDescriptor"] = descriptor
    descriptor["/Type"] = pikepdf.Name("/FontDescriptor")
    descriptor["/FontName"] = pikepdf.Name("/" + new_name)
    descriptor["/Flags"] = values["Flags"]
    descriptor["/FontBBox"] = pikepdf.Array(values["FontBBox"])
    descriptor["/ItalicAngle"] = values["ItalicAngle"]
    descriptor["/Ascent"] = values["Ascent"]
    descriptor["/Descent"] = values["Descent"]
    descriptor["/CapHeight"] = values["CapHeight"]
    descriptor["/StemV"] = values["StemV"]
    descriptor["/MissingWidth"] = 0
    descriptor["/FontFile2"] = font_file
    for stale in ("/FontFile", "/FontFile3"):
        if stale in descriptor:
            del descriptor[stale]

    font["/Subtype"] = pikepdf.Name("/TrueType")
    font["/BaseFont"] = pikepdf.Name("/" + new_name)
    enc = font.get("/Encoding", None)
    if enc is None:
        font["/Encoding"] = pikepdf.Name("/WinAnsiEncoding")
    elif isinstance(enc, pikepdf.Dictionary) and "/BaseEncoding" not in enc:
        enc["/BaseEncoding"] = pikepdf.Name("/WinAnsiEncoding")
    # PDF/UA-1 7.21.6: an embedded non-symbolic TrueType font must carry
    # MacRoman or WinAnsi; StandardEncoding (implied or explicit) is
    # rewritten — the two agree over the ASCII range Base-14 docs use.
    elif isinstance(enc, pikepdf.Name) and str(enc) == "/StandardEncoding":
        font["/Encoding"] = pikepdf.Name("/WinAnsiEncoding")

    # Renderers take advances for simple fonts from /Widths, so existing
    # arrays are the layout ground truth and stay untouched. Base-14
    # fonts typically omit them; supply the substitute's (metric-clone)
    # advances so the embedded program and dict agree.
    if "/Widths" not in font:
        font["/FirstChar"] = 32
        font["/LastChar"] = 255
        font["/Widths"] = pikepdf.Array(
            [width_of(code) for code in range(32, 256)]
        )
    return True


def embed_fonts_direct(source_pdf: PathLike, output_pdf: PathLike) -> list[str]:
    """Embed metric-compatible substitutes without rewriting the document.

    Handles simple (Type1/TrueType) unembedded fonts whose family has a
    local substitute. Returns the BaseFont names fixed; writes
    ``output_pdf`` only when at least one font was embedded. The PDF is
    otherwise untouched — AcroForm field trees survive intact.
    """
    source_pdf = Path(source_pdf)
    output_pdf = Path(output_pdf)
    fixed: list[str] = []
    with pikepdf.open(str(source_pdf)) as pdf:
        for obj in pdf.objects:
            try:
                if not isinstance(obj, pikepdf.Dictionary):
                    continue
                if str(obj.get("/Type", "")) != "/Font":
                    continue
                if str(obj.get("/Subtype", "")) not in ("/Type1", "/TrueType"):
                    continue
                descriptor = obj.get("/FontDescriptor", None)
                if descriptor is not None and any(
                    key in descriptor for key in _FONT_FILE_KEYS
                ):
                    continue
                name = str(obj.get("/BaseFont", "?")).lstrip("/")
                if _embed_into_font(pdf, obj):
                    fixed.append(name)
            except Exception:
                continue
        if fixed:
            pdf.save(str(output_pdf))
    return sorted(set(fixed))


__all__ = [
    "find_unembedded_fonts",
    "find_substitute_font",
    "ghostscript_cmd",
    "embed_fonts",
    "embed_fonts_direct",
    "has_form_fields",
]
