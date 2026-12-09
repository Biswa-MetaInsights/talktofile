"""Exercise the installed PDF/OCR runtime without any model or cloud API calls."""

import argparse
import asyncio
from pathlib import Path

import fitz

from core.config import get_settings
from core.pdf_extraction import extract_pdf


def sample_pdf() -> bytes:
    with fitz.open() as document:
        page = document.new_page(width=600, height=800)
        page.insert_text((40, 55), "Talktofile PDF extraction check", fontsize=18)
        xs, ys = [40, 210, 370, 550], [100, 145, 190, 235]
        for x in xs:
            page.draw_line((x, ys[0]), (x, ys[-1]))
        for y in ys:
            page.draw_line((xs[0], y), (xs[-1], y))
        rows = [["Product", "Quantity", "Amount EUR"],
                ["Notebooks", "12", "144.50"], ["Pens", "7", "21.00"]]
        for y, row in zip(ys, rows):
            for x, value in zip(xs, row):
                page.insert_text((x + 10, y + 28), value, fontsize=14)
        with fitz.open() as source:
            scan = source.new_page(width=600, height=800)
            scan.insert_text((40, 100), "Meeting Friday at 10:30.", fontsize=24)
            scan.insert_text((40, 145), "Bring notebook and pen.", fontsize=24)
            image = scan.get_pixmap(matrix=fitz.Matrix(2, 2)).tobytes("png")
            page = document.new_page(width=600, height=800)
            page.insert_image(page.rect, stream=image)
        return document.tobytes()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample-path", help="Optionally save the synthetic two-page PDF")
    args = parser.parse_args()
    content = sample_pdf()
    settings = get_settings()
    result = asyncio.run(extract_pdf(content, settings, allow_cloud=False))
    checks = {
        "table headers": "| Product | Quantity | Amount EUR |" in result.text,
        "table row/value association": "| Notebooks | 12 | 144.50 |" in result.text,
        "scan OCR": "Friday" in result.pages[1].text and "10:30" in result.pages[1].text,
        "page numbering": "[Page 1]" in result.text and "[Page 2]" in result.text,
    }
    for label, ok in checks.items():
        print(("PASS " if ok else "FAIL ") + label, flush=True)
    print("Cloud parser configured:", settings.cloud_pdf_available, flush=True)
    print("Model/cloud API calls made: 0", flush=True)
    if not all(checks.values()):
        raise SystemExit(1)
    if args.sample_path:
        Path(args.sample_path).write_bytes(content)
        print("Saved synthetic sample:", args.sample_path, flush=True)


if __name__ == "__main__":
    main()
