"""
Synthesise /ToUnicode CMaps for composite fonts that lack one.

A Type0/Identity-H font without /ToUnicode is the single most common
reason assistive technology cannot read otherwise-rendered text: the
PDF maps character codes straight to glyph IDs, and nothing maps glyph
IDs back to Unicode (ISO 14289-1, 7.21.7). Ghostscript's font embedding
cannot repair this — it embeds the glyph outlines but has no Unicode
source either.

The embedded TrueType program itself *does* know the mapping: its
``cmap`` table maps Unicode codepoints to glyph IDs. Under Identity-H
with ``/CIDToGIDMap /Identity`` the character code IS the glyph ID, so
inverting the cmap yields exactly the /ToUnicode CMap the standard
requires. This is lossless and deterministic — no LLM, no guessing.
"""

from __future__ import annotations

from io import BytesIO

import pikepdf
from pikepdf import Name

try:
    from fontTools.ttLib import TTFont

    _HAVE_FONTTOOLS = True
except ImportError:  # pragma: no cover - fontTools is in requirements
    _HAVE_FONTTOOLS = False


def _build_cmap_stream(code_to_char: dict, code_bytes: int = 2) -> bytes:
    """Serialise a code → unicode mapping as a ToUnicode CMap stream."""
    width = code_bytes * 2
    top = "F" * width
    lines = [
        "/CIDInit /ProcSet findresource begin",
        "12 dict begin",
        "begincmap",
        "/CIDSystemInfo <</Registry (Adobe) /Ordering (UCS) /Supplement 0>> def",
        "/CMapName /Adobe-Identity-UCS def",
        "/CMapType 2 def",
        "1 begincodespacerange",
        f"<{'0' * width}> <{top}>",
        "endcodespacerange",
    ]
    items = sorted(code_to_char.items())
    for start in range(0, len(items), 100):  # CMap chunk limit
        chunk = items[start:start + 100]
        lines.append(f"{len(chunk)} beginbfchar")
        for code, char in chunk:
            utf16 = char.encode("utf-16-be").hex().upper()
            lines.append(f"<{code:0{width}X}> <{utf16}>")
        lines.append("endbfchar")
    lines += [
        "endcmap",
        "CMapName currentdict /CMap defineresource pop",
        "end",
        "end",
    ]
    return "\n".join(lines).encode("ascii")


def _gid_to_unicode(fontfile2_bytes: bytes) -> dict:
    """Invert the TrueType cmap: glyph ID → unicode character."""
    ttf = TTFont(BytesIO(fontfile2_bytes), lazy=True, fontNumber=0)
    try:
        best = ttf.getBestCmap() or {}
        name_to_gid = {
            name: gid for gid, name in enumerate(ttf.getGlyphOrder())
        }
        mapping: dict = {}
        for codepoint, glyph_name in sorted(best.items()):
            gid = name_to_gid.get(glyph_name)
            if gid is None or gid > 0xFFFF or gid in mapping:
                continue  # 2-byte codespace; first (lowest) codepoint wins
            mapping[gid] = chr(codepoint)
        return mapping
    finally:
        ttf.close()


def synthesize_tounicode(pdf: pikepdf.Pdf) -> int:
    """Add /ToUnicode to every eligible Type0 font; returns fonts fixed.

    Eligible: Identity-H/V encoding, CIDFontType2 descendant whose
    /CIDToGIDMap is /Identity (or absent — Identity is the default),
    embedded /FontFile2. Anything else is left for the audit to flag.
    """
    if not _HAVE_FONTTOOLS:
        return 0
    fixed = 0
    for obj in pdf.objects:
        try:
            if not isinstance(obj, pikepdf.Dictionary):
                continue
            if (
                str(obj.get("/Type", "")) != "/Font"
                or str(obj.get("/Subtype", "")) != "/Type0"
                or "/ToUnicode" in obj
            ):
                continue
            if str(obj.get("/Encoding", "")) not in (
                "/Identity-H",
                "/Identity-V",
            ):
                continue
            descendants = obj.get("/DescendantFonts", None)
            if descendants is None or len(descendants) == 0:
                continue
            descendant = descendants[0]
            if str(descendant.get("/Subtype", "")) != "/CIDFontType2":
                continue
            cid2gid = descendant.get("/CIDToGIDMap", None)
            if cid2gid is not None and str(cid2gid) != "/Identity":
                continue  # stream-mapped GIDs: codes are not glyph IDs
            descriptor = descendant.get("/FontDescriptor", None)
            if descriptor is None or "/FontFile2" not in descriptor:
                continue
            mapping = _gid_to_unicode(descriptor["/FontFile2"].read_bytes())
            if not mapping:
                continue
            obj["/ToUnicode"] = pdf.make_stream(_build_cmap_stream(mapping))
            fixed += 1
        except Exception:
            continue
    return fixed


