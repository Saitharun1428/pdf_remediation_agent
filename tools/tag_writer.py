"""
Pikepdf-based tag writer.

Translates a ``TaggedDocument`` structure tree into real PDF /StructTreeRoot
objects, sets /MarkInfo /Marked true, /Lang, and document title metadata.
"""

from __future__ import annotations

from pathlib import Path
from typing import Union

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
    "Artifact": "/Artifact",
    "Link": "/Link",
    "TOC": "/TOC",
    "TOCI": "/TOCI",
}


def _make_struct_elem(tag: StructureTag) -> Dictionary:
    """Create one structure element dictionary (no parent refs — avoids cycles)."""
    role = ROLE_MAP.get(tag.name, "/P")
    elem = Dictionary(
        {
            "/Type": Name("/StructElem"),
            "/S": Name(role),
        }
    )

    if tag.text:
        elem["/ActualText"] = String(tag.text[:2000])

    if tag.alt_text:
        elem["/Alt"] = String(tag.alt_text[:2000])

    if tag.lang:
        elem["/Lang"] = String(tag.lang)

    if tag.children:
        child_elems = [_make_struct_elem(child) for child in tag.children]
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

        title = source_pdf.stem.replace("_", " ").title()
        with pdf.open_metadata() as meta:
            meta["{http://purl.org/dc/elements/1.1/}title"] = title

        top_level_elems = [_make_struct_elem(tag) for tag in tagged.structure]

        struct_tree_root = Dictionary({"/Type": Name("/StructTreeRoot")})
        if top_level_elems:
            struct_tree_root["/K"] = pikepdf.Array(top_level_elems)

        pdf.Root["/StructTreeRoot"] = struct_tree_root
        pdf.save(str(output_pdf))


__all__ = ["write_tagged_pdf"]
