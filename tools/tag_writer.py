"""
Pikepdf-based tag writer.

Translates a ``TaggedDocument`` structure tree into real PDF /StructTreeRoot
objects with /P parent references, wraps everything in a /Document root
element, and sets the document-level accessibility metadata PDF/UA-1
requires: /MarkInfo /Marked true, /Lang, XMP dc:title,
/ViewerPreferences /DisplayDocTitle true, and the pdfuaid:part identifier.

Week 8 additions:

- **MCID content tagging** — page content streams are rewritten so every
  text-show / image operator is wrapped in ``BDC <</MCID n>> ... EMC``
  marked-content sequences matched (by position) to the structure
  elements that describe them. Content that matches no structure element
  is wrapped as an /Artifact so no rendered content is left untagged.
- **Populated /ParentTree** — a real number tree maps every page's
  /StructParents entry to its MCID → StructElem array, and every tagged
  annotation's /StructParent to its element.
- **Link / annotation tagging** — /Link annotations become <Link>
  structure elements with OBJR kids (plus a /Contents alternate
  description); /Widget annotations become <Form> elements; pages with
  annotations get /Tabs /S.
- **Table header attributes** — <TH> elements carry
  ``/A <</O /Table /Scope ...>>``.
- **Title / language** — document title now prefers an explicit caller
  value, then existing DocInfo or XMP metadata, and only then falls back
  to the filename; /Lang is caller-overridable.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional, Union

import pikepdf
from pikepdf import Dictionary, Name, Operator, String

from models.schemas import StructureTag, TaggedDocument
from tools.unicode_mapper import synthesize_tounicode


PathLike = Union[str, Path]

ROLE_MAP = {
    "H1": "/H1",
    "H2": "/H2",
    "H3": "/H3",
    "H4": "/H4",
    "H5": "/H5",
    "H6": "/H6",
    "P": "/P",
    "L": "/L",
    "LI": "/LI",
    "Lbl": "/Lbl",
    "LBody": "/LBody",
    "Table": "/Table",
    "TR": "/TR",
    "TH": "/TH",
    "TD": "/TD",
    "Figure": "/Figure",
    "Caption": "/Caption",
    "Link": "/Link",
    "TOC": "/TOC",
    "TOCI": "/TOCI",
}
# "Artifact" is intentionally absent from ROLE_MAP: artifacts are marked
# content, not structure elements (ISO 14289-1). Artifact-tagged nodes are
# skipped when building the structure tree.

# Operators that *paint* something and therefore must live inside either a
# tagged marked-content sequence or an /Artifact sequence (ISO 14289-1 7.1).
_TEXT_SHOW_OPS = {"Tj", "TJ", "'", '"'}
_PATH_PAINT_OPS = {"S", "s", "f", "F", "f*", "B", "B*", "b", "b*"}
_PATH_CONSTRUCT_OPS = {"m", "l", "c", "v", "y", "h", "re"}

# Matching tolerance (PDF points) when locating content inside an element bbox.
_TOL = 3.0


class _Mat:
    """Minimal 2D affine matrix (PDF row-vector convention)."""

    __slots__ = ("a", "b", "c", "d", "e", "f")

    def __init__(self, a=1.0, b=0.0, c=0.0, d=1.0, e=0.0, f=0.0):
        self.a, self.b, self.c, self.d, self.e, self.f = (
            float(a), float(b), float(c), float(d), float(e), float(f)
        )

    def mul(self, other: "_Mat") -> "_Mat":
        """Return self ∘ other (apply self first, then other)."""
        return _Mat(
            self.a * other.a + self.b * other.c,
            self.a * other.b + self.b * other.d,
            self.c * other.a + self.d * other.c,
            self.c * other.b + self.d * other.d,
            self.e * other.a + self.f * other.c + other.e,
            self.e * other.b + self.f * other.d + other.f,
        )

    def apply(self, x: float, y: float) -> tuple[float, float]:
        return (
            self.a * x + self.c * y + self.e,
            self.b * x + self.d * y + self.f,
        )


class _Leaf:
    """A structure element that owns a region of page content."""

    __slots__ = ("elem", "role", "page", "x0", "y0", "x1", "y1", "kind", "area")

    def __init__(self, elem, role, bbox, kind):
        self.elem = elem
        self.role = role
        self.page = bbox.page
        self.x0, self.y0, self.x1, self.y1 = bbox.x0, bbox.y0, bbox.x1, bbox.y1
        self.kind = kind  # "text" | "figure"
        self.area = max(self.x1 - self.x0, 0.0) * max(self.y1 - self.y0, 0.0)

    def contains(self, x: float, y_top: float) -> bool:
        return (
            self.x0 - _TOL <= x <= self.x1 + _TOL
            and self.y0 - _TOL <= y_top <= self.y1 + _TOL
        )


def _make_struct_elem(
    pdf: pikepdf.Pdf,
    tag: StructureTag,
    parent: pikepdf.Object,
    leaves: list[_Leaf],
) -> Optional[pikepdf.Object]:
    """Create one indirect structure element carrying a /P parent reference."""
    if tag.name == "Artifact":
        return None  # decorative content does not belong in the structure tree

    role = ROLE_MAP.get(tag.name, "/P")
    elem = pdf.make_indirect(
        Dictionary(
            {
                "/Type": Name("/StructElem"),
                "/S": Name(role),
                "/P": parent,
            }
        )
    )

    if tag.text:
        elem["/ActualText"] = String(tag.text[:2000])

    if tag.alt_text:
        elem["/Alt"] = String(tag.alt_text[:2000])

    if tag.lang:
        elem["/Lang"] = String(tag.lang)

    if tag.name == "TH":
        scope = tag.scope or "Column"
        elem["/A"] = Dictionary(
            {"/O": Name("/Table"), "/Scope": Name(f"/{scope}")}
        )

    if tag.children:
        child_elems = [
            c
            for c in (
                _make_struct_elem(pdf, child, elem, leaves)
                for child in tag.children
            )
            if c is not None
        ]
        if child_elems:
            elem["/K"] = pikepdf.Array(child_elems)
    elif tag.bbox is not None:
        kind = "figure" if tag.name == "Figure" else "text"
        leaves.append(_Leaf(elem, role, tag.bbox, kind))

    return elem


def _image_xobject_names(pdf: pikepdf.Pdf, page_obj) -> set[str]:
    """Names in the page's /Resources /XObject dict that are images."""
    names: set[str] = set()
    resources = page_obj.get("/Resources", None)
    if resources is None:
        return names
    xobjects = resources.get("/XObject", None)
    if xobjects is None:
        return names
    for key in xobjects.keys():
        try:
            xobj = xobjects[key]
            if str(xobj.get("/Subtype", "")) == "/Image":
                names.add(str(key))
        except Exception:
            continue
    return names


