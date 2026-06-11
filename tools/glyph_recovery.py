"""
Unicode recovery for fonts whose text is a glyph-ID cipher.

The hardest real-corpus failure class: a Type0/Identity-H font with no
/ToUnicode and no embedded font program. The content stream addresses
glyphs by ID into a font the PDF never carried (typically an Office
font like Calibri), so nothing on disk maps the codes to characters —
text extraction yields garbage like ``ŝŶĂů`` for "inal" and the page
renders blank gaps on machines without the original font. Ghostscript
can embed substitute outlines but cannot invent the Unicode mapping.

Two recovery stages, both validated before anything is written:

1. **System-font oracle** (deterministic). If the *named* font is
   installed on the processing machine, its ``cmap`` table is the
   ground-truth GID → Unicode map. The decoded text must pass a
   plausibility check — a metric-compatible clone with a different
   glyph order (e.g. Carlito for Calibri) decodes to gibberish and is
   rejected automatically.

2. **Context solver** (LLM, consistency-checked). The same glyph ID
   always means the same character — a substitution cipher. Gemini
   reads each damaged run with its surrounding line text and returns
   the intended characters; answers are accepted only when every run's
   length matches and every code resolves to one consistent character
   across all runs. A hallucinated word breaks consistency and the
   document escalates to a human instead.

PDF/UA-1 7.21.7 requires a Unicode map for the character codes a font
*uses*, so a partial /ToUnicode covering exactly the used codes makes
the repaired document compliant.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Optional, Union

import fitz  # PyMuPDF
import pikepdf
from pikepdf import Name

from tools import llm_client
from tools.unicode_mapper import _build_cmap_stream

PathLike = Union[str, Path]

_TEXT_SHOW_OPS = {"Tj", "TJ", "'", '"'}

# Filename stems for well-known Office fonts, per style suffix.
_SYSTEM_FONT_STEMS = {
    "calibri": {"": "calibri", "bold": "calibrib", "italic": "calibrii",
                "bolditalic": "calibriz"},
    "cambria": {"": "cambria", "bold": "cambriab", "italic": "cambriai",
                "bolditalic": "cambriaz"},
}

# Openly-licensed metric-compatible clones. Their glyph ORDER differs
# from the original (so they cannot serve as a GID oracle — the
# plausibility check rejects them) but their advance WIDTHS match,
# which makes them a deterministic verifier for candidate mappings.
_METRIC_CLONES = {
    "calibri": "carlito",
    "cambria": "caladea",
}
_CLONE_STYLES = {"": "regular", "bold": "bold", "italic": "italic",
                 "bolditalic": "bolditalic"}

_FONT_DIRS = [
    Path("~/Library/Fonts").expanduser(),
    Path("/Library/Fonts"),
    Path("/System/Library/Fonts"),
    Path("/System/Library/Fonts/Supplemental"),
    Path("C:/Windows/Fonts"),
]


@dataclass
class _Run:
    """One text-show operation rendered with a broken font."""
    page: int
    x: float
    y_top: float
    codes: list


@dataclass
class RecoveryReport:
    fonts_found: int = 0
    fonts_fixed: int = 0
    methods: dict = field(default_factory=dict)   # font name -> "oracle"|"llm"
    unresolved: list = field(default_factory=list)


# --------------------------------------------------------------------------
# Content-stream walk: which codes does each broken font actually use?
# --------------------------------------------------------------------------

class _Mat:
    __slots__ = ("a", "b", "c", "d", "e", "f")

    def __init__(self, a=1.0, b=0.0, c=0.0, d=1.0, e=0.0, f=0.0):
        self.a, self.b, self.c, self.d, self.e, self.f = (
            float(a), float(b), float(c), float(d), float(e), float(f))

    def mul(self, other: "_Mat") -> "_Mat":
        return _Mat(
            self.a * other.a + self.b * other.c,
            self.a * other.b + self.b * other.d,
            self.c * other.a + self.d * other.c,
            self.c * other.b + self.d * other.d,
            self.e * other.a + self.f * other.c + other.e,
            self.e * other.b + self.f * other.d + other.f)

    def apply(self, x: float, y: float) -> tuple:
        return (self.a * x + self.c * y + self.e,
                self.b * x + self.d * y + self.f)


def _broken_type0_fonts(pdf: pikepdf.Pdf) -> dict:
    """objgen -> font dict for Type0 fonts with no usable Unicode map."""
    fonts: dict = {}
    for obj in pdf.objects:
        try:
            if not isinstance(obj, pikepdf.Dictionary):
                continue
            if (
                str(obj.get("/Type", "")) == "/Font"
                and str(obj.get("/Subtype", "")) == "/Type0"
                and "/ToUnicode" not in obj
                and str(obj.get("/Encoding", "")) in ("/Identity-H",
                                                      "/Identity-V")
            ):
                fonts[obj.objgen] = obj
        except Exception:
            continue
    return fonts


def _operand_codes(instr) -> list:
    """2-byte character codes shown by a Tj/TJ/'/\" instruction."""
    raw = bytearray()
    operands = instr.operands
    if not operands:
        return []
    op = str(instr.operator)
    items = operands[-1] if op != "TJ" else operands[0]
    if op == "TJ":
        for item in items:
            if isinstance(item, pikepdf.String):
                raw += bytes(item)
    elif isinstance(items, pikepdf.String):
        raw += bytes(items)
    return [
        (raw[i] << 8) | raw[i + 1] for i in range(0, len(raw) - 1, 2)
    ]


