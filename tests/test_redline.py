"""Redline checks. The first uses made-up text; the second re-checks the redline on two public versions of one
contract (COCC Faculty Forum 2023-26 and 2026-29) and runs only where pdfs/ holds them."""
from pathlib import Path

import pytest

from contractcomps import redline as rl

PDFS = Path(__file__).resolve().parent.parent / "pdfs"


def test_split_words_are_not_changes():
    base = rl.words("All bargaini ng unit full -time employees get 3% on July 1.")
    new = rl.words("All bargaining unit full-time employees get 4% on July 1.")
    ops = rl.redline(base, new)
    assert [w for op, w in ops if op != "equal"] == [["3%"], ["4%"]]
    assert [w for op, ws in ops if op != "delete" for w in ws] == new


def test_public_contract_versions():
    old, new = PDFS / "Central_Oregon_CC_Faculty_Forum_2023_2026_prior.pdf", PDFS / "Central_Oregon_CC_Faculty_Forum_2026_2029_new.pdf"
    if not (old.exists() and new.exists()):
        pytest.skip("public contract PDFs are not in pdfs/ on this machine")
    import analyzer
    from contractcomps.pdftext import read_pages
    o, n = read_pages(old), read_pages(new)
    pairs = {(3, 3): None, (7, 10): None, (9, 14): None}    # management rights, salary, fringe benefits (renumbered)
    for a, b in pairs:
        pairs[(a, b)] = rl.redline(rl.words(analyzer.article_text(o, a)[0]), rl.words(analyzer.article_text(n, b)[0]))
    deleted = lambda k: " ".join(w for op, ws in pairs[k] if op == "delete" for w in ws)
    added = lambda k: " ".join(w for op, ws in pairs[k] if op == "insert" for w in ws)
    assert "$6,700.00" in deleted((7, 10))                       # 2023-24 flat increase is gone
    assert "forty" in deleted((9, 14)) and "fifty" in added((9, 14))
    assert sum(len(ws) for op, ws in pairs[(3, 3)] if op != "equal") == 10   # five words out, five in
