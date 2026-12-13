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


def _marked_doc(path):
    """Built like the public SCCCD/SCFT proposals: red = added, red struck = deleted, plus one Word tracked change."""
    import docx
    from docx.oxml import parse_xml
    from docx.shared import RGBColor
    d = docx.Document()
    p = d.add_paragraph("Office hours may be held face-to-face or ")
    r = p.add_run("online")
    r.font.strike, r.font.color.rgb = True, RGBColor(0xFF, 0, 0)
    p.add_run(" remotely.").font.color.rgb = RGBColor(0xFF, 0, 0)
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    p._p.append(parse_xml(f'<w:ins {ns} w:id="1" w:author="a"><w:r><w:t xml:space="preserve"> Pay is $60</w:t></w:r></w:ins>'))
    p._p.append(parse_xml(f'<w:del {ns} w:id="2" w:author="a"><w:r><w:delText> Pay is $50</w:delText></w:r></w:del>'))
    d.save(path)


def test_marked_docx_reads_colour_strike_and_tracked_changes(tmp_path):
    f = tmp_path / "marked.docx"
    _marked_doc(f)
    before, after, deleted, added = rl.marked_docx(f)
    assert [before[i] for i in sorted(deleted)] == ["online", "Pay", "is", "$50"]
    assert [after[i] for i in sorted(added)] == ["remotely", "Pay", "is", "$60"]
    assert "$60" in rl.docx_text(f) and "$50" not in rl.docx_text(f)


def test_public_marked_proposal():
    """Public SCFT proposal to State Center CCD (Mar 20 2025), red = added, red struck = deleted. From
    scccd.edu (Human Resources > Negotiations); runs only where pdfs/ holds it."""
    f = PDFS / "scft-proposal-art-16b-pt-hrs-workld-classize-2025.03.20.docx"
    if not f.exists():
        pytest.skip("public marked-up proposal is not in pdfs/ on this machine")
    marked = rl.marked_docx(f)
    ag = rl.agreement(marked[0], marked[1], marked)
    assert len(marked[3]) > 500                       # highlight-only reading found 6 added words
    assert ag["deleted"] > 0.95 and ag["added"] > 0.95
