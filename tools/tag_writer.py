"""
Pikepdf-based tag writer.

Translates a ``TaggedDocument`` structure tree into real PDF /StructTreeRoot
objects with /P parent references, wraps everything in a /Document root
element, and sets the document-level accessibility metadata PDF/UA-1
requires: /MarkInfo /Marked true, /Lang, XMP dc:title,
/ViewerPreferences /DisplayDocTitle true, and the pdfuaid:part identifier.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Union

import pikepdf
from pikepdf import Dictionary, Name, String

from models.schemas import StructureTag, TaggedDocument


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


def _make_struct_elem(
    pdf: pikepdf.Pdf, tag: StructureTag, parent: pikepdf.Object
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

    if tag.children:
        child_elems = [
            c
            for c in (_make_struct_elem(pdf, child, elem) for child in tag.children)
            if c is not None
        ]
        if child_elems:
            elem["/K"] = pikepdf.Array(child_elems)

    return elem


def write_tagged_pdf(
    source_pdf: PathLike,
    tagged: TaggedDocument,
    output_pdf: PathLike,
) -> None:
    """Write a tagged PDF with structure tree and accessibility metadata."""
    source_pdf = Path(source_pdf)
    output_pdf = Path(output_pdf)

    with pikepdf.open(str(source_pdf)) as pdf:
        pdf.Root["/MarkInfo"] = Dictionary({"/Marked": True})

        if "/Lang" not in pdf.Root:
            pdf.Root["/Lang"] = String("en-US")

        # PDF/UA-1 requires the window title to come from the document title.
        vp = pdf.Root.get("/ViewerPreferences", None)
        if vp is None:
            pdf.Root["/ViewerPreferences"] = Dictionary({"/DisplayDocTitle": True})
        else:
            vp["/DisplayDocTitle"] = True

        title = source_pdf.stem.replace("_", " ").title()
        with pdf.open_metadata() as meta:
            meta["{http://purl.org/dc/elements/1.1/}title"] = title
            # PDF/UA identifier (ISO 14289-1 clause 5)
            meta["{http://www.aiim.org/pdfua/ns/id/}part"] = "1"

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

        top_level_elems = [
            e
            for e in (
                _make_struct_elem(pdf, tag, doc_elem) for tag in tagged.structure
            )
            if e is not None
        ]
        if top_level_elems:
            doc_elem["/K"] = pikepdf.Array(top_level_elems)

        struct_tree_root["/K"] = doc_elem
        # Minimal ParentTree scaffold; populated once MCID content tagging
        # lands (see PLAN.md — real content-to-structure linking).
        struct_tree_root["/ParentTree"] = pdf.make_indirect(
            Dictionary({"/Nums": pikepdf.Array([])})
        )
        struct_tree_root["/ParentTreeNextKey"] = 0

        pdf.Root["/StructTreeRoot"] = struct_tree_root
        pdf.save(str(output_pdf))


__all__ = ["write_tagged_pdf"]
