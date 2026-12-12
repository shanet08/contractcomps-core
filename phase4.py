"""Phase 4: draft 2-3 counter options for one article (workplan: "Given an article and the
comparator clauses, draft 2-3 counter options that cite the clauses they borrow from.")

    python phase4.py PROPOSAL.docx "Article 9: Workload" load_caps,overload_pay [RESULTS.csv]

PROPOSAL is the other side's proposal (.docx, .pdf or .txt). Keep it where it lives: nothing here
copies it. Comparator clauses come from phase3_results.csv for the terms
given (public contracts in pdfs/). Writes "<proposal> - DRAFT counters.docx" next to the proposal
for the team to score usable / near-usable / not usable. MAKES ONE MODEL CALL (API cost)."""
import csv
import os
import sys
from contractcomps.drafting import draft, LABEL
from contractcomps.pdftext import read_pages
from contractcomps.redline import docx_text

HERE = os.path.dirname(os.path.abspath(__file__))


def proposal_text(path):
    if path.lower().endswith(".docx"):
        return docx_text(path)
    if path.lower().endswith(".pdf"):
        return "\n".join(p["text"] for p in read_pages(path))
    return open(path, encoding="utf-8").read()


def comparators(terms, path=os.path.join(HERE, "phase3_results.csv")):
    """Workload terms come from the Phase 3 results; clause types (wage_increase, step_schedule,
    one_time_payment, reopener) from the engine-checked or Shane-accepted records in extractions.csv."""
    out = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            out += [r for r in csv.DictReader(f) if r["term"] in terms and r["found"] == "True"]
    with open(os.path.join(HERE, "extractions.csv"), encoding="utf-8-sig") as f:
        out += [{"contract": r["file"], "term": r["clause"], "pdf_page": r["pdf_page"], "quote": r["quote"]}
                for r in csv.DictReader(f) if r["clause"] in terms and r["final"] in ("ok", "accepted") and r["quote"] and r["pdf_page"]]  # no page, nothing to cite
    return out


def write_docx(path, article, opts):
    import docx
    d = docx.Document()
    d.add_heading(f"{article}: counter options", level=1)
    d.add_paragraph(LABEL).runs[0].bold = True
    for i, o in enumerate(opts, 1):
        d.add_heading(f"Option {i}: {o.get('title', '')}", level=2)
        d.add_paragraph(o.get("language", ""))
        d.add_paragraph(f"Why: {o.get('rationale', '')}")
        d.add_paragraph(f"Citations: {o['status']}")
        for c in o["checks"]:
            d.add_paragraph(f"{c.get('contract')}, PDF page {c.get('pdf_page')} ({c['status']}): \"{c.get('quote')}\"",
                            style="List Bullet")
        d.add_paragraph("Team score (usable / near-usable / not usable): ________")
    d.save(path)


def quote_pages(comps):
    """Without the PDFs (cloud), check borrowed words against the Phase 3 quotes, which were
    themselves taken verbatim from those PDF pages."""
    out = {}
    for c in comps:
        out.setdefault(c["contract"], []).append({"pdf_page": int(c["pdf_page"]), "text": c["quote"]})
    return out


def pages_lookup(comps):
    """contract -> pages for checking borrowed quotes: the PDF when it is here, else the stored quotes."""
    by_quote, cache = quote_pages(comps), {}
    return lambda c: cache.setdefault(c, read_pages(os.path.join(HERE, "pdfs", c))) \
        if c and os.path.exists(os.path.join(HERE, "pdfs", c)) else by_quote.get(c)


def main(proposal, article, terms, results=os.path.join(HERE, "phase3_results.csv")):
    from contractcomps.llm import AnthropicLLM
    comps = comparators(terms.split(","), results)
    opts = draft(AnthropicLLM(), article, proposal_text(proposal), comps, pages_lookup(comps))
    out = os.path.splitext(proposal)[0] + " - DRAFT counters.docx"
    write_docx(out, article, opts)
    for o in opts:
        print(f"{o['status']:22} {o.get('title')}")
    print("Wrote", out)


if __name__ == "__main__":
    main(*sys.argv[1:5])