def _inject_mcids(
    pdf: pikepdf.Pdf,
    page,
    page_height: float,
    leaves: list[_Leaf],
) -> list[pikepdf.Object]:
    """Rewrite one page's content stream with marked-content sequences.

    Returns the MCID → StructElem list for the page (index == MCID).
    Content that matches no leaf is wrapped as an /Artifact.
    """
    try:
        instructions = list(pikepdf.parse_content_stream(page))
    except Exception:
        return []

    image_names = _image_xobject_names(pdf, page.obj)

    new_instr: list = []
    mcid_elems: list[pikepdf.Object] = []
    elem_open: Optional[object] = None  # StructElem of the open BDC, or
    # "artifact" sentinel when an /Artifact BMC is open, or None.
    mc_keep_stack: list[bool] = []  # pre-existing BMC/BDC: kept or dropped
    ctm = _Mat()
    ctm_stack: list[_Mat] = []
    tm = _Mat()
    tlm = _Mat()
    leading = 0.0
    pending_path: list = []

    def close_seq() -> None:
        nonlocal elem_open
        if elem_open is not None:
            new_instr.append(
                pikepdf.ContentStreamInstruction([], Operator("EMC"))
            )
            elem_open = None

    def open_for(leaf: Optional[_Leaf]) -> None:
        """Ensure the right marked-content sequence is open."""
        nonlocal elem_open
        target = leaf.elem if leaf is not None else "artifact"
        if elem_open is target:
            return
        close_seq()
        if leaf is None:
            new_instr.append(
                pikepdf.ContentStreamInstruction(
                    [Name("/Artifact")], Operator("BMC")
                )
            )
            elem_open = "artifact"
        else:
            mcid = len(mcid_elems)
            props = Dictionary({"/MCID": mcid})
            new_instr.append(
                pikepdf.ContentStreamInstruction(
                    [Name(leaf.role), props], Operator("BDC")
                )
            )
            mcid_elems.append(leaf.elem)
            elem_open = leaf.elem

    def best_leaf(x: float, y_top: float, kind: str) -> Optional[_Leaf]:
        candidates = [
            lf for lf in leaves if lf.kind == kind and lf.contains(x, y_top)
        ]
        if not candidates:
            return None
        return min(candidates, key=lambda lf: lf.area)

    def flush_path(paint_op=None) -> None:
        """Emit buffered path-construction ops (wrapped as artifact if painted)."""
        nonlocal pending_path
        if not pending_path and paint_op is None:
            return
        if paint_op is not None and str(paint_op.operator) != "n":
            close_seq()
            new_instr.append(
                pikepdf.ContentStreamInstruction(
                    [Name("/Artifact")], Operator("BMC")
                )
            )
            new_instr.extend(pending_path)
            new_instr.append(paint_op)
            new_instr.append(
                pikepdf.ContentStreamInstruction([], Operator("EMC"))
            )
        else:
            new_instr.extend(pending_path)
            if paint_op is not None:
                new_instr.append(paint_op)
        pending_path = []

    for instr in instructions:
        # Inline images parse to a dedicated type in pikepdf.
        if isinstance(instr, pikepdf.ContentStreamInlineImage):
            close_seq()
            flush_path()
            new_instr.append(
                pikepdf.ContentStreamInstruction(
                    [Name("/Artifact")], Operator("BMC")
                )
            )
            new_instr.append(instr)
            new_instr.append(
                pikepdf.ContentStreamInstruction([], Operator("EMC"))
            )
            continue

        op = str(instr.operator)
        operands = instr.operands

        if op in _PATH_CONSTRUCT_OPS or (pending_path and op in ("W", "W*")):
            pending_path.append(instr)
            continue
        if op in _PATH_PAINT_OPS or op == "n":
            flush_path(paint_op=instr)
            continue
        if pending_path:
            # Path was abandoned without painting; emit as-is.
            flush_path()

        if op == "q":
            ctm_stack.append(ctm)
            new_instr.append(instr)
        elif op == "Q":
            ctm = ctm_stack.pop() if ctm_stack else _Mat()
            new_instr.append(instr)
        elif op == "cm" and len(operands) == 6:
            ctm = _Mat(*[float(v) for v in operands]).mul(ctm)
            new_instr.append(instr)
        elif op == "BT":
            close_seq()
            tm = _Mat()
            tlm = _Mat()
            new_instr.append(instr)
        elif op == "ET":
            close_seq()
            new_instr.append(instr)
        elif op == "Tm" and len(operands) == 6:
            tm = _Mat(*[float(v) for v in operands])
            tlm = tm
            new_instr.append(instr)
        elif op in ("Td", "TD") and len(operands) == 2:
            if op == "TD":
                leading = -float(operands[1])
            shift = _Mat(1, 0, 0, 1, float(operands[0]), float(operands[1]))
            tlm = shift.mul(tlm)
            tm = tlm
            new_instr.append(instr)
        elif op == "TL" and len(operands) == 1:
            leading = float(operands[0])
            new_instr.append(instr)
        elif op == "T*":
            tlm = _Mat(1, 0, 0, 1, 0, -leading).mul(tlm)
            tm = tlm
            new_instr.append(instr)
        elif op in _TEXT_SHOW_OPS:
            if op in ("'", '"'):  # both imply a T* first
                tlm = _Mat(1, 0, 0, 1, 0, -leading).mul(tlm)
                tm = tlm
            x, y = tm.mul(ctm).apply(0.0, 0.0)
            leaf = best_leaf(x, page_height - y, "text")
            open_for(leaf)
            new_instr.append(instr)
        elif op == "Do" and operands and str(operands[0]) in image_names:
            x, y = ctm.apply(0.5, 0.5)  # centre of the placed unit square
            leaf = best_leaf(x, page_height - y, "figure")
            open_for(leaf)
            new_instr.append(instr)
            close_seq()
        elif op == "sh":
            close_seq()
            new_instr.append(
                pikepdf.ContentStreamInstruction(
                    [Name("/Artifact")], Operator("BMC")
                )
            )
            new_instr.append(instr)
            new_instr.append(
                pikepdf.ContentStreamInstruction([], Operator("EMC"))
            )
        elif op in ("BMC", "BDC"):
            # Pre-existing marked content. The source structure tree is
            # replaced wholesale, so original tag/artifact sequences can
            # only produce illegal nesting around ours (ISO 14289-1 7.1:
            # tagged content inside Artifact and vice versa). Drop them —
            # except optional-content /OC blocks, which control visibility.
            keep = (
                op == "BDC"
                and len(operands) >= 1
                and str(operands[0]) == "/OC"
            )
            mc_keep_stack.append(keep)
            if keep:
                close_seq()
                new_instr.append(instr)
        elif op == "EMC":
            keep = mc_keep_stack.pop() if mc_keep_stack else False
            if keep:
                close_seq()
                new_instr.append(instr)
        else:
            new_instr.append(instr)

    flush_path()
    close_seq()

    try:
        data = pikepdf.unparse_content_stream(new_instr)
    except Exception:
        return []
    page.obj["/Contents"] = pdf.make_stream(data)
    return mcid_elems


