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

    # Scanned PDF (image-only pages)
    doc = fitz.open()
    for _ in range(2):
        page = doc.new_page(width=612, height=792)
        pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 612, 792), False)
        pix.clear_with(220)
        page.insert_image(page.rect, pixmap=pix)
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
