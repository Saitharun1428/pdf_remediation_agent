"""
Week 8 hardening tests: MCID content tagging + ParentTree, link/annotation
tagging, table header scope, multi-column reading order, and title/lang
metadata handling.
"""

from __future__ import annotations

import fitz
import pikepdf
import pytest

from agents.tagging_agent import tag_document
from models.schemas import BoundingBox, StructureTag, TaggedDocument
from tools.pdfua_audit import audit_pdf
from tools.tag_writer import write_tagged_pdf


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def link_pdf(make_pdf):
    def builder(doc: fitz.Document) -> None:
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 100), "Visit the accessibility office website.",
                         fontsize=11, fontname="helv")
        page.insert_link(
            {
                "kind": fitz.LINK_URI,
                "from": fitz.Rect(72, 88, 300, 104),
                "uri": "https://example.edu/accessibility",
            }
        )
    return make_pdf("with_link", builder)


@pytest.fixture
def titled_pdf(make_pdf):
    def builder(doc: fitz.Document) -> None:
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 100), "Body text.", fontsize=11, fontname="helv")
        doc.set_metadata({"title": "Official Course Syllabus"})
    return make_pdf("titled", builder)


def _page_streams(pdf: pikepdf.Pdf) -> bytes:
    return b"".join(p.obj["/Contents"].read_bytes() for p in pdf.pages)


# ---------------------------------------------------------------------------
# MCID content tagging + ParentTree
# ---------------------------------------------------------------------------