def _attach_mcids_to_elems(
    page_obj, mcid_elems: list[pikepdf.Object]
) -> None:
    """Set /Pg and integer-MCID /K kids on each leaf element."""
    per_elem: dict[int, tuple[pikepdf.Object, list[int]]] = {}
    for mcid, elem in enumerate(mcid_elems):
        key = id(elem)
        per_elem.setdefault(key, (elem, []))[1].append(mcid)
    for elem, mcids in per_elem.values():
        elem["/Pg"] = page_obj
        if len(mcids) == 1:
            elem["/K"] = mcids[0]
        else:
            elem["/K"] = pikepdf.Array(mcids)


def _alt_for_link(annot) -> str:
    """Best-effort alternate description for a link annotation."""
    action = annot.get("/A", None)
    if action is not None:
        uri = action.get("/URI", None)
        if uri is not None:
            return f"Link: {uri}"
    if annot.get("/Dest", None) is not None:
        return "Link within this document"
    return "Link"


def _tag_annotations(
    pdf: pikepdf.Pdf,
    page,
    doc_elem: pikepdf.Object,
    extra_doc_kids: list[pikepdf.Object],
    parent_tree_nums: list,
    next_key: int,
) -> int:
    """Wrap page annotations in structure elements; returns updated next_key."""
    annots = page.obj.get("/Annots", None)
    if annots is None or len(annots) == 0:
        return next_key

    # PDF/UA-1 7.18.3: pages with annotations need a structure-based tab order.
    page.obj["/Tabs"] = Name("/S")

    for annot in annots:
        subtype = str(annot.get("/Subtype", ""))
        if subtype == "/Link":
            role = "/Link"
            if "/Contents" not in annot:
                annot["/Contents"] = String(_alt_for_link(annot))
        elif subtype == "/Widget":
            role = "/Form"
        elif subtype == "/Popup":
            # Explicitly exempt from structure (ISO 14289-1); a stale key
            # would dangle once the ParentTree is rebuilt.
            if "/StructParent" in annot:
                del annot["/StructParent"]
            continue
        else:
            role = "/Annot"

        elem = pdf.make_indirect(
            Dictionary(
                {
                    "/Type": Name("/StructElem"),
                    "/S": Name(role),
                    "/P": doc_elem,
                    "/Pg": page.obj,
                    "/K": Dictionary(
                        {"/Type": Name("/OBJR"), "/Obj": annot}
                    ),
                }
            )
        )
        if role == "/Link":
            elem["/Alt"] = String(str(annot.get("/Contents", "Link")))
        annot["/StructParent"] = next_key
        parent_tree_nums.append(next_key)
        parent_tree_nums.append(elem)
        extra_doc_kids.append(elem)
        next_key += 1
    return next_key


