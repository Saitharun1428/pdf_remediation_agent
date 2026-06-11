"""Generate sample PDFs for manual CLI testing."""

from __future__ import annotations

from pathlib import Path

import fitz


def main() -> None:
    out_dir = Path(__file__).parent
    out_dir.mkdir(exist_ok=True)

    # Born-digital prose PDF
    doc = fitz.open()
    for i in range(3):
        page = doc.new_page(width=612, height=792)
        page.insert_text(
            (72, 100),
            f"Chapter {i + 1}. Introduction to Accessibility\n\n"
            "This is a born-digital academic document with a real text layer. "
            "It demonstrates heading hierarchy and paragraph structure. " * 3,
            fontsize=14 if i == 0 else 11,
            fontname="helv",
        )
    born = out_dir / "born_digital_sample.pdf"
    doc.save(str(born))
    doc.close()
    print(f"Created {born}")

    # Scanned PDF (image-only pages with real rendered text, so the OCR
    # pipeline has something to recognise — a blank gray image only tests
    # the escalation path).
    source = fitz.open()
    pages_text = [
        "MEMORANDUM\n\n"
        "To: All Faculty and Staff\n"
        "From: Office of Accessibility Services\n"
        "Date: March 12, 1998\n\n"
        "Subject: Course material accessibility requirements\n\n"
        "All course materials distributed to students must be available in "
        "accessible formats upon request. Departments should submit legacy "
        "documents to the conversion office at least two weeks before the "
        "start of each term. Scanned documents without a text layer cannot "
        "be read by assistive technology and must be processed through "
        "optical character recognition before distribution.",
        "Page 2\n\n"
        "Conversion procedure\n\n"
        "1. Collect printed originals from the department office.\n"
        "2. Scan at a minimum of 300 dots per inch in grayscale.\n"
        "3. Verify that every page is legible before submission.\n"
        "4. Deliver the scanned files to the accessibility office.\n\n"
        "Questions about this procedure may be directed to the conversion "
        "team during normal business hours.",
    ]
    for text in pages_text:
        page = source.new_page(width=612, height=792)
        page.insert_textbox(fitz.Rect(72, 72, 540, 720), text,
                            fontsize=12, fontname="helv")
    doc = fitz.open()
    for page in source:
        pix = page.get_pixmap(dpi=150)  # rasterise: image-only, no text layer
        new_page = doc.new_page(width=612, height=792)
        new_page.insert_image(new_page.rect, pixmap=pix)
    source.close()
    scanned = out_dir / "scanned_sample.pdf"
    doc.save(str(scanned))
    doc.close()
    print(f"Created {scanned}")

    # PDF with an image
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    page.insert_text(
        (72, 72),
        "Figure 1 shows enrollment trends across departments.",
        fontsize=11,
        fontname="helv",
    )
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 200, 150), False)
    pix.clear_with(100)
    page.insert_image(fitz.Rect(72, 120, 272, 270), pixmap=pix)
    page.insert_text(
        (72, 290),
        "As shown above, engineering enrollment grew significantly.",
        fontsize=11,
        fontname="helv",
    )
    with_image = out_dir / "with_image_sample.pdf"
    doc.save(str(with_image))
    doc.close()
    print(f"Created {with_image}")


if __name__ == "__main__":
    main()
