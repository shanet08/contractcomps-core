"""Page-aware PDF text. Keeps PDF page index AND the printed page number,
because they differ (a first-pass error we saw: cites drifted by one page)."""
import re
from pypdf import PdfReader

# "12", "Page 12", "Page 12 of 65", "- 12 -"
FOOTER = re.compile(r"[-\u2013\s]*(?:page\s*)?(\d{1,3})(?:\s*of\s*\d{1,3})?[-\u2013\s]*", re.I)


def read_pages(path):
    """Return list of dicts: {pdf_page (1-based), printed_page or None, text}.
    Printed page: footer number found by position (lowest numeric text on the
    page), then gaps filled from the document's page-numbering offset."""
    out = []
    for i, page in enumerate(PdfReader(path).pages, start=1):
        text = page.extract_text() or ""
        printed = footer_by_position(page) or printed_number(text)
        out.append({"pdf_page": i, "printed_page": printed, "text": text})
    return fill_printed_gaps(out)


def footer_by_position(page, bottom_fraction=0.18):
    """Lowest short numeric text fragment in the bottom part of the page."""
    pieces = []

    def visit(text, cm, tm, font_dict, font_size):
        t = (text or "").strip()
        m = FOOTER.fullmatch(t)
        if m:
            pieces.append((tm[5] * cm[3] + cm[5] if cm else tm[5], int(m.group(1))))

    try:
        page.extract_text(visitor_text=visit)
        height = float(page.mediabox.height)
        low = [(y, n) for y, n in pieces if y <= height * bottom_fraction]
        if low:
            return min(low)[1]
    except Exception:
        pass
    return None


def fill_printed_gaps(pages):
    """Printed number = pdf page minus a constant offset. Use the most common
    offset seen to fill pages where the footer was not found. Cover pages get None."""
    detected = [p for p in pages if p["printed_page"]]
    if len(detected) >= 8:
        nums = [p["printed_page"] for p in detected]
        steps = sum(1 for a, b in zip(nums, nums[1:]) if 0 < b - a <= 3)
        if steps / (len(nums) - 1) < 0.5 or len(set(nums)) / len(nums) < 0.3:
            # footers are not real page numbers (e.g. the same digit on every page): discard
            for p in pages:
                p["printed_page"] = None
                p["printed_page_unreliable"] = True
            return pages
    offsets = [p["pdf_page"] - p["printed_page"] for p in pages if p["printed_page"]]
    if not offsets:
        return pages
    best = max(set(offsets), key=offsets.count)
    strong = offsets.count(best) >= 0.6 * len(offsets)
    for p in pages:
        if p["printed_page"] is None and p["pdf_page"] - best >= 1:
            p["printed_page"] = p["pdf_page"] - best
            p["printed_page_inferred"] = True
        elif strong and p["printed_page"] is not None and p["pdf_page"] - p["printed_page"] != best:
            # footer disagrees with the document's numbering pattern. Appendices often
            # restart numbering, so keep what was read, but flag it for a human to check.
            p["printed_page_conflict"] = True
            p["printed_page_expected"] = p["pdf_page"] - best
    return pages


def printed_number(text):
    """Guess the printed page number from the last short numeric line."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for l in reversed(lines[-3:]):
        m = FOOTER.fullmatch(l)
        if m:
            return int(m.group(1))
    return None


def needs_ocr(pages, min_chars=200):
    """True if most pages have almost no text (scanned PDF)."""
    thin = sum(1 for p in pages if len(p["text"]) < min_chars)
    return thin > len(pages) / 2
