"""Phase 1: redline one version of a proposal against another, word by word.

Marked-up copies the bargaining teams exchange use plain formatting, not Word's
tracked changes: struck text = deleted, highlighted text = added. marked_docx()
reads that convention so our redline can be checked against theirs."""
import difflib
import re

# words, numbers ($24,300, 3.a.ii, 18) and section marks; punctuation is ignored
WORD = re.compile(r"[\w$%#'’-]+(?:[.,()][\w]+)*")


def words(text):
    return WORD.findall(text)


def docx_text(path):
    import docx
    return "\n".join(p.text for p in docx.Document(path).paragraphs)


def read_words(path):
    """Words of a .docx, .pdf or .txt file."""
    p = str(path).lower()
    if p.endswith(".docx"):
        return words(docx_text(path))
    if p.endswith(".pdf"):
        from .pdftext import read_pages
        return words("\n".join(pg["text"] for pg in read_pages(path)))
    with open(path, encoding="utf-8") as f:
        return words(f.read())


def marked_docx(path):
    """(before, after, deleted, added): the word lists a marked-up copy implies, and the
    positions it marks as deleted (in before) and added (in after)."""
    import docx
    before, after, deleted, added = [], [], set(), set()
    for para in docx.Document(path).paragraphs:
        for run in para.runs:
            struck, lit = bool(run.font.strike), run.font.highlight_color is not None
            for w in words(run.text):
                if struck:
                    deleted.add(len(before))
                    before.append(w)
                elif lit:
                    added.add(len(after))
                    after.append(w)
                else:
                    before.append(w)
                    after.append(w)
    return before, after, deleted, added


def redline(base, new):
    """[(op, words)] with op in equal / delete / insert, turning base into new."""
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, base, new, autojunk=False).get_opcodes():
        if op == "replace" and _letters(base[i1:i2]) == _letters(new[j1:j2]):
            op = "equal"    # only spacing or hyphens differ: a PDF split a word ("bargaini ng", "full -time")
        if op in ("delete", "replace"):
            out.append(("delete", base[i1:i2]))
        if op in ("insert", "replace"):
            out.append(("insert", new[j1:j2]))
        if op == "equal":
            out.append(("equal", new[j1:j2]))
    return out


def _letters(ws):
    return re.sub(r"[\W_]", "", "".join(ws)).lower()


def changed_positions(base, new):
    """Positions deleted from base and added in new."""
    dele, add = set(), set()
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, base, new, autojunk=False).get_opcodes():
        if op in ("delete", "replace"):
            dele.update(range(i1, i2))
        if op in ("insert", "replace"):
            add.update(range(j1, j2))
    return dele, add


def similarity(a, b):
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _carry(src, dst, marks):
    """Move marked positions of src onto the matching positions of dst."""
    out = set()
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, src, dst, autojunk=False).get_opcodes():
        if op == "equal":
            out.update(j1 + i - i1 for i in marks if i1 <= i < i2)
    return out


def _jaccard(a, b):
    return round(len(a & b) / len(a | b), 3) if a | b else 1.0


def agreement(base, new, marked):
    """How well our redline of base -> new matches a team's marked-up copy.
    marked = marked_docx() output. Scores are shared marks / all marks (1.0 = identical)."""
    before, after, m_del, m_add = marked
    o_del, o_add = changed_positions(base, new)
    t_del, t_add = _carry(before, base, m_del), _carry(after, new, m_add)
    return {"base_match": round(similarity(before, base), 3), "new_match": round(similarity(after, new), 3),
            "deleted": _jaccard(o_del, t_del), "added": _jaccard(o_add, t_add),
            "ours_deleted": len(o_del), "theirs_deleted": len(m_del),
            "ours_added": len(o_add), "theirs_added": len(m_add),
            "only_ours_added": [new[i] for i in sorted(o_add - t_add)],
            "only_theirs_added": [new[i] for i in sorted(t_add - o_add)],
            "only_ours_deleted": [base[i] for i in sorted(o_del - t_del)],
            "only_theirs_deleted": [base[i] for i in sorted(t_del - o_del)]}


def write_docx(ops, path, title=""):
    """Redline as Word, in the teams' own convention: struck = deleted, highlighted = added."""
    import docx
    from docx.enum.text import WD_COLOR_INDEX
    # shortcut: one paragraph, original paragraph breaks are not kept; keep them if people print these
    d = docx.Document()
    if title:
        d.add_heading(title, level=2)
    para = d.add_paragraph()
    for op, ws in ops:
        run = para.add_run(" ".join(ws) + " ")
        if op == "delete":
            run.font.strike = True
        elif op == "insert":
            run.font.highlight_color = WD_COLOR_INDEX.YELLOW
    d.save(path)
