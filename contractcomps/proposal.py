"""Compare an uploaded proposal to comparable contract clauses.
Steps: split proposal into sections, map each to a clause type, pull the
numbers, and line them up against verified comparables with page links."""
import re
from difflib import SequenceMatcher
from .taxonomy import COMMUNITY_COLLEGE
from .risk import scan

HEAD = re.compile(r"^(article|section|proposal)\s+[\w.\-]+.*$", re.I | re.M)


def split_sections(text):
    marks = [m.start() for m in HEAD.finditer(text)]
    if not marks:
        return [{"heading": "(whole document)", "text": text.strip()}]
    marks.append(len(text))
    out = []
    for a, b in zip(marks, marks[1:]):
        chunk = text[a:b].strip()
        out.append({"heading": chunk.splitlines()[0].strip(), "text": chunk})
    return out


def map_to_clause(section_text):
    t = section_text.lower()
    best, score = None, 0
    for c in COMMUNITY_COLLEGE:
        s = sum(t.count(k) for k in c.keywords)
        if s > score:
            best, score = c, s
    return best.key if best else None


def pct_values(text):
    return [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*(?:%|percent)", text, flags=re.I)]


def similarity(a, b):
    return round(SequenceMatcher(None, a.lower(), b.lower()).ratio(), 2)


def compare(proposal_text, comparables, side="both"):
    """comparables: list of {employer, clause, quote, pdf_page, source_url, verified}.
    Only verified comparables are used. Returns one row per proposal section."""
    rows = []
    for sec in split_sections(proposal_text):
        key = map_to_clause(sec["text"])
        comps = [c for c in comparables if c["clause"] == key and c.get("verified")]
        mine = pct_values(sec["text"])
        row = {"heading": sec["heading"], "clause": key, "proposal_pct": mine,
               "risks": scan(sec["text"], side), "comparables": []}
        for c in comps:
            theirs = pct_values(c["quote"])
            row["comparables"].append({
                "employer": c["employer"], "pdf_page": c["pdf_page"], "source_url": c.get("source_url"),
                "their_pct": theirs, "language_similarity": similarity(sec["text"], c["quote"]),
                "vs_proposal": (round(mine[0] - theirs[0], 2) if mine and theirs else None)})
        if not comps:
            row["note"] = "No verified comparables for this clause yet."
        rows.append(row)
    return rows