def test_content_stream_has_mcid_marked_content(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(born_digital_pdf, output_path=output)
    with pikepdf.open(str(output)) as pdf:
        data = _page_streams(pdf)
        assert b"BDC" in data
        assert b"/MCID" in data
        assert data.count(b"BDC") + data.count(b"BMC") == data.count(b"EMC")


def test_parent_tree_is_populated(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(born_digital_pdf, output_path=output)
    with pikepdf.open(str(output)) as pdf:
        stroot = pdf.Root["/StructTreeRoot"]
        nums = stroot["/ParentTree"]["/Nums"]
        assert len(nums) >= 2, "ParentTree must contain page entries"
        assert int(stroot["/ParentTreeNextKey"]) == len(nums) // 2
        # every page with marked content declares /StructParents
        assert any("/StructParents" in p.obj for p in pdf.pages)


def test_leaf_elements_carry_mcid_kids_and_page_ref(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(born_digital_pdf, output_path=output)
    with pikepdf.open(str(output)) as pdf:
        from tools.pdfua_audit import _walk_struct_elems

        elems: list = []
        _walk_struct_elems(pdf.Root["/StructTreeRoot"], elems.append)
        with_mcid = []
        for e in elems:
            kids = e.get("/K", None)
            if kids is None:
                continue
            items = list(kids) if isinstance(kids, pikepdf.Array) else [kids]
            for item in items:
                try:
                    int(item)
                except (TypeError, ValueError):
                    continue
                if not isinstance(item, (pikepdf.Dictionary, pikepdf.Array)):
                    with_mcid.append(e)
                    break
        assert with_mcid, "at least one leaf element must reference an MCID"
        assert all("/Pg" in e for e in with_mcid)


def test_unmatched_content_marked_as_artifact(scanned_pdf, tmp_path):
    # Content with no matching structure element must be wrapped as an
    # /Artifact so no rendered content is left untagged (ISO 14289-1 7.1).
    output = tmp_path / "tagged.pdf"
    tagged = TaggedDocument(
        source_pdf=str(scanned_pdf),
        output_pdf=str(output),
        structure=[StructureTag(name="P", text="placeholder, no bbox")],
    )
    write_tagged_pdf(scanned_pdf, tagged, output)
    with pikepdf.open(str(output)) as pdf:
        data = _page_streams(pdf)
        assert b"/Artifact BMC" in data
        assert b"/MCID" not in data


def test_scanned_full_page_image_gets_figure_mcid(scanned_pdf, tmp_path):
    # The born-digital tagger emits a Figure for the page image, and the
    # writer must link the image paint operator to it via MCID.
    output = tmp_path / "tagged.pdf"
    tag_document(scanned_pdf, output_path=output)
    with pikepdf.open(str(output)) as pdf:
        data = _page_streams(pdf)
        assert b"/Figure << /MCID" in data.replace(b"\n", b" ")


def test_tagged_output_still_passes_audit(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(born_digital_pdf, output_path=output)
    report = audit_pdf(output)
    assert report.passed, [f.message for f in report.errors]
    # the MCID-linkage warning must NOT fire for born-digital output
    assert not any(f.rule == "UA1-7.1-mcid" for f in report.findings)


# ---------------------------------------------------------------------------
# Link / annotation tagging
# ---------------------------------------------------------------------------


def test_link_annotation_gets_struct_parent_and_contents(link_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(link_pdf, output_path=output)
    with pikepdf.open(str(output)) as pdf:
        page = pdf.pages[0]
        assert str(page.obj["/Tabs"]) == "/S"
        annot = page.obj["/Annots"][0]
        assert "/StructParent" in annot
        assert str(annot["/Contents"]).strip()


def test_link_element_in_structure_tree_with_objr(link_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(link_pdf, output_path=output)
    with pikepdf.open(str(output)) as pdf:
        from tools.pdfua_audit import _walk_struct_elems

        elems: list = []
        _walk_struct_elems(pdf.Root["/StructTreeRoot"], elems.append)
        links = [e for e in elems if str(e.get("/S", "")) == "/Link"]
        assert links, "a <Link> structure element must exist"
        kid = links[0]["/K"]
        assert str(kid["/Type"]) == "/OBJR"


def test_tagged_link_pdf_passes_audit(link_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(link_pdf, output_path=output)
    report = audit_pdf(output)
    assert not any(f.rule.startswith("UA1-7.18") for f in report.errors), \
        [f.message for f in report.errors]


def test_audit_flags_untagged_link(link_pdf, tmp_path):
    # Minimal tagging that ignores annotations entirely should be caught.
    output = tmp_path / "bad.pdf"
    with pikepdf.open(str(link_pdf)) as pdf:
        pdf.Root["/MarkInfo"] = pikepdf.Dictionary({"/Marked": True})
        pdf.save(str(output))
    report = audit_pdf(output)
    rules = {f.rule for f in report.errors}
    assert "UA1-7.18-link-struct" in rules
    assert "UA1-7.18-tabs" in rules


# ---------------------------------------------------------------------------
# Table header scope
# ---------------------------------------------------------------------------


def test_th_scope_attribute_written(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    table = StructureTag(
        name="Table",
        children=[
            StructureTag(
                name="TR",
                children=[
                    StructureTag(name="TH", text="Department", scope="Column"),
                    StructureTag(name="TH", text="Enrollment", scope="Column"),
                ],
            ),
            StructureTag(
                name="TR",
                children=[
                    StructureTag(name="TD", text="Engineering"),
                    StructureTag(name="TD", text="1,200"),
                ],
            ),
        ],
    )
    tagged = TaggedDocument(
        source_pdf=str(born_digital_pdf),
        output_pdf=str(output),
        structure=[table],
    )
    write_tagged_pdf(born_digital_pdf, tagged, output)
    with pikepdf.open(str(output)) as pdf:
        from tools.pdfua_audit import _walk_struct_elems

        elems: list = []
        _walk_struct_elems(pdf.Root["/StructTreeRoot"], elems.append)
        ths = [e for e in elems if str(e.get("/S", "")) == "/TH"]
        assert len(ths) == 2
        for th in ths:
            attrs = th["/A"]
            assert str(attrs["/O"]) == "/Table"
            assert str(attrs["/Scope"]) == "/Column"
    report = audit_pdf(output)
    assert not any(f.rule == "UA1-7.5-th-scope" for f in report.findings)


def test_wcag_checker_finds_nested_th(born_digital_pdf, tmp_path):
    # Regression (real-corpus bug): TH lives at Table -> TR -> TH, but the
    # checker only looked at direct Table children, flagging every
    # correctly-tagged table as missing headers.
    output = tmp_path / "tagged.pdf"
    table = StructureTag(
        name="Table",
        children=[
            StructureTag(
                name="TR",
                children=[StructureTag(name="TH", text="Header", scope="Column")],
            ),
            StructureTag(
                name="TR",
                children=[StructureTag(name="TD", text="Data")],
            ),
        ],
    )
    tagged = TaggedDocument(
        source_pdf=str(born_digital_pdf),
        output_pdf=str(output),
        structure=[table],
    )
    write_tagged_pdf(born_digital_pdf, tagged, output)

    from agents.verification_agent import verify

    report = verify(output)
    table_issues = [
        i for i in report.issues
        if i.rule_id == "WCAG-1.3.1" and "header" in i.description.lower()
    ]
    assert not table_issues, [i.description for i in table_issues]


def test_audit_warns_on_table_without_th(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    table = StructureTag(
        name="Table",
        children=[
            StructureTag(
                name="TR",
                children=[StructureTag(name="TD", text="lonely cell")],
            )
        ],
    )
    tagged = TaggedDocument(
        source_pdf=str(born_digital_pdf),
        output_pdf=str(output),
        structure=[table],
    )
    write_tagged_pdf(born_digital_pdf, tagged, output)
    report = audit_pdf(output)
    assert any(f.rule == "UA1-7.5-table-th" for f in report.findings)


# ---------------------------------------------------------------------------
# Multi-column reading order
# ---------------------------------------------------------------------------


def test_two_column_page_reads_column_major(two_column_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    result = tag_document(two_column_pdf, output_path=output)
    page0 = [
        t for t in result.structure
        if t.bbox is not None and t.bbox.page == 0 and t.text
        and t.name != "Artifact"
    ]
    left = [i for i, t in enumerate(page0) if "Left column" in t.text]
    right = [i for i, t in enumerate(page0) if "Right column" in t.text]
    assert left and right
    assert max(left) < min(right), (
        "left column must be read in full before the right column"
    )
    assert any("column layout" in w for w in result.reading_order_warnings)


# ---------------------------------------------------------------------------
# Title / language metadata
# ---------------------------------------------------------------------------


def test_existing_document_title_is_preserved(titled_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(titled_pdf, output_path=output)
    with pikepdf.open(str(output)) as pdf:
        with pdf.open_metadata() as meta:
            assert meta.get(
                "{http://purl.org/dc/elements/1.1/}title"
            ) == "Official Course Syllabus"


def test_explicit_title_and_lang_override(born_digital_pdf, tmp_path):
    output = tmp_path / "tagged.pdf"
    tag_document(
        born_digital_pdf, output_path=output,
        title="Algebra 101 Syllabus", lang="fr-FR",
    )
    with pikepdf.open(str(output)) as pdf:
        assert str(pdf.Root["/Lang"]) == "fr-FR"
        with pdf.open_metadata() as meta:
            assert meta.get(
                "{http://purl.org/dc/elements/1.1/}title"
            ) == "Algebra 101 Syllabus"
        assert str(pdf.docinfo["/Title"]) == "Algebra 101 Syllabus"