def _collect_runs(
    pdf: pikepdf.Pdf, broken: dict
) -> dict:
    """font objgen -> list[_Run] for every text op using a broken font."""
    runs: dict = {key: [] for key in broken}

    def walk(container, resources, page_index, page_height, base_ctm, depth):
        if depth > 3:
            return
        try:
            instructions = pikepdf.parse_content_stream(container)
        except Exception:
            return
        try:
            font_res = resources["/Font"] if "/Font" in resources else {}
            local_fonts = {
                str(k): v.objgen
                for k, v in font_res.items()
                if getattr(v, "objgen", (0, 0)) in broken
            }
        except Exception:
            local_fonts = {}
        xobjects = {}
        try:
            if "/XObject" in resources:
                xobjects = resources["/XObject"]
        except Exception:
            pass

        ctm = base_ctm
        ctm_stack: list = []
        tm = _Mat()
        tlm = _Mat()
        leading = 0.0
        current: Optional[tuple] = None  # objgen of the active broken font

        for instr in instructions:
            if isinstance(instr, pikepdf.ContentStreamInlineImage):
                continue
            op = str(instr.operator)
            operands = instr.operands
            if op == "q":
                ctm_stack.append(ctm)
            elif op == "Q":
                ctm = ctm_stack.pop() if ctm_stack else base_ctm
            elif op == "cm" and len(operands) == 6:
                ctm = _Mat(*[float(v) for v in operands]).mul(ctm)
            elif op == "BT":
                tm = _Mat()
                tlm = _Mat()
            elif op == "Tm" and len(operands) == 6:
                tm = _Mat(*[float(v) for v in operands])
                tlm = tm
            elif op in ("Td", "TD") and len(operands) == 2:
                if op == "TD":
                    leading = -float(operands[1])
                shift = _Mat(1, 0, 0, 1, float(operands[0]),
                             float(operands[1]))
                tlm = shift.mul(tlm)
                tm = tlm
            elif op == "TL" and len(operands) == 1:
                leading = float(operands[0])
            elif op == "T*":
                tlm = _Mat(1, 0, 0, 1, 0, -leading).mul(tlm)
                tm = tlm
            elif op == "Tf" and len(operands) == 2:
                current = local_fonts.get(str(operands[0]))
            elif op in _TEXT_SHOW_OPS:
                if op in ("'", '"'):
                    tlm = _Mat(1, 0, 0, 1, 0, -leading).mul(tlm)
                    tm = tlm
                if current is not None:
                    codes = _operand_codes(instr)
                    if codes:
                        x, y = tm.mul(ctm).apply(0.0, 0.0)
                        runs[current].append(
                            _Run(page_index, x, page_height - y, codes))
            elif op == "Do" and operands:
                try:
                    xobj = xobjects[str(operands[0])]
                    if str(xobj.get("/Subtype", "")) == "/Form":
                        inner_res = xobj.get("/Resources", resources)
                        matrix = xobj.get("/Matrix", None)
                        inner_ctm = ctm
                        if matrix is not None:
                            inner_ctm = _Mat(
                                *[float(v) for v in matrix]).mul(ctm)
                        walk(xobj, inner_res, page_index, page_height,
                             inner_ctm, depth + 1)
                except Exception:
                    pass

    for page_index, page in enumerate(pdf.pages):
        try:
            mediabox = [float(v) for v in page.obj["/MediaBox"]]
            page_height = mediabox[3] - mediabox[1]
        except Exception:
            page_height = 792.0
        resources = page.obj.get("/Resources", pikepdf.Dictionary())
        walk(page, resources, page_index, page_height, _Mat(), 0)

    return {k: v for k, v in runs.items() if v}


# --------------------------------------------------------------------------
# Stage 1: system-font oracle
# --------------------------------------------------------------------------

def _style_key(base_font: str) -> tuple:
    """('calibri', 'bolditalic') from e.g. 'TLSGDC+Calibri,BoldItalic'."""
    name = base_font.lstrip("/")
    if "+" in name:
        name = name.split("+", 1)[1]
    family = name
    style = ""
    for sep in (",", "-"):
        if sep in name:
            family, style = name.split(sep, 1)
            break
    return family.strip().lower(), style.strip().lower().replace(" ", "")


