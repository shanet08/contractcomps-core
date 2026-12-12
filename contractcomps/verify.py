"""The core trust rule: no value is accepted unless its quoted text is found
on the cited page, and every number in the value appears in the quote.
Only spacing, punctuation, printed line numbers and page breaks are forgiven;
every word and number of the quote must be on the page."""
import re
import unicodedata

_LIG = {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "’": "'", "‘": "'",
        "“": '"', "”": '"', "–": "-", "—": "-", " ": " "}


def normalize(s):
    s = unicodedata.normalize("NFKC", s)
    for a, b in _LIG.items():
        s = s.replace(a, b)
    s = re.sub(r"-\s*\n\s*", "", s)          # hyphenated line breaks
    s = re.sub(r"\s+", " ", s)
    return s.strip().lower()


def loose(s):
    """Letters and digits only (plus the junk glyph). Lets a quote match when the model
    changed only spacing, line breaks, bullets or punctuation, never the words or numbers."""
    return re.sub(r"[^a-z0-9\ufffd]", "", normalize(s))


_WORDS = dict(zip("one two three four five six seven eight nine ten eleven twelve".split(), range(1, 13)),
              annual=1, annually=1, yearly=1, once=1)
MAX_SPAN_PAGES = 6     # a stitched ('...') quote may run over at most this many following pages


def numbers(s):
    """Numbers in a text, counting spelled-out one to twelve ('every three years' holds 3)."""
    t = normalize(s).replace(",", "")
    return set(re.findall(r"\d+(?:[.,]\d+)?", t)) | {str(_WORDS[w]) for w in re.findall(r"[a-z]+", t.lower()) if w in _WORDS}


_LIGS = re.compile(r"(ffi|ffl|ff|fi|fl|ft|tt|ti)")


def contains(doc_norm, q_norm):
    """Substring test that tolerates PDF ligature damage: some PDFs store 'ti',
    'ft', 'fi' etc. as one glyph that extracts as a junk character (U+FFFD).
    A junk character in the document may stand for any of those letter pairs."""
    if q_norm in doc_norm:
        return True
    if "\ufffd" not in doc_norm:
        return False
    return ligature_regex(q_norm).search(doc_norm) is not None


def ligature_regex(q_norm):
    parts = _LIGS.split(q_norm)
    return re.compile("".join(f"(?:{re.escape(x)}|\ufffd)" if i % 2 else re.escape(x)
                              for i, x in enumerate(parts)))


def count_keyword(text_lower, kw):
    """Occurrences of kw, tolerant of ligature damage (a keyword like 'retroactiv'
    must still match 'retroac<junk>vely')."""
    if "\ufffd" not in text_lower:
        return text_lower.count(kw)
    return len(ligature_regex(kw).findall(text_lower))


_TRAIL = re.compile(r"^(.*?\S)?\s*(?<![\d.,$%-])(\d{1,3})\s*$")
_LEAD = re.compile(r"^\s*(\d{1,3})(?![\d.,%)])(\s+(.*))?$")


def strip_line_numbers(text):
    """Some contracts (e.g. Southwestern Oregon faculty) print a line number at the
    end or start of every line. Those numbers land inside the extracted text and break
    quote matching. Remove them, but only when the page really is line-numbered: most
    lines must carry a number that continues the running count (n, n+1, n+2 ...).
    A number that does not fit the count is contract text and is kept."""
    lines = text.split("\n")
    for rx, num_g, rest_g in ((_TRAIL, 2, 1), (_LEAD, 1, 3)):
        out, hits, prev = [], 0, None
        for line in lines:
            m = rx.match(line)
            if m and line.strip():
                n = int(m.group(num_g))
                # prev + 2: one line's number was not recognised (e.g. "peer-20" after a
                # hyphen); keep the count going instead of losing the rest of the page
                if prev is None or n in (prev + 1, prev + 2) or (n == 1 and prev > 5):
                    prev = n; hits += 1
                    out.append(m.group(rest_g) or ""); continue
            out.append(line)
        filled = sum(1 for l in lines if l.strip())
        if hits >= 10 and hits >= 0.6 * filled:
            return "\n".join(out)
    return text


def _segments(quote):
    """A quote may mark left-out text with '...'. Each part is checked on its own."""
    parts = [x for x in re.split(r"\.\s*\.\s*\.|\u2026", quote) if loose(x)]
    return parts or [quote]


def _in_order(doc_loose, parts_loose):
    """All parts on the page, in the same order as in the quote."""
    pos = 0
    for q in parts_loose:
        if "\ufffd" in doc_loose:
            m = ligature_regex(q).search(doc_loose, pos)
            if not m: return False
            pos = m.end()
        else:
            i = doc_loose.find(q, pos)
            if i < 0: return False
            pos = i + len(q)
    return True


def _spans(first, second, ql, min_part=15):
    """True if the quote starts on one page and finishes on the next (a page break,
    plus any footer or header, falls inside the quote). Each part must be at least
    min_part letters and digits, and every character of the quote is still matched."""
    if len(ql) < 2 * min_part or not contains(first, ql[:min_part]):
        return False
    lo, hi = min_part, len(ql) - min_part      # longest prefix found on the first page
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if contains(first, ql[:mid]): lo = mid
        else: hi = mid - 1
    return contains(second, ql[lo:])


