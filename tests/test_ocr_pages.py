"""OCR text for image-only contract pages: used by read_pages, and never accepted without a person."""
import json
from pypdf import PdfWriter
from contractcomps import extract, pdftext
from contractcomps.llm import StubLLM
from contractcomps.taxonomy import BY_KEY

LINE = "Effective July 1, 2025 the salary schedule will increase by 3.00 percent for all employees. " * 4


def test_ocr_text_is_used_flagged_and_sent_to_a_person(tmp_path):
    pdf = tmp_path / "scan.pdf"
    w = PdfWriter()
    w.add_blank_page(612, 792)
    w.write(pdf)
    assert pdftext.ocr_scanned(str(pdf), lambda data: [{"text": LINE}]) == [1]
    (page,) = pages = pdftext.read_pages(str(pdf))
    assert page["ocr"] and page["text"] == LINE and page["printed_page"] is None

    q = LINE.split(". ")[0]
    reply = json.dumps({"found": True, "items": [{"group": "all", "pdf_page": 1, "quote": q, "fields": {}}]})
    (rec,) = extract.run_pair(pages, BY_KEY["wage_increase"], StubLLM([reply, reply]))
    assert rec["status"] == "verified" and rec["review"] == "needs_review" and "OCR" in " ".join(rec["problems"])
    (typed,) = extract.run_pair([dict(page, ocr=False)], BY_KEY["wage_increase"], StubLLM([reply, reply]))
    assert typed["review"] == "ok"

    w.add_blank_page(612, 792)          # a new version of the PDF: the old OCR text no longer applies
    w.write(pdf)
    assert not any(p.get("ocr") for p in pdftext.read_pages(str(pdf)))