def _find_system_font(base_font: str) -> Optional[Path]:
    family, style = _style_key(base_font)
    stems = _SYSTEM_FONT_STEMS.get(family, {"": family})
    stem = stems.get(style, stems.get("", family))
    candidates = [stem, family + style, family]
    dirs = list(_FONT_DIRS)
    extra = os.getenv("ORACLE_FONT_DIR", "").strip()
    if extra:
        dirs.insert(0, Path(extra))
    for directory in dirs:
        if not directory.is_dir():
            continue
        for path in directory.iterdir():
            if path.suffix.lower() not in (".ttf", ".ttc", ".otf"):
                continue
            if path.stem.lower().replace(" ", "") in candidates:
                return path
    return None


def _gid_map_from_fontfile(path: Path) -> dict:
    from fontTools.ttLib import TTFont

    ttf = TTFont(str(path), lazy=True, fontNumber=0)
    try:
        best = ttf.getBestCmap() or {}
        name_to_gid = {n: i for i, n in enumerate(ttf.getGlyphOrder())}
        mapping: dict = {}
        for codepoint, glyph_name in sorted(best.items()):
            gid = name_to_gid.get(glyph_name)
            if gid is not None and gid not in mapping:
                mapping[gid] = chr(codepoint)
        return mapping
    finally:
        ttf.close()


_PLAUSIBLE = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    " .,;:!?'\"()[]{}/\\&%$#@*+=<>_|~^–—‘’“”-"
)


def _plausible(text: str) -> bool:
    """True when decoded text looks like natural prose, not gibberish."""
    if not text.strip():
        return False
    ok = sum(1 for c in text if c in _PLAUSIBLE)
    if ok / len(text) < 0.9:
        return False
    words = [w for w in text.split() if len(w) >= 3 and w.isalpha()]
    if words:
        with_vowel = sum(
            1 for w in words if any(v in w.lower() for v in "aeiouy")
        )
        if with_vowel / len(words) < 0.7:
            return False
    return True


def _find_metric_reference(base_font: str) -> Optional[Path]:
    """A font whose advance widths match the named font's.

    Prefers the genuine font; falls back to a metric clone (Carlito for
    Calibri, Caladea for Cambria).
    """
    genuine = _find_system_font(base_font)
    if genuine is not None:
        return genuine
    family, style = _style_key(base_font)
    clone = _METRIC_CLONES.get(family)
    if clone is None:
        return None
    stem = f"{clone}-{_CLONE_STYLES.get(style, 'regular')}"
    dirs = list(_FONT_DIRS)
    extra = os.getenv("ORACLE_FONT_DIR", "").strip()
    if extra:
        dirs.insert(0, Path(extra))
    for directory in dirs:
        if not directory.is_dir():
            continue
        for path in directory.iterdir():
            if path.suffix.lower() not in (".ttf", ".otf"):
                continue
            if path.stem.lower().replace(" ", "") == stem:
                return path
    return None


def _code_widths(font_obj) -> dict:
    """code -> advance width (1/1000 text space) from the CID /W array."""
    widths: dict = {}
    try:
        descendant = font_obj["/DescendantFonts"][0]
        w_array = descendant.get("/W", None)
        if w_array is None:
            return widths
        items = list(w_array)
        i = 0
        while i < len(items):
            first = int(items[i])
            if i + 1 < len(items) and isinstance(
                items[i + 1], pikepdf.Array
            ):
                for offset, w in enumerate(items[i + 1]):
                    widths[first + offset] = float(w)
                i += 2
            elif i + 2 < len(items):
                last, w = int(items[i + 1]), float(items[i + 2])
                for code in range(first, min(last, first + 65535) + 1):
                    widths[code] = w
                i += 3
            else:
                break
    except Exception:
        return widths
    return widths


_TEST_CHARS = (
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    " .,;:!?'\"()[]/&%$#@*+=–—‘’“”-"
)
_char_width_cache: dict = {}


def _char_width_table(reference: Path) -> dict:
    """char -> advance width (1/1000 text space) for a reference font."""
    key = str(reference)
    if key in _char_width_cache:
        return _char_width_cache[key]
    table: dict = {}
    try:
        from fontTools.ttLib import TTFont

        ttf = TTFont(str(reference), lazy=True, fontNumber=0)
        try:
            cmap = ttf.getBestCmap() or {}
            hmtx = ttf["hmtx"]
            upem = ttf["head"].unitsPerEm or 1000
            for char in _TEST_CHARS:
                glyph_name = cmap.get(ord(char))
                if glyph_name is not None:
                    table[char] = hmtx[glyph_name][0] * 1000.0 / upem
        finally:
            ttf.close()
    except Exception:
        table = {}
    _char_width_cache[key] = table
    return table