def _fix_font_dicts(pdf: pikepdf.Pdf) -> None:
    """Repair embedded-font dictionaries that violate PDF/UA font rules.

    - CIDFontType2 fonts must carry an explicit /CIDToGIDMap
      (ISO 32000-1 Table 117; veraPDF UA-1 7.21.3.2). /Identity is the
      spec default, so making it explicit never changes rendering.
    - A /CIDSet stream that omits glyphs fails veraPDF 7.21.4.2; the
      entry is optional in PDF/UA-1, so dropping it is the standard
      lossless repair.
    """
    for obj in pdf.objects:
        try:
            if not isinstance(obj, pikepdf.Dictionary):
                continue
            if (
                str(obj.get("/Subtype", "")) == "/CIDFontType2"
                and "/CIDToGIDMap" not in obj
            ):
                obj["/CIDToGIDMap"] = Name("/Identity")
            if str(obj.get("/Type", "")) == "/FontDescriptor" and "/CIDSet" in obj:
                del obj["/CIDSet"]
        except Exception:
            continue


def _normalize_xmp_about(pdf: pikepdf.Pdf) -> None:
    """Give every XMP rdf:Description the same (empty) rdf:about.

    Acrobat-era producers write rdf:about="uuid:..."; pikepdf appends new
    properties under rdf:about="". veraPDF then treats them as different
    resources and reports dc:title / pdfuaid:part as missing even though
    both are present (clauses 7.1 and 5).
    """
    try:
        raw = pdf.Root["/Metadata"].read_bytes()
        fixed = re.sub(rb'rdf:about="[^"]*"', b'rdf:about=""', raw)
        if fixed != raw:
            stream = pdf.make_stream(fixed)
            stream["/Type"] = Name("/Metadata")
            stream["/Subtype"] = Name("/XML")
            pdf.Root["/Metadata"] = stream
    except Exception:
        pass


