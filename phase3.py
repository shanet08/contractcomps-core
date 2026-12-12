"""Phase 3 known-answer check (workplan: "For 5 workload terms across the 7 contracts, you
spot-check 20 results and at least 18 are right. Every 'not found' is confirmed by search.")

    python phase3.py            (run on the PC: needs pdfs/)

Writes phase3_results.csv (all 35 results) and phase3_spotcheck.docx: 20 of them with a Right?
column for Shane, then every "not found" with the pages where its plain words appear. Makes no model calls."""
import csv
import os
import random
from contractcomps.pdftext import read_pages
from contractcomps.workload import TERMS, result
from phase0 import CONTRACTS, HERE

SEVEN = CONTRACTS[:7]     # the 7 community-college contracts in the Units sheet (not Lane's own)


def pick(results, n=20, seed=6):
    """n rows in run order: found rows (a seeded sample if more than n), then not-found rows whose
    plain words do appear somewhere (the likeliest misses), then the rest."""
    found = [r for r in results if r["found"]]
    found = random.Random(seed).sample(found, n) if len(found) > n else found
    nf = sorted((r for r in results if not r["found"]), key=lambda r: "none" in r["searched"])
    chosen = found + nf[:n - len(found)]
    return [r for r in results if r in chosen]


def write_docx(rows, path, all_rows):
    import docx
    d = docx.Document()
    d.add_heading("Phase 3 spot-check: workload terms", level=1)
    d.add_paragraph("For each row, is the quote the contract's provision for that term (or is 'not found' "
                    "right)? Mark Right? Y or N. 18 of 20 Y passes.")
    t = d.add_table(rows=1, cols=6)
    t.style = "Table Grid"
    for c, h in zip(t.rows[0].cells, ["#", "Contract", "Term", "Page (PDF / printed)", "Quote or search", "Right?"]):
        c.text = h
    for i, r in enumerate(rows, 1):
        cells = t.add_row().cells
        cells[0].text, cells[1].text, cells[2].text = str(i), r["contract"].replace("_", " ")[:-4], TERMS[r["term"]][0]
        cells[3].text = f"{r['pdf_page']} / {r['printed_page'] or '-'}" if r["found"] else "not found"
        cells[4].text = r["quote"] if r["found"] else r["searched"]
    nf = [r for r in all_rows if not r["found"]]
    d.add_heading(f"Every 'not found' ({len(nf)}), with what the search covered", level=2)
    d.add_paragraph("Each was searched on every page. Pages listed are where the plain words appear; "
                    "a quick look at those pages confirms or overturns the 'not found'.")
    t = d.add_table(rows=1, cols=3)
    t.style = "Table Grid"
    for c, h in zip(t.rows[0].cells, ["Contract", "Term", "Search"]):
        c.text = h
    for r in nf:
        cells = t.add_row().cells
        cells[0].text, cells[1].text, cells[2].text = r["contract"].replace("_", " ")[:-4], TERMS[r["term"]][0], r["searched"]
    d.save(path)


def main():
    results = []
    for f in SEVEN:
        pages = read_pages(os.path.join(HERE, "pdfs", f))
        results += [result(pages, term, f) for term in TERMS]
    with open(os.path.join(HERE, "phase3_results.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(results[0]))
        w.writeheader()
        w.writerows(results)
    write_docx(pick(results), os.path.join(HERE, "phase3_spotcheck.docx"), results)
    for r in results:
        print(f"{r['contract'][:40]:40} {r['term']:14} {'p' + str(r['pdf_page']) if r['found'] else 'NOT FOUND'}")
    print(f"{sum(r['found'] for r in results)} of {len(results)} found. Wrote phase3_results.csv and phase3_spotcheck.docx")


if __name__ == "__main__":
    main()