def _width_tolerance(expected: float) -> float:
    return max(8.0, 0.04 * max(expected, 1.0))


def _candidates_for_codes(font_obj, codes: set) -> dict:
    """code -> string of characters whose reference width matches /W."""
    reference = _find_metric_reference(str(font_obj.get("/BaseFont", "")))
    if reference is None:
        return {}
    widths = _code_widths(font_obj)
    table = _char_width_table(reference)
    if not widths or not table:
        return {}
    out: dict = {}
    for code in codes:
        w = widths.get(code)
        if w is None:
            continue
        matches = "".join(
            c for c, cw in table.items()
            if abs(cw - w) <= _width_tolerance(cw)
        )
        if matches:
            out[code] = matches[:20]
    return out


_WORDLIST_PATHS = ("/usr/share/dict/words",)
_wordlist_cache: dict = {}


def _wordlist() -> list:
    if "words" not in _wordlist_cache:
        words: set = {
            "January", "February", "March", "April", "May", "June", "July",
            "August", "September", "October", "November", "December",
        }
        for path in _WORDLIST_PATHS:
            try:
                with open(path, encoding="utf-8", errors="ignore") as fh:
                    words.update(w.strip() for w in fh if w.strip().isalpha())
            except OSError:
                continue
        _wordlist_cache["words"] = sorted(words)
    return _wordlist_cache["words"]


def _dictionary_matches(codes, candidates: dict, limit: int = 12) -> list:
    """Words consistent with the per-code width candidate sets.

    A match must satisfy every position that has a candidate set
    (positions without one are wildcards). A trailing space-capable code
    allows `word + ' '`. Deterministic — used to bypass or constrain the
    LLM.
    """
    patterns = []  # (word_length, suffix)
    last = candidates.get(codes[-1])
    patterns.append((len(codes), ""))
    if last is not None and " " in last and len(codes) > 1:
        patterns.append((len(codes) - 1, " "))

    matches: list = []
    for word in _wordlist():
        for length, suffix in patterns:
            if len(word) != length:
                continue
            for variant in (word, word.capitalize(), word.upper()):
                ok = True
                for i, char in enumerate(variant):
                    allowed = candidates.get(codes[i])
                    if allowed is not None and char not in allowed:
                        ok = False
                        break
                if ok:
                    candidate = variant + suffix
                    if candidate not in matches:
                        matches.append(candidate)
                    break
        if len(matches) > limit:
            return matches
    return matches


def _verify_with_metrics(font_obj, mapping: dict) -> Optional[bool]:
    """Check candidate chars against the PDF's stored glyph widths.

    Returns True/False when a metric reference font is available and at
    least one mapped code carries a width, None when inconclusive. This
    catches consistent-but-wrong LLM answers ('Canal' for 'Final'): the
    advance width of 'C' does not match the width stored for that code.
    """
    reference = _find_metric_reference(str(font_obj.get("/BaseFont", "")))
    if reference is None:
        return None
    widths = _code_widths(font_obj)
    if not widths:
        return None
    try:
        from fontTools.ttLib import TTFont

        ttf = TTFont(str(reference), lazy=True, fontNumber=0)
        try:
            cmap = ttf.getBestCmap() or {}
            hmtx = ttf["hmtx"]
            upem = ttf["head"].unitsPerEm or 1000
            checked = 0
            for code, char in mapping.items():
                if code not in widths:
                    continue
                glyph_name = cmap.get(ord(char))
                if glyph_name is None:
                    return False  # char the font cannot even render
                expected = hmtx[glyph_name][0] * 1000.0 / upem
                if abs(expected - widths[code]) > max(
                    8.0, 0.04 * max(expected, 1.0)
                ):
                    return False
                checked += 1
            return True if checked else None
        finally:
            ttf.close()
    except Exception:
        return None


def _try_oracle(font_obj, used_codes: set) -> Optional[dict]:
    path = _find_system_font(str(font_obj.get("/BaseFont", "")))
    if path is None:
        return None
    try:
        gid_map = _gid_map_from_fontfile(path)
    except Exception:
        return None
    mapping = {c: gid_map[c] for c in used_codes if c in gid_map}
    if len(mapping) < len(used_codes):
        return None  # oracle must explain every used code
    decoded = "".join(mapping[c] for c in sorted(used_codes))
    if not _plausible(decoded):
        return None  # wrong glyph order (e.g. a metric clone) — reject
    return mapping


# --------------------------------------------------------------------------
# Stage 2: LLM context solver with cipher-consistency validation
# --------------------------------------------------------------------------

