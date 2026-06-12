"""
Regression tests for the veraPDF-driven UA-1 hardening pass.

Every test here pins a defect class found by running real veraPDF
against tagged output (see PLAN.md Week 7): heading misuse, marked
content nested inside pre-existing artifacts, XMP rdf:about mismatch,
CIDFont dictionary defects, missing OCR text layers, and alt-text
descriptions that miss their figures when image indexes drift.
"""

from __future__ import annotations

import fitz
import pikepdf
import pytest
from dotenv import load_dotenv

from agents.tagging_agent import (
    _heading_for_size,
    _match_description,
    _normalize_heading_levels,
    tag_document,
)
from agents.verification_agent import verify
from models.schemas import (
    AltTextResult,
    BoundingBox,
    ImageDescription,
    ImageKind,
    OCRBlock,
    OCRResult,
    StructureTag,
)
from tools.font_embedder import find_unembedded_fonts, ghostscript_cmd
from tools.pdfua_audit import audit_pdf
from tools.text_layer import add_text_layer

load_dotenv()  # GHOSTSCRIPT_CMD may live in .env rather than the shell


# --- heading classification -------------------------------------------------


def test_body_sized_text_is_paragraph_not_heading():
    # 11pt text in an 11pt document used to become H5 (ISO 14289-1 7.4.2
    # failed on every document).
    assert _heading_for_size(11.0, 11.0, 40) == "P"
    assert _heading_for_size(12.0, 11.0, 40) == "P"


def test_larger_text_is_heading():
    assert _heading_for_size(20.0, 11.0, 30) == "H1"
    assert _heading_for_size(17.0, 11.0, 30) == "H2"
    assert _heading_for_size(14.5, 11.0, 30) == "H3"


def test_long_text_never_a_heading():
    assert _heading_for_size(20.0, 11.0, 400) == "P"


def test_normalize_first_heading_becomes_h1():
    tags = [StructureTag(name="H3", text="Intro")]
    _normalize_heading_levels(tags)
    assert tags[0].name == "H1"


def test_normalize_equal_raw_levels_stay_equal():
    tags = [
        StructureTag(name="H3", text="One"),
        StructureTag(name="H3", text="Two"),
    ]
    _normalize_heading_levels(tags)
    assert [t.name for t in tags] == ["H1", "H1"]


def test_normalize_no_skipped_levels():
    tags = [
        StructureTag(name="H2", text="A"),
        StructureTag(name="H6", text="B"),
        StructureTag(name="H2", text="C"),
    ]
    _normalize_heading_levels(tags)
    assert [t.name for t in tags] == ["H1", "H2", "H1"]


# --- pre-existing marked content ---------------------------------------------


def test_preexisting_artifact_wrappers_are_stripped(make_pdf, tmp_path):
    # Word-exported PDFs arrive with their own /Artifact BMC ... EMC
    # sequences; wrapping our tagged BDCs inside them violated 7.1
    # hundreds of times per document on the real corpus.
    def builder(doc: fitz.Document) -> None:
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 200), "Body paragraph text for the test.",
                         fontsize=11, fontname="helv")

    src = make_pdf("artifact_wrapped", builder)
    with pikepdf.open(str(src)) as pdf:
        page = pdf.pages[0]
        page.contents_coalesce()
        original = page.obj["/Contents"].read_bytes()
        wrapped = b"/Artifact BMC\n" + original + b"\nEMC"
        page.obj["/Contents"] = pdf.make_stream(wrapped)
        pdf.save(str(tmp_path / "wrapped.pdf"))

    output = tmp_path / "tagged.pdf"
    tag_document(tmp_path / "wrapped.pdf", output_path=output)

    with pikepdf.open(str(output)) as pdf:
        depth_artifact = 0
        for page in pdf.pages:
            for instr in pikepdf.parse_content_stream(page):
                if isinstance(instr, pikepdf.ContentStreamInlineImage):
                    continue
                op = str(instr.operator)
                if op in ("BMC", "BDC"):
                    is_artifact = (
                        len(instr.operands) >= 1
                        and str(instr.operands[0]) == "/Artifact"
                    )
                    if op == "BDC" and not is_artifact:
                        # tagged content must never open inside an artifact
                        assert depth_artifact == 0
                    depth_artifact += 1 if is_artifact else 0
                elif op == "EMC" and depth_artifact:
                    depth_artifact -= 1


