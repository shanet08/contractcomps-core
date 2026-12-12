"""Phase 3: how each contract handles a workload term, by search (no model calls).

For each term a few patterns find candidate sentences; the best-scoring sentence is returned
with its PDF page, printed page and a verbatim quote. "Not found" means every pattern was
searched on every page with no hit, and the patterns are reported so the claim can be checked."""
import re
import unicodedata
from .extract import keyword_text

# term: (label, patterns). A sentence must match a pattern; the score adds one per pattern matched.
TERMS = {
    "load_units": ("Load units (how a full load is counted)",
                   [r"\b(?:full[- ]time|annual|full|standard|base) (?:teaching )?(?:work)?load\b",
                    r"\bload (?:units?|hours?|credits?)\b", r"\blhe\b|\bload hour equivalen", r"\btlc\b", r"\b(?:work)?load factors?\b",
                    r"\b\d+(?:\.\d+)? (?:credits?|credit hours|contact hours|lhes?|load units)\b.{0,60}\b(?:per|each|annual|year|term|quarter)\b"]),
    "lab_weighting": ("Lab and lecture/lab weighting",
                      [r"\blec(?:ture)?[ /-]lab\b.{0,120}\b(?:load|lhes?|equivalen\w*|contact hours?)\b",
                       r"\b(?:load|lhes?|equivalen\w*|contact hours?)\b.{0,120}\blec(?:ture)?[ /-]lab\b",
                       r"\blab(?:oratory)?\b.{0,100}\b(?:load (?:units?|factors?|hours?)|lhes?|equivalen\w*)\b",
                       r"\b(?:load (?:units?|factors?|hours?)|lhes?|equivalen\w*)\b.{0,100}\blab(?:oratory)?\b",
                       r"\bcombination courses?\b.{0,20}\b0?\.\d+"]),
    "load_caps": ("Load caps (maximum load and overload limits)",
                  [r"\b(?:maximum|max\.?) (?:teaching |work)?load\b", r"\bnot (?:to )?exceed\b.{0,80}\b(?:credits?|load|lhes?|load units|overload)\b", r"\b(?:over|work)?loads?\b.{0,60}\bnot (?:to )?exceed\b",
                   r"\b(?:load|overloads?)\b.{0,60}\b(?:limit|cap|maximum)\b", r"\b(?:limit|cap|maximum)\b.{0,60}\b(?:load|overloads?)\b"]),
    "class_size": ("Class-size caps",
                   [r"\bclass[- ]sizes?\b.{0,80}\b(?:limit|cap|maximum|not exceed|no more than)", r"\b(?:limit|cap|maximum)\w*\b.{0,40}\bclass[- ]sizes?\b",
                    r"\benrollment (?:cap|limit|maximum)s?\b", r"\bmaximum (?:class )?enrollment\b",
                    r"\b(?:cap|limit)\w* (?:on|of) (?:the number of )?students\b", r"\bstudents per (?:class|section|course)\b"]),
    "overload_pay": ("Overload pay",
                     [r"\boverloads?\b.{0,80}\b(?:pay|paid|rate|compensat|stipend|\$)", r"\b(?:pay|paid|rate|compensat)\w*\b.{0,80}\boverloads?\b",
                      r"\b(?:extra|additional) (?:load|duty) (?:pay|rate|compensation)\b"]),
}

# a sentence matching one of these is about something else (pay classification, not load)
NOT = {"lab_weighting": re.compile(r"\b(?:pay|paid|rate|salary|step|level)\b", re.I)}

# plain words checked again when a term is not found, so a miss by the patterns shows up
BROAD = {"load_units": ["workload", "full load", "load"], "lab_weighting": ["lab"],
         "load_caps": ["maximum", "overload"], "class_size": ["class size", "enrollment"],
         "overload_pay": ["overload"]}

_SENT = re.compile(r"(?<=[.;:])\s+(?=[A-Z0-9(])")


def sentences(text):
    """Sentences of a page, whitespace collapsed (quotes stay verbatim apart from spacing)."""
    flat = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip()   # ligatures: "ﬁve" -> "five"
    return [s for s in _SENT.split(flat) if len(s) > 20]


def find(pages, term, limit=1):
    """[(score, page dict, sentence)] best first; [] means not found on any page."""
    pats = [re.compile(p, re.I) for p in TERMS[term][1]]
    hits = []
    for p in pages:
        for s in sentences(p["text"]):
            low = keyword_text(s)
            if term in NOT and NOT[term].search(low):
                continue
            score = sum(bool(rx.search(low)) for rx in pats)
            if score:
                hits.append((score + min(len(re.findall(r"\d", s)), 3) * 0.1, p, s))   # numbers make a clause concrete
    hits.sort(key=lambda h: (-h[0], h[1]["pdf_page"]))
    return hits[:limit]


def result(pages, term, contract):
    hits = find(pages, term)
    if not hits:
        broad = {w: [p["pdf_page"] for p in pages if re.search(rf"\b{w}", keyword_text(p["text"]))] for w in BROAD[term]}
        return {"contract": contract, "term": term, "found": False, "pdf_page": "", "printed_page": "", "quote": "",
                "searched": f"all {len(pages)} pages; plain-word pages: "
                            + "; ".join(f"'{w}' {pp[:8] or 'none'}" for w, pp in broad.items())}
    _, p, s = hits[0]
    return {"contract": contract, "term": term, "found": True, "pdf_page": p["pdf_page"],
            "printed_page": p.get("printed_page") or "", "quote": s[:600], "searched": f"{len(pages)} pages"}