def _encoding_to_unicode(font_obj) -> dict:
    """code -> char from a simple font's /Encoding entry.

    WinAnsiEncoding tracks cp1252 and MacRomanEncoding mac-roman; a
    /Differences array overrides individual codes via the Adobe Glyph
    List. Deterministic — it only restates what the PDF spec already
    defines.
    """
    encoding = font_obj.get("/Encoding", None)
    if encoding is None:
        return {}
    base = ""
    differences = None
    if isinstance(encoding, pikepdf.Name):
        base = str(encoding)
    elif isinstance(encoding, pikepdf.Dictionary):
        base = str(encoding.get("/BaseEncoding", "/WinAnsiEncoding"))
        differences = encoding.get("/Differences", None)
    else:
        return {}
    codec = "mac_roman" if "MacRoman" in base else "cp1252"
    mapping: dict = {}
    for code in range(32, 256):
        try:
            mapping[code] = bytes([code]).decode(codec)
        except UnicodeDecodeError:
            continue
    if differences is not None:
        try:
            from fontTools import agl

            current = 0
            for item in differences:
                if isinstance(item, pikepdf.Name):
                    name = str(item).lstrip("/")
                    codepoint = agl.AGL2UV.get(name)
                    if codepoint is None and name.startswith("uni"):
                        try:
                            codepoint = int(name[3:7], 16)
                        except ValueError:
                            codepoint = None
                    if codepoint is not None:
                        mapping[current] = chr(codepoint)
                    current += 1
                else:
                    current = int(item)
        except Exception:
            pass
    return mapping


def add_simple_font_tounicode(pdf: pikepdf.Pdf) -> int:
    """Attach encoding-derived /ToUnicode to simple fonts lacking one.

    A WinAnsi font is readable through its /Encoding alone, but a
    Ghostscript re-distill may rebuild it as a symbolic subset with the
    encoding dropped. An explicit /ToUnicode survives the rebuild
    (pdfwrite remaps it with the codes), keeping the output compliant
    with PDF/UA 7.21.7.
    """
    fixed = 0
    for obj in pdf.objects:
        try:
            if not isinstance(obj, pikepdf.Dictionary):
                continue
            if str(obj.get("/Type", "")) != "/Font":
                continue
            if str(obj.get("/Subtype", "")) not in ("/TrueType", "/Type1"):
                continue
            if "/ToUnicode" in obj:
                continue
            mapping = _encoding_to_unicode(obj)
            if not mapping:
                continue
            obj["/ToUnicode"] = pdf.make_stream(
                _build_cmap_stream(mapping, code_bytes=1))
            fixed += 1
        except Exception:
            continue
    return fixed


def ensure_simple_tounicode(source_pdf, output_pdf) -> int:
    """File-level wrapper for ``add_simple_font_tounicode``.

    Writes ``output_pdf`` only when at least one font was repaired.
    """
    with pikepdf.open(str(source_pdf)) as pdf:
        fixed = add_simple_font_tounicode(pdf)
        if fixed:
            pdf.save(str(output_pdf))
    return fixed


__all__ = [
    "synthesize_tounicode",
    "add_simple_font_tounicode",
    "ensure_simple_tounicode",
]