def verify(pages, pdf_page, quote, value_text=""):
    """Return dict(status, found_on, problems, [gaps], [spans_to]).
    status: verified | wrong_page | not_found | number_mismatch
    A quote counts as on the page if, after line numbers are removed:
      - it appears there exactly, or ignoring spacing and punctuation only; or
      - it is split by '...' and every part appears there, in order (gaps=True:
        a person must check that the left-out text does not change the meaning); or
      - it runs from that page onto the next (spans_to = the next page)."""
    q = normalize(quote)
    if len(q) < 15:
        return {"status": "not_found", "found_on": None, "problems": ["quote too short to verify"]}
    texts = {p["pdf_page"]: strip_line_numbers(p["text"]) for p in pages}
    by_page = {n: normalize(t) for n, t in texts.items()}
    by_loose = {n: loose(t) for n, t in texts.items()}
    parts = [loose(x) for x in _segments(quote)]
    gaps = len(parts) > 1
    ql = "".join(parts) if gaps else loose(quote)
    if gaps and any(len(x) < 15 for x in parts):
        return {"status": "not_found", "found_on": None,
                "problems": ["a part of the quote between '...' is too short to verify"]}

    def where(n):
        """How the quote sits on pdf page n: (how, next_page) or None."""
        if n not in by_page:
            return None
        if gaps:
            if _in_order(by_loose[n], parts):
                return ("gaps", None)
            # parts in order across following pages (long articles such as grievance
            # procedures): the first part must be on page n; still always goes to a person
            if not _in_order(by_loose[n], parts[:1]):
                return None
            joined = by_loose[n]
            for nxt in range(n + 1, n + 1 + MAX_SPAN_PAGES):
                if nxt not in by_loose:
                    return None
                joined += by_loose[nxt]
                if _in_order(joined, parts):
                    return ("gaps_span", nxt)
            return None
        if contains(by_page[n], q):
            return ("exact", None)
        if len(ql) >= 15 and contains(by_loose[n], ql):
            return ("loose", None)
        if n + 1 in by_loose and _spans(by_loose[n], by_loose[n + 1], ql):
            return ("span", n + 1)
        return None

    def result(n, how, nxt):
        notes = {"loose": ["matched ignoring spacing and punctuation"],
                 "gaps": ["quote leaves out text between parts marked '...'; check the meaning"],
                 "span": [f"quote runs from pdf page {n} onto page {nxt}"],
                 "gaps_span": ["quote leaves out text between parts marked '...'; check the meaning",
                               f"quote runs from pdf page {n} through page {nxt}"]}.get(how, [])
        extra = numbers(value_text) - numbers(quote)
        if extra:
            return {"status": "number_mismatch", "found_on": n, "gaps": gaps, "spans_to": nxt,
                    "problems": [f"numbers in value not in quote: {sorted(extra)}"] + notes}
        return {"status": "verified", "found_on": n, "gaps": gaps, "spans_to": nxt, "problems": notes}

    # the cited page, or a quote that starts on the page before and finishes on it
    w = where(pdf_page) if pdf_page is not None else None
    if w:
        return result(pdf_page, *w)
    if pdf_page is not None and pdf_page - 1 in by_page:
        w = where(pdf_page - 1)
        if w and w[0] in ("span", "gaps_span"):
            return result(pdf_page - 1, *w)
    for n in sorted(by_page):
        w = where(n)
        if w:
            return {"status": "wrong_page", "found_on": n,
                    "problems": [f"quote is on pdf page {n}, not {pdf_page}"]}
    return {"status": "not_found", "found_on": None, "problems": ["quote not found in document"]}


def looks_like_toc(text, pdf_page=None):
    """Contents pages: dot leaders are the strong signal; a 'contents' heading
    counts only near the front. Lines ending in numbers are NOT used: that
    wrongly flags line-numbered contracts and pay tables."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if len(lines) < 5:
        return False
    leaders = sum(1 for l in lines if "...." in l or ". . . ." in l)
    if leaders >= 5:
        return True
    articles = sum(1 for l in lines if re.match(r"(article|section)\s+[\dIVXivx]+\b", l, flags=re.I))
    if articles >= 8 and (pdf_page is None or pdf_page <= 12):
        return True          # contents pages that list many articles without dot leaders
    head = "table of contents" in text.lower()[:300] or text.strip().lower().startswith("contents")
    return head and (pdf_page is None or pdf_page <= 10)


def find_all(pages, quote, limit=10):
    """Every page where the quote appears, with a flag for likely contents pages."""
    q = normalize(quote)
    hits = []
    for p in pages:
        if contains(normalize(p["text"]), q):
            hits.append({"pdf_page": p["pdf_page"], "printed_page": p.get("printed_page"),
                         "toc": looks_like_toc(p["text"], p["pdf_page"])})
            if len(hits) >= limit:
                break
    return hits