# --- XMP metadata -------------------------------------------------------------


def test_xmp_rdf_about_unified(make_pdf, tmp_path):
    # Acrobat-era XMP uses rdf:about="uuid:..."; pikepdf appends new
    # properties under rdf:about="". veraPDF then reports dc:title and
    # pdfuaid:part missing because the descriptions disagree.
    legacy_xmp = (
        b'<?xpacket begin="\xef\xbb\xbf" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        b'<rdf:Description xmlns:pdf="http://ns.adobe.com/pdf/1.3/" '
        b'rdf:about="uuid:12345678-aaaa-bbbb-cccc-1234567890ab" '
        b'pdf:Producer="Legacy Distiller"/>'
        b"</rdf:RDF></x:xmpmeta><?xpacket end=\"w\"?>"
    )

    def builder(doc: fitz.Document) -> None:
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 200), "Text body.", fontsize=11, fontname="helv")

    src = make_pdf("legacy_xmp", builder)
    with pikepdf.open(str(src)) as pdf:
        stream = pdf.make_stream(legacy_xmp)
        stream["/Type"] = pikepdf.Name("/Metadata")
        stream["/Subtype"] = pikepdf.Name("/XML")
        pdf.Root["/Metadata"] = stream
        pdf.save(str(tmp_path / "legacy.pdf"))

    output = tmp_path / "tagged.pdf"
    tag_document(tmp_path / "legacy.pdf", output_path=output)

    with pikepdf.open(str(output)) as pdf:
        raw = pdf.Root["/Metadata"].read_bytes()
        assert b'rdf:about="uuid:' not in raw
        assert b"dc:title" in raw
        assert b"pdfuaid" in raw


# --- CIDFont dictionary repairs ------------------------------------------------


def test_cidfont_dict_repairs(make_pdf, tmp_path):
    # Exercise write_tagged_pdf directly: the Ghostscript pre-pass in
    # tag_document would re-distill the synthetic defect away before the
    # repair code ever saw it.
    from models.schemas import TaggedDocument
    from tools.tag_writer import write_tagged_pdf

    def builder(doc: fitz.Document) -> None:
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 200), "Text body.", fontsize=11, fontname="helv")

    src = make_pdf("cidfont", builder)
    with pikepdf.open(str(src)) as pdf:
        descriptor = pdf.make_indirect(
            pikepdf.Dictionary(
                {
                    "/Type": pikepdf.Name("/FontDescriptor"),
                    "/FontName": pikepdf.Name("/Fake-Font"),
                    "/CIDSet": pdf.make_stream(b"\x00"),
                }
            )
        )
        cidfont = pdf.make_indirect(
            pikepdf.Dictionary(
                {
                    "/Type": pikepdf.Name("/Font"),
                    "/Subtype": pikepdf.Name("/CIDFontType2"),
                    "/BaseFont": pikepdf.Name("/Fake-Font"),
                    "/FontDescriptor": descriptor,
                }
            )
        )
        # reference it from page resources so it survives save
        page = pdf.pages[0]
        fonts = page.obj["/Resources"].get("/Font", pikepdf.Dictionary())
        fonts["/FakeCID"] = cidfont
        page.obj["/Resources"]["/Font"] = fonts
        pdf.save(str(tmp_path / "cidfont.pdf"))

    output = tmp_path / "tagged.pdf"
    tagged = TaggedDocument(
        source_pdf=str(tmp_path / "cidfont.pdf"),
        output_pdf=str(output),
        structure=[
            StructureTag(
                name="P",
                text="Text body.",
                bbox=BoundingBox(x0=72, y0=190, x1=300, y1=210, page=0),
            )
        ],
        reading_order_ok=True,
    )
    write_tagged_pdf(tmp_path / "cidfont.pdf", tagged, output)

    with pikepdf.open(str(output)) as pdf:
        found = False
        for obj in pdf.objects:
            try:
                if not isinstance(obj, pikepdf.Dictionary):
                    continue
                if str(obj.get("/Subtype", "")) == "/CIDFontType2":
                    found = True
                    assert str(obj.get("/CIDToGIDMap", "")) == "/Identity"
                if str(obj.get("/Type", "")) == "/FontDescriptor":
                    assert "/CIDSet" not in obj
            except Exception:
                continue
        assert found


# --- OCR text layer -------------------------------------------------------------