def _add_outline(pdf: pikepdf.Pdf, structure: list[StructureTag]) -> int:
    """Generate document bookmarks from H1–H3 headings (WCAG 2.4.5).

    Long documents without an outline escalate as 'no bookmarks'; the
    heading structure the tagging agent already extracted is exactly the
    outline a sighted user would skim, so write it as one. An existing
    outline is always kept.
    """
    try:
        existing = pdf.Root.get("/Outlines", None)
        if existing is not None and existing.get("/First", None) is not None:
            return 0
    except Exception:
        return 0

    entries: list[tuple[int, str, int, float]] = []

    def walk(tags: list[StructureTag]) -> None:
        for tag in tags:
            if (
                tag.name in ("H1", "H2", "H3")
                and tag.text
                and tag.bbox is not None
            ):
                entries.append(
                    (
                        int(tag.name[1]),
                        tag.text.strip()[:80],
                        tag.bbox.page,
                        tag.bbox.y0,
                    )
                )
            walk(tag.children)

    walk(structure)
    if not entries:
        return 0

    added = 0
    with pdf.open_outline() as outline:
        stack: list[tuple[int, pikepdf.OutlineItem]] = []
        for level, title_text, page_index, y_top in entries:
            if page_index < 0 or page_index >= len(pdf.pages):
                continue
            page = pdf.pages[page_index]
            try:
                mediabox = [float(v) for v in page.obj["/MediaBox"]]
                top = mediabox[3] - y_top
            except Exception:
                top = 792.0 - y_top
            dest = pikepdf.Array(
                [page.obj, Name("/XYZ"), 0, round(top, 2), 0]
            )
            item = pikepdf.OutlineItem(title_text, destination=dest)
            while stack and stack[-1][0] >= level:
                stack.pop()
            if stack:
                stack[-1][1].children.append(item)
            else:
                outline.root.append(item)
            stack.append((level, item))
            added += 1
    return added


def _resolve_title(
    pdf: pikepdf.Pdf, source_pdf: Path, explicit: Optional[str]
) -> str:
    if explicit and explicit.strip():
        return explicit.strip()
    try:
        info_title = str(pdf.docinfo.get("/Title", "")).strip()
        if info_title:
            return info_title
    except Exception:
        pass
    try:
        with pdf.open_metadata() as meta:
            xmp_title = (
                meta.get("{http://purl.org/dc/elements/1.1/}title", "") or ""
            ).strip()
        if xmp_title:
            return xmp_title
    except Exception:
        pass
    return source_pdf.stem.replace("_", " ").title()