def _looks_garbled(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    odd = sum(1 for c in stripped if ord(c) >= 0x100 or ord(c) < 0x20)
    return odd / len(stripped) > 0.3


def _context_for_run(doc: fitz.Document, run: _Run, cache: dict) -> tuple:
    """(before, after) line text surrounding the damaged run.

    Matching by extracted string is unreliable — without /ToUnicode the
    extractor's fallback characters differ from the raw codes — so the
    damaged span is located by position instead.
    """
    if run.page not in cache:
        cache[run.page] = doc[run.page].get_text("dict").get("blocks", [])
    point = fitz.Point(run.x, run.y_top)
    for block in cache[run.page]:
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            rect = fitz.Rect(line["bbox"]) + (-3, -3, 3, 3)
            if not rect.contains(point):
                continue
            before_parts: list = []
            after_parts: list = []
            containing: list = []
            after_started = False
            for span in line.get("spans", []):
                s_rect = fitz.Rect(span["bbox"])
                text = span.get("text", "")
                if s_rect.x1 <= run.x + 1.0:
                    before_parts.append(text)
                elif s_rect.x0 <= run.x + 1.0:
                    containing.append(text)  # the damaged span itself
                else:
                    # The garbled tail of the damaged run may spill into
                    # its own span; skip leading garbage once.
                    if not after_started and _looks_garbled(text):
                        after_started = True
                        continue
                    after_started = True
                    after_parts.append(text)
            before = "".join(before_parts)
            after = "".join(after_parts)
            if not before and not after and containing:
                # The extractor merged everything into one span; salvage
                # the readable text around the garbled stretch.
                text = "".join(containing)
                garbled_idx = [
                    i for i, c in enumerate(text) if ord(c) >= 0x100
                ]
                if garbled_idx:
                    before = text[:garbled_idx[0]]
                    after = text[garbled_idx[-1] + 1:]
                else:
                    # The run starts inside this span; its text is the
                    # leading context (the tail may be a fallback render
                    # of the damaged glyphs themselves).
                    before = text
            if before or after:
                return before[-80:], after[:80]
            # else: an overlapping but unrelated line — keep searching
    return "", ""


def _cipher_group(font_obj, objgen) -> tuple:
    """Fonts that provably share one glyph-ID space share a cipher.

    Unembedded fonts naming the same family reference the same genuine
    font, so their codes decode identically — letting one run's answer
    constrain another's. Embedded subsets each get their own group.
    """
    try:
        descendant = font_obj["/DescendantFonts"][0]
        fd = descendant.get("/FontDescriptor", None)
        embedded = fd is not None and any(
            k in fd for k in ("/FontFile", "/FontFile2", "/FontFile3")
        )
    except Exception:
        embedded = True
    if embedded:
        return ("obj", objgen)
    # Styles of one vendor family are generated from the same glyph
    # order, so regular/bold/italic share the cipher (the per-font
    # metric verification still catches a wrong merge).
    family, _style = _style_key(str(font_obj.get("/BaseFont", "")))
    return ("family", family)


def _solve_with_llm(
    pdf_path: Path, font_runs: dict, broken: dict,
    allow_llm: bool = True,
) -> dict:
    """font objgen -> code->char mapping accepted by all validators.

    The dictionary/width/vote pre-solver always runs; the model is only
    consulted for what remains, and only when ``allow_llm`` is set.
    """
    groups: dict = {}        # group key -> list of font keys
    for key in font_runs:
        groups.setdefault(_cipher_group(broken[key], key), []).append(key)
    group_ids = {g: i for i, g in enumerate(groups)}

    # Deduplicate identical code sequences within a cipher group and
    # merge their contexts — repeated headers collapse to one item.
    unique: dict = {}        # (group, codes) -> list[(before, after)]
    with fitz.open(str(pdf_path)) as doc:
        first_page_text = doc[0].get_text()[:400] if doc.page_count else ""
        full_text = "\n".join(page.get_text() for page in doc)
        cache: dict = {}
        for group, keys in groups.items():
            for key in keys:
                for run in font_runs[key][:40]:
                    entry = unique.setdefault((group, tuple(run.codes)), [])
                    ctx = _context_for_run(doc, run, cache)
                    if ctx != ("", "") and ctx not in entry and len(entry) < 3:
                        entry.append(ctx)

    # Glyph-width candidate sets: for each code, which characters are
    # metrically possible. This prunes plausible-but-wrong guesses
    # before the model ever makes them.
    group_candidates: dict = {}
    for group, keys in groups.items():
        all_codes = {
            c for key in keys for run in font_runs[key] for c in run.codes
        }
        merged: dict = {}
        for key in keys:
            for code, cands in _candidates_for_codes(
                broken[key], all_codes
            ).items():
                merged.setdefault(code, cands)
        group_candidates[group] = merged

    items = []
    index = []               # aligned with items: (group, codes)
    for (group, codes), contexts in list(unique.items())[:40]:
        candidates = group_candidates.get(group, {})
        items.append({
            "id": len(items),
            "cipher": group_ids[group],
            "codes": list(codes),
            "length": len(codes),
            "contexts": [
                {"before": b, "after": a} for b, a in contexts
            ],
            "allowed": {
                str(c): candidates[c] for c in codes if c in candidates
            },
        })
        index.append((group, codes))

    if not items:
        return {}

    # Deterministic pre-solve with vote propagation. A solved item pins
    # its codes for the whole cipher group; pinned codes filter the
    # dictionary matches of the remaining items (or derive their text
    # outright), so one unique match can unlock everything — no model
    # required. A leftover shortlist becomes multiple-choice for the
    # model instead of free invention.
    auto_answers: dict = {}
    group_votes: dict = {g: {} for g in groups}

    def register(item_id: int, group, codes, text: str) -> bool:
        votes = group_votes[group]
        for code, char in zip(codes, text):
            seen = votes.get(code)
            if seen is not None and seen != char:
                return False
        for code, char in zip(codes, text):
            votes[code] = char
        auto_answers[item_id] = text
        return True

    pending = list(zip(items, index))
    progress = True
    while progress and pending:
        progress = False
        remaining = []
        for item, (group, codes) in pending:
            votes = group_votes[group]
            if all(c in votes for c in codes):
                # fully derived from already-solved sibling items
                if register(item["id"], group, codes,
                            "".join(votes[c] for c in codes)):
                    progress = True
                    continue
            cand_map = group_candidates.get(group, {})
            if all(c in cand_map for c in codes):
                matches = [
                    m for m in _dictionary_matches(list(codes), cand_map)
                    if all(
                        votes.get(c, ch) == ch
                        for c, ch in zip(codes, m)
                    )
                ]
                if len(matches) > 1:
                    # Documents repeat their vocabulary: candidates that
                    # occur verbatim in the intact text outrank ones
                    # that appear nowhere.
                    in_doc = [
                        m for m in matches
                        if m.strip() and m.strip() in full_text
                    ]
                    if in_doc:
                        matches = in_doc
                if len(matches) == 1 and register(
                    item["id"], group, codes, matches[0]
                ):
                    progress = True
                    continue
                if 1 < len(matches) <= 12:
                    item["suggestions"] = matches
            remaining.append((item, (group, codes)))
        pending = remaining

    # Multiple-choice resolution for shortlisted items: choosing among
    # dictionary words by context is far more reliable for small models
    # than free-form cipher solving; answers still face every validator.
    mcq = [
        it for it in items
        if it["id"] not in auto_answers and it.get("suggestions")
    ]
    if mcq and allow_llm and llm_client.is_available():
        questions = [{
            "id": it["id"],
            "line_before": it["contexts"][0]["before"] if it["contexts"] else "",
            "line_after": it["contexts"][0]["after"] if it["contexts"] else "",
            "options": it["suggestions"],
        } for it in mcq]
        mcq_prompt = (
            "Short pieces of text are missing from lines of a document "
            f"named {pdf_path.name!r}. For each item choose which option "
            "is the missing text, judging by the surrounding line text "
            "(line_before + MISSING + line_after). Respond with JSON: "
            '[{"id": <id>, "choice": "<exactly one of the options>"}].\n\n'
            + json.dumps(questions, ensure_ascii=False)
        )
        try:
            response = llm_client.complete(
                mcq_prompt, json_mode=True, max_tokens=1024)
            for entry in json.loads(response.text):
                item_id = int(entry["id"])
                choice = str(entry.get("choice", entry.get("text", "")))
                match = next(
                    (it for it in mcq if it["id"] == item_id), None)
                if match is not None and choice in match["suggestions"]:
                    auto_answers[item_id] = choice
        except Exception:
            pass  # unresolved items fall through to the cipher prompt

    ask_items = [it for it in items if it["id"] not in auto_answers]

    prompt = (
        "A PDF lost the character mapping for some text runs. Each "
        "damaged run is a sequence of numeric glyph codes; infer the "
        "original characters from the surrounding line text given in "
        "`contexts`. Items sharing a `cipher` value use the same "
        "substitution: the same code number always decodes to the same "
        "single character (letters, digits, spaces or punctuation). "
        "When `allowed` lists characters for a code, the decoded "
        "character for that code MUST be one of them (they match the "
        "glyph's measured width). When `suggestions` lists complete "
        "candidate answers, pick the one that fits the context.\n"
        "Respond with JSON: "
        '[{"id": <id>, "text": "<the decoded characters>"}]. '
        "Each text MUST be exactly `length` characters long (count "
        "spaces; a trailing space counts). Cross-check your answers: "
        "shared codes across items must agree.\n\n"
        f"Document filename: {pdf_path.name}\n"
        f"First page text (for context): {first_page_text!r}\n\n"
        + json.dumps(ask_items, ensure_ascii=False)
    )
    def ask(full_prompt: str) -> dict:
        response = llm_client.complete(full_prompt, json_mode=True,
                                       max_tokens=2048)
        return {
            int(a["id"]): str(a["text"])
            for a in json.loads(response.text)
        }

    def repair(item: dict, answer: Optional[str]) -> Optional[str]:
        """Mechanically fix off-by-one trailing-space mistakes."""
        if answer is None:
            return None
        codes = item["codes"]
        allowed_last = item["allowed"].get(str(codes[-1]), "")
        if len(answer) == item["length"] - 1 and " " in allowed_last:
            return answer + " "
        if len(answer) == item["length"] + 1 and answer.endswith(" "):
            return answer[:-1]
        return answer

    def problem(item: dict, answer: Optional[str]) -> Optional[str]:
        if answer is None:
            return "no answer given"
        if len(answer) != item["length"]:
            return (f"answer {answer!r} has {len(answer)} characters, "
                    f"need exactly {item['length']}")
        for code, char in zip(item["codes"], answer):
            allowed = item["allowed"].get(str(code))
            if allowed and char not in allowed:
                return (f"character {char!r} is not allowed for code "
                        f"{code}; allowed characters: {allowed!r}")
        return None

    answers: dict = dict(auto_answers)
    if ask_items and allow_llm:
        try:
            answers.update(ask(prompt))
            for _ in range(2):  # feedback retries for flaky answers
                failed = []
                for item in ask_items:
                    answers[item["id"]] = repair(
                        item, answers.get(item["id"]))
                    reason = problem(item, answers.get(item["id"]))
                    if reason is not None:
                        failed.append({**item,
                                       "previous_answer":
                                           answers.get(item["id"]),
                                       "problem": reason})
                if not failed:
                    break
                retry = ask(
                    prompt
                    + "\n\nThese answers were invalid — return corrected "
                    "JSON for ONLY these items:\n"
                    + json.dumps(failed, ensure_ascii=False)
                )
                answers.update(retry)
            else:
                # retries exhausted; final repair pass before validation
                for item in ask_items:
                    answers[item["id"]] = repair(
                        item, answers.get(item["id"]))
        except Exception:
            return {}

    # Validator 1 — cipher consistency: every run solved, lengths exact,
    # one code -> exactly one character within a group. A failure only
    # disqualifies its own group; solid groups still land.
    votes: dict = {g: {} for g in groups}
    bad_groups: set = set()
    for item_id, (group, codes) in enumerate(index):
        answer = answers.get(item_id)
        if answer is None or len(answer) != len(codes):
            bad_groups.add(group)
            continue
        for code, char in zip(codes, answer):
            seen = votes[group].get(code)
            if seen is not None and seen != char:
                bad_groups.add(group)  # contradiction — hallucination
                break
            votes[group][code] = char

    # Validators 2+3 — plausibility and glyph metrics, per font object.
    result: dict = {}
    for group, keys in groups.items():
        if group in bad_groups:
            continue
        mapping = votes.get(group, {})
        if not mapping:
            continue
        accepted: dict = {}
        for key in keys:
            used = {c for run in font_runs[key] for c in run.codes}
            if not used <= set(mapping):
                accepted = {}
                break
            font_map = {c: mapping[c] for c in used}
            if not _plausible("".join(font_map[c] for c in sorted(used))):
                accepted = {}
                break
            if _verify_with_metrics(broken[key], font_map) is False:
                accepted = {}  # widths contradict — reject whole group
                break
            accepted[key] = font_map
        result.update(accepted)
    return result


# --------------------------------------------------------------------------
# ToUnicode transfer across a Ghostscript re-distill
# --------------------------------------------------------------------------

_HEX_PAIR = r"<([0-9A-Fa-f]+)>"


def _parse_tounicode(data: bytes) -> dict:
    """code -> unicode string from a ToUnicode CMap stream."""
    import re as _re

    text = data.decode("latin-1", "replace")
    mapping: dict = {}
    for body in _re.findall(
        r"beginbfchar(.*?)endbfchar", text, _re.S
    ):
        for src, dst in _re.findall(_HEX_PAIR + r"\s+" + _HEX_PAIR, body):
            code = int(src, 16)
            chars = bytes.fromhex(dst).decode("utf-16-be", "replace")
            mapping.setdefault(code, chars)
    for body in _re.findall(
        r"beginbfrange(.*?)endbfrange", text, _re.S
    ):
        for lo, hi, dst in _re.findall(
            _HEX_PAIR + r"\s+" + _HEX_PAIR + r"\s+" + _HEX_PAIR, body
        ):
            start, end = int(lo, 16), int(hi, 16)
            base = int(dst, 16)
            for offset in range(min(end - start, 0xFFFF) + 1):
                chars = chr(base + offset)
                mapping.setdefault(start + offset, chars)
        for lo, hi, arr in _re.findall(
            _HEX_PAIR + r"\s+" + _HEX_PAIR + r"\s+\[(.*?)\]", body, _re.S
        ):
            start = int(lo, 16)
            for offset, dst in enumerate(_re.findall(_HEX_PAIR, arr)):
                chars = bytes.fromhex(dst).decode("utf-16-be", "replace")
                mapping.setdefault(start + offset, chars)
    return mapping


def _stripped_name(font_obj) -> str:
    name = str(font_obj.get("/BaseFont", "")).lstrip("/")
    return name.split("+", 1)[1] if "+" in name else name


def transfer_tounicode(
    pre_gs_pdf: PathLike, post_gs_pdf: PathLike, output_pdf: PathLike
) -> int:
    """Re-attach Unicode maps a Ghostscript re-distill dropped.

    pdfwrite sometimes rebuilds an embedded subset (new XXXXXX+ prefix)
    without carrying its /ToUnicode over, even though the character
    codes are preserved. The pre-distill file is the oracle: its map for
    the same-named font is applied to the rebuilt font, accepted only if
    it covers every code the rebuilt font actually uses and the decoded
    text reads as prose. Returns the number of fonts repaired (the
    output file is written only when > 0).
    """
    source_maps: dict = {}
    with pikepdf.open(str(pre_gs_pdf)) as pre:
        for obj in pre.objects:
            try:
                if not isinstance(obj, pikepdf.Dictionary):
                    continue
                if (
                    str(obj.get("/Type", "")) != "/Font"
                    or str(obj.get("/Subtype", "")) != "/Type0"
                    or "/ToUnicode" not in obj
                ):
                    continue
                mapping = _parse_tounicode(obj["/ToUnicode"].read_bytes())
                if mapping:
                    source_maps.setdefault(
                        _stripped_name(obj), []).append(mapping)
            except Exception:
                continue
    if not source_maps:
        return 0

    fixed = 0
    with pikepdf.open(str(post_gs_pdf)) as post:
        broken = _broken_type0_fonts(post)
        if not broken:
            return 0
        font_runs = _collect_runs(post, broken)
        for key, runs in font_runs.items():
            font_obj = broken[key]
            used = {c for run in runs for c in run.codes}
            for mapping in source_maps.get(_stripped_name(font_obj), []):
                if not used <= set(mapping):
                    continue
                decoded = "".join(mapping[c] for c in sorted(used))
                if not _plausible(decoded):
                    continue
                font_obj["/ToUnicode"] = post.make_stream(
                    _build_cmap_stream(
                        {c: mapping[c] for c in used}))
                fixed += 1
                break
        if fixed:
            post.save(str(output_pdf))
    return fixed


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def recover_missing_unicode(
    source_pdf: PathLike,
    output_pdf: PathLike,
    *,
    use_llm: bool = False,
) -> RecoveryReport:
    """Write /ToUnicode maps recovered for cipher fonts; report what happened.

    ``output_pdf`` is only written when at least one font was fixed.
    """
    source_pdf = Path(source_pdf)
    output_pdf = Path(output_pdf)
    report = RecoveryReport()

    with pikepdf.open(str(source_pdf)) as pdf:
        broken = _broken_type0_fonts(pdf)
        if not broken:
            return report
        font_runs = _collect_runs(pdf, broken)
        report.fonts_found = len(font_runs)
        if not font_runs:
            return report

        solved: dict = {}
        oracle_pending: dict = {}
        for key, runs in font_runs.items():
            used = {c for run in runs for c in run.codes}
            mapping = _try_oracle(broken[key], used)
            if mapping:
                solved[key] = mapping
                report.methods[
                    str(broken[key].get("/BaseFont", "?"))] = "oracle"
            else:
                oracle_pending[key] = runs

        if oracle_pending:
            context_solved = _solve_with_llm(
                source_pdf, oracle_pending, broken,
                allow_llm=use_llm and llm_client.is_available(),
            )
            for key, mapping in context_solved.items():
                solved[key] = mapping
                report.methods[
                    str(broken[key].get("/BaseFont", "?"))] = "context"

        for key in font_runs:
            if key not in solved:
                report.unresolved.append(
                    str(broken[key].get("/BaseFont", "?")))

        if not solved:
            return report

        for key, mapping in solved.items():
            broken[key]["/ToUnicode"] = pdf.make_stream(
                _build_cmap_stream(mapping))
        report.fonts_fixed = len(solved)
        pdf.save(str(output_pdf))

    return report


__all__ = [
    "recover_missing_unicode",
    "transfer_tounicode",
    "RecoveryReport",
]