def test_text_layer_makes_scan_extractable(scanned_pdf, tmp_path):
    ocr = OCRResult(
        source_pdf=str(scanned_pdf),
        blocks=[
            OCRBlock(
                text="MEMORANDUM",
                bbox=BoundingBox(x0=72, y0=80, x1=300, y1=100, page=0),
                confidence=0.97,
                font_size=14.0,
            )
        ],
        page_count=2,
        avg_confidence=0.97,
    )
    out = tmp_path / "with_text.pdf"
    written = add_text_layer(scanned_pdf, out, ocr)
    assert written == 1
    with fitz.open(str(out)) as doc:
        assert "MEMORANDUM" in doc[0].get_text()


# --- alt text matching -----------------------------------------------------------


def test_alt_description_matches_geometrically():
    # Index drifted (gs re-distill renumbered images) but the bbox is
    # authoritative.
    alt = AltTextResult(
        source_pdf="x.pdf",
        descriptions=[
            ImageDescription(
                page=0,
                image_index=7,  # wrong index on purpose
                kind=ImageKind.PHOTOGRAPH,
                alt_text="Campus quad in autumn.",
                bbox=BoundingBox(x0=100, y0=100, x1=300, y1=250, page=0),
            )
        ],
    )
    desc = _match_description(alt, 0, 0, fitz.Rect(101, 99, 299, 251))
    assert desc is not None and desc.alt_text == "Campus quad in autumn."
    # different page must not match
    assert _match_description(alt, 1, 7, fitz.Rect(100, 100, 300, 250)) is None


# --- audit parity with veraPDF -----------------------------------------------------


def test_audit_flags_unembedded_fonts(make_pdf):
    def builder(doc: fitz.Document) -> None:
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 200), "Hello.", fontsize=11, fontname="helv")

    src = make_pdf("unembedded", builder)
    report = audit_pdf(src)
    assert any(f.rule == "UA1-7.21-font-embed" for f in report.errors)
    assert find_unembedded_fonts(src) == ["Helvetica"]


def test_audit_flags_heading_skip(make_pdf, tmp_path):
    # write_tagged_pdf is exercised through tag_document on a fixture the
    # normaliser cannot save: hand-build the skip directly instead.
    from models.schemas import TaggedDocument
    from tools.tag_writer import write_tagged_pdf

    def builder(doc: fitz.Document) -> None:
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 100), "Title", fontsize=20, fontname="helv")
        page.insert_text((72, 200), "Sub", fontsize=14, fontname="helv")

    src = make_pdf("headings", builder)
    tagged = TaggedDocument(
        source_pdf=str(src),
        output_pdf=str(tmp_path / "skip.pdf"),
        structure=[
            StructureTag(
                name="H1",
                text="Title",
                bbox=BoundingBox(x0=72, y0=85, x1=200, y1=105, page=0),
            ),
            StructureTag(
                name="H4",  # illegal: skips H2/H3
                text="Sub",
                bbox=BoundingBox(x0=72, y0=185, x1=200, y1=205, page=0),
            ),
        ],
        reading_order_ok=True,
    )
    write_tagged_pdf(src, tagged, tmp_path / "skip.pdf")
    report = audit_pdf(tmp_path / "skip.pdf")
    assert any(f.rule == "UA1-7.4-headings" for f in report.errors)


def test_audit_error_blocks_auto_publish(form_pdf, tmp_path, monkeypatch):
    # A font that no strategy can embed (Ghostscript skips AcroForm
    # documents; here the direct substitute embedder is forced to find
    # nothing) must surface as an audit error that caps the score below
    # the auto-publish threshold.
    pytest.importorskip("pikepdf")
    import agents.tagging_agent as ta

    monkeypatch.setattr(ta, "embed_fonts_direct", lambda *a, **k: [])
    output = tmp_path / "tagged.pdf"
    tag_document(form_pdf, output_path=output)
    assert find_unembedded_fonts(output), "fixture should stay unembedded"
    report = verify(output)
    assert report.score <= 89
    assert report.decision != "auto_publish"


def test_gs_skips_forms_keeps_acroform(form_pdf, tmp_path):
    if ghostscript_cmd() is None:
        pytest.skip("Ghostscript not available")
    output = tmp_path / "tagged.pdf"
    tag_document(form_pdf, output_path=output)
    with pikepdf.open(str(output)) as pdf:
        acro = pdf.Root.get("/AcroForm", None)
        assert acro is not None and len(acro.get("/Fields", [])) == 1