def write_tagged_pdf(
    source_pdf: PathLike,
    tagged: TaggedDocument,
    output_pdf: PathLike,
    *,
    title: Optional[str] = None,
    lang: Optional[str] = None,
) -> None:
    """Write a tagged PDF with structure tree, MCID-linked marked content,
    a populated /ParentTree, tagged annotations, and accessibility metadata."""
    source_pdf = Path(source_pdf)
    output_pdf = Path(output_pdf)

    with pikepdf.open(str(source_pdf)) as pdf:
        pdf.Root["/MarkInfo"] = Dictionary({"/Marked": True})

        if lang and lang.strip():
            pdf.Root["/Lang"] = String(lang.strip())
        elif "/Lang" not in pdf.Root:
            pdf.Root["/Lang"] = String("en-US")

        # PDF/UA-1 requires the window title to come from the document title.
        vp = pdf.Root.get("/ViewerPreferences", None)
        if vp is None:
            pdf.Root["/ViewerPreferences"] = Dictionary({"/DisplayDocTitle": True})
        else:
            vp["/DisplayDocTitle"] = True

        doc_title = _resolve_title(pdf, source_pdf, title)
        with pdf.open_metadata() as meta:
            meta["{http://purl.org/dc/elements/1.1/}title"] = doc_title
            # PDF/UA identifier (ISO 14289-1 clause 5)
            meta["{http://www.aiim.org/pdfua/ns/id/}part"] = "1"
        _normalize_xmp_about(pdf)
        try:
            pdf.docinfo["/Title"] = String(doc_title)
        except Exception:
            pass

        _fix_font_dicts(pdf)
        # Fonts Ghostscript embedded (or originals) may still lack the
        # Unicode mapping PDF/UA 7.21.7 requires; derive it from the
        # embedded font program instead of escalating to a human.
        synthesize_tounicode(pdf)

        # Structure tree: /StructTreeRoot -> /Document -> tagged content.
        struct_tree_root = pdf.make_indirect(
            Dictionary({"/Type": Name("/StructTreeRoot")})
        )
        doc_elem = pdf.make_indirect(
            Dictionary(
                {
                    "/Type": Name("/StructElem"),
                    "/S": Name("/Document"),
                    "/P": struct_tree_root,
                }
            )
        )

        leaves: list[_Leaf] = []
        top_level_elems = [
            e
            for e in (
                _make_struct_elem(pdf, tag, doc_elem, leaves)
                for tag in tagged.structure
            )
            if e is not None
        ]

        # --- MCID content tagging + ParentTree --------------------------------
        parent_tree_nums: list = []
        next_key = 0
        extra_doc_kids: list[pikepdf.Object] = []

        for page_index, page in enumerate(pdf.pages):
            try:
                mediabox = [float(v) for v in page.obj["/MediaBox"]]
                page_height = mediabox[3] - mediabox[1]
            except Exception:
                page_height = 792.0

            # Stale keys from a replaced source structure tree would point
            # into the wrong slots of our rebuilt /ParentTree.
            if "/StructParents" in page.obj:
                del page.obj["/StructParents"]

            page_leaves = [lf for lf in leaves if lf.page == page_index]
            mcid_elems = _inject_mcids(pdf, page, page_height, page_leaves)
            if mcid_elems:
                _attach_mcids_to_elems(page.obj, mcid_elems)
                page.obj["/StructParents"] = next_key
                parent_tree_nums.append(next_key)
                parent_tree_nums.append(pikepdf.Array(mcid_elems))
                next_key += 1

            next_key = _tag_annotations(
                pdf, page, doc_elem, extra_doc_kids, parent_tree_nums, next_key
            )

        all_doc_kids = top_level_elems + extra_doc_kids
        if all_doc_kids:
            doc_elem["/K"] = pikepdf.Array(all_doc_kids)

        struct_tree_root["/K"] = doc_elem
        struct_tree_root["/ParentTree"] = pdf.make_indirect(
            Dictionary({"/Nums": pikepdf.Array(parent_tree_nums)})
        )
        struct_tree_root["/ParentTreeNextKey"] = next_key

        pdf.Root["/StructTreeRoot"] = struct_tree_root
        _add_outline(pdf, tagged.structure)
        pdf.save(str(output_pdf))


__all__ = ["write_tagged_pdf"]
