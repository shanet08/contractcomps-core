"""Phase 0: split a contract into articles and sections, and check the
article list against the contract's own table of contents.
Works on read_pages() output, so every article keeps its PDF page and printed page."""
import re
from .verify import looks_like_toc, loose

NUM = r"(\d{1,3}|[IVXLC]{1,7})"
HEAD = re.compile(r"^\s*article\s+" + NUM + r"\b[\s.:\-–—]*(.*)$", re.I)
# contents line without the word Article, e.g. "5. Hours of Work ........ 12"
BARE = re.compile(r"^\s*(\d{1,3})\.?\s+([A-Z][^\n]*?)\s*(?:\.{3,}|(?:\. ){3,}|\s{2,})[.\s]*(\d{1,3})\s*$")
# two-column contents extracted as columns: "1 Agreement" with the page numbers elsewhere
COL = re.compile(r"^\s*(\d{1,3})\s+([A-Z][^\n]*?)\s*$")
TRAIL_PAGE = re.compile(r"[\s.…]*(\d{1,3})\s*$")
SECTION = re.compile(r"^\s*(?:section\s+)?(\d{1,3}(?:\.\d{1,3}){1,3})\.?\s+\S", re.I)
ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}


def to_int(s):
    if s.isdigit():
        return int(s)
    s = s.upper()
    total = 0
    for a, b in zip(s, s[1:] + " "):
        v = ROMAN[a]
        total += -v if b != " " and ROMAN.get(b, 0) > v else v
    return total


def clean_title(t):
    t = TRAIL_PAGE.sub("", t) if re.search(r"(\.{3,}|\s)\d{1,3}\s*$", t) else t
    return re.sub(r"[\s.…]+$", "", t).strip()


def toc_articles(pages):
    """{number: {title, page}} from the contents pages. page = printed page the contents names."""
    out = {}
    for p in pages:
        if not looks_like_toc(p["text"], p["pdf_page"]):
            continue
        for line in p["text"].splitlines():
            m = HEAD.match(line)
            if m:
                n, rest = to_int(m.group(1)), m.group(2)
                pg = TRAIL_PAGE.search(rest)
                out.setdefault(n, {"title": clean_title(rest), "page": int(pg.group(1)) if pg else None})
                continue
            m = BARE.match(line)
            if m:
                out.setdefault(int(m.group(1)), {"title": m.group(2).strip(), "page": int(m.group(3)), "bare": True})
                continue
            m = COL.match(line)
            if m and not TRAIL_PAGE.search(m.group(2)):
                # shortcut: page numbers of a column-split contents are not paired with titles, so not checked
                out.setdefault(int(m.group(1)), {"title": m.group(2).strip(), "page": None, "bare": True})
    if any(not v.get("bare") for v in out.values()):
        # contents uses the word Article: stray "<n> <words>" lines are not articles
        out = {n: v for n, v in out.items() if not v.get("bare")}
    return out


def is_heading(rest):
    """A heading's title is empty (title on the next line) or starts with a capital.
    Cross-references ("Article 12 of this Agreement", "Article 17), no ...") do not."""
    rest = rest.strip()
    return len(rest) <= 90 and (not rest or rest[0].isupper())


def body_articles(pages, toc=None):
    """[{number, title, pdf_page, printed_page, sections}] in document order.
    First heading for each number, outside the contents pages, counts.
    When the contents never uses the word Article (toc entries marked bare), a heading is
    "<n> <title>" whose title matches the contents title for n."""
    bare = {n: loose(t["title"])[:20] for n, t in (toc or {}).items() if t.get("bare")}
    bare = bare if toc and len(bare) == len(toc) else {}
    found, order = {}, []
    current = None
    for p in pages:
        if looks_like_toc(p["text"], p["pdf_page"]):
            continue
        for line in p["text"].splitlines():
            m = HEAD.match(line)
            if not m and bare:
                m = COL.match(line)
                if m and not (bare.get(int(m.group(1))) and loose(m.group(2)).startswith(bare[int(m.group(1))])):
                    m = None
            if m and is_heading(m.group(2)):
                n = to_int(m.group(1))
                if n not in found:
                    found[n] = {"number": n, "title": clean_title(m.group(2)), "pdf_page": p["pdf_page"],
                                "printed_page": p.get("printed_page"), "sections": []}
                    order.append(n)
                    current = found[n]
                continue
            s = SECTION.match(line)
            if current and s and s.group(1) not in current["sections"]:
                current["sections"].append(s.group(1))
    return [found[n] for n in order]


def check(pages):
    """Compare the article list to the contents. Returns dict with rows and a pass flag.
    Pass = every contents article is found in the body and nothing extra, and where the
    contents gives a page, the body heading is on that printed page."""
    toc = toc_articles(pages)
    body = {a["number"]: a for a in body_articles(pages, toc)}
    rows = []
    for n in sorted(set(toc) | set(body)):
        t, b = toc.get(n), body.get(n)
        if t and not b:
            problem = "in contents, heading not found in text"
        elif b and not t:
            problem = "heading in text, not in contents" if toc else "no contents pages found"
        elif t["page"] is not None and b["printed_page"] is not None and t["page"] != b["printed_page"]:
            problem = f"contents says page {t['page']}, heading is on printed page {b['printed_page']}"
        else:
            problem = ""
        rows.append({"number": n, "toc_title": t["title"] if t else "", "toc_page": t["page"] if t else None,
                     "title": b["title"] if b else "", "pdf_page": b["pdf_page"] if b else None,
                     "printed_page": b["printed_page"] if b else None,
                     "sections": len(b["sections"]) if b else 0, "problem": problem})
    return {"has_toc": bool(toc), "rows": rows, "ok": bool(toc) and all(not r["problem"] for r in rows)}
