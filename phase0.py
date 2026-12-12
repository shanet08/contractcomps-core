"""Phase 0 known-answer checks (workplan: "The 8 wage rows verified on Dec 5 reproduce
with correct page cites. Each contract's article list matches its table of contents.")

Contracts: the 7 community-college contracts linked in the Units sheet, plus LCCEF and LCCEA.
Wage answers: the "CC wage increases" tab of the Oregon Public Sector Bargaining Units sheet
(Dec 5), every row for those contracts.

Run on the PC (needs pdfs/):  python phase0.py
Writes phase0_articles.csv and phase0_report.md. Makes no model calls."""
import csv
import os
import sys
from contractcomps.pdftext import read_pages
from contractcomps.verify import verify, numbers
from contractcomps.articles import check

HERE = os.path.dirname(os.path.abspath(__file__))
CONTRACTS = [
    "Central_Oregon_CC_Classified_CACOCC_2025_2028.pdf",
    "Central_Oregon_CC_Faculty_Forum_2026_2029_new.pdf",
    "Central_Oregon_CC_Adult_Basic_Skills_OSEA_700_2025_2028.pdf",
    "Columbia_Gorge_CC_Classified_AFT_4754.pdf",
    "Columbia_Gorge_CC_Academic_professionals_and_faculty.pdf",
    "Oregon_Coast_CC_Faculty_AFT_6020.pdf",
    "Southwestern_Oregon_CC_Classified_AFT_3972.pdf",
    "Lane_CC_Classified_LCCEF_2023_2029.pdf",
    "Lane_CC_Faculty_LCCEA_2025_2029.pdf",
]
# (file, group, pdf page, printed page or None, numbers the sheet shows) from the CC wage increases tab.
# The Units sheet links both COCC Forum contracts, so the prior one is checked too.
WAGES = [
    ("Central_Oregon_CC_Adult_Basic_Skills_OSEA_700_2025_2028.pdf", "all", 34, 35, ["4.75", "4.25"]),
    ("Central_Oregon_CC_Classified_CACOCC_2025_2028.pdf", "all", 18, 13, ["4.5"]),
    ("Central_Oregon_CC_Faculty_Forum_2023_2026_prior.pdf", "all", 12, 8, ["6700", "2500"]),
    ("Central_Oregon_CC_Faculty_Forum_2026_2029_new.pdf", "all", 21, 21, ["3"]),
    ("Columbia_Gorge_CC_Academic_professionals_and_faculty.pdf", "aps", 42, 42, ["4.5", "3.5"]),
    ("Columbia_Gorge_CC_Academic_professionals_and_faculty.pdf", "faculty", 42, 42, ["3.5", "3.0"]),
    ("Columbia_Gorge_CC_Classified_AFT_4754.pdf", "all", 22, 22, ["4.5", "3.5"]),
    ("Oregon_Coast_CC_Faculty_AFT_6020.pdf", "full-time faculty", 15, 15, ["4", "8", "3"]),
    ("Oregon_Coast_CC_Faculty_AFT_6020.pdf", "part-time non-three-quarter-time faculty", 16, 16, ["4", "8", "3"]),
    ("Oregon_Coast_CC_Faculty_AFT_6020.pdf", "nursing and allied health faculty", 17, 17, ["3", "2"]),
    ("Southwestern_Oregon_CC_Classified_AFT_3972.pdf", "all", 13, 12, ["2.50", "1.5"]),
    ("Lane_CC_Classified_LCCEF_2023_2029.pdf", "bargaining", 51, 51, ["6.75", "3.09"]),
    ("Lane_CC_Faculty_LCCEA_2025_2029.pdf", "contracted faculty", 68, None, ["3.0", "3.1"]),
]

# Accepted by Shane Dec 6: mismatches that come from the documents, not the parser. Still listed, not counted.
KNOWN = {
    ("Central_Oregon_CC_Adult_Basic_Skills_OSEA_700_2025_2028.pdf", 24): "Article 24 page (pdf 41) has no text, likely an image",
    ("Columbia_Gorge_CC_Classified_AFT_4754.pdf", 39): "contents line '39 MOU' is not an article",
    ("Lane_CC_Classified_LCCEF_2023_2029.pdf", 17): "heading one page before the contents page",
    ("Lane_CC_Classified_LCCEF_2023_2029.pdf", 19): "heading one page before the contents page",
    ("Lane_CC_Classified_LCCEF_2023_2029.pdf", 25): "heading one page before the contents page",
    ("Lane_CC_Classified_LCCEF_2023_2029.pdf", 26): "heading one page before the contents page",
}


def load_extractions(path=os.path.join(HERE, "extractions.csv")):
    with open(path, encoding="utf-8-sig") as f:
        return {(r["file"], r["group"]): r for r in csv.DictReader(f) if r["clause"] == "wage_increase"}


def wage_check(recs, pages_for=None):
    """One result per expected row. pages_for(file) -> pages, or None to skip re-reading the PDF."""
    out = []
    for file, group, pdf, printed, nums in WAGES:
        r = recs.get((file, group))
        problems = []
        if not r:
            problems.append("no record")
        else:
            if r["final"] not in ("ok", "accepted"):
                problems.append(f"record is {r['final']}")
            if str(pdf) != r["pdf_page"]:
                problems.append(f"pdf page {r['pdf_page']}, expected {pdf}")
            if (str(printed) if printed else "") != r["printed_page"]:
                problems.append(f"printed page {r['printed_page'] or 'blank'}, expected {printed or 'blank'}")
            missing = {float(n) for n in nums} - {float(n) for n in numbers(r["quote"])}
            if missing:
                problems.append(f"numbers not in quote: {sorted(missing)}")
            if pages_for:
                v = verify(pages_for(file), pdf, r["quote"])
                if v["status"] != "verified":
                    problems.append(f"quote re-check: {v['status']} {v['problems']}")
        out.append({"file": file, "group": group, "pdf_page": pdf, "printed_page": printed,
                    "ok": not problems, "problems": "; ".join(problems)})
    return out


def main():
    pdf_dir = os.path.join(HERE, "pdfs")
    cache = {}

    def pages_for(name):
        if name not in cache:
            cache[name] = read_pages(os.path.join(pdf_dir, name))
        return cache[name]

    have_pdfs = all(os.path.exists(os.path.join(pdf_dir, f)) for f, *_ in WAGES)
    wages = wage_check(load_extractions(), pages_for if have_pdfs else None)

    art_rows, summary = [], []
    for name in CONTRACTS:
        path = os.path.join(pdf_dir, name)
        if not os.path.exists(path):
            summary.append((name, "PDF missing", 0, 0, 0))
            continue
        res = check(pages_for(name))
        for r in res["rows"]:
            if r["problem"] and (name, r["number"]) in KNOWN:
                r["problem"] = f"known exception: {KNOWN[(name, r['number'])]} ({r['problem']})"
            art_rows.append({"file": name, **r})
        bad = sum(1 for r in res["rows"] if r["problem"] and not r["problem"].startswith("known exception"))
        ok = res["has_toc"] and not bad
        summary.append((name, "pass" if ok else ("no contents found" if not res["has_toc"] else "fail"),
                        len(res["rows"]), bad, sum(r["sections"] for r in res["rows"])))

    with open(os.path.join(HERE, "phase0_articles.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["file", "number", "toc_title", "toc_page", "title", "pdf_page",
                                          "printed_page", "sections", "problem"])
        w.writeheader()
        w.writerows(art_rows)

    lines = ["# Phase 0 known-answer checks", "",
             f"## Wage rows: {sum(x['ok'] for x in wages)} of {len(wages)} reproduce"
             + ("" if have_pdfs else " (PDFs not found: quotes not re-checked)"), "",
             "| Contract | Group | PDF page | Printed page | Result |", "|---|---|---|---|---|"]
    for x in wages:
        lines.append(f"| {x['file'][:-4]} | {x['group']} | {x['pdf_page']} | {x['printed_page'] or ''} | "
                     f"{'pass' if x['ok'] else x['problems']} |")
    lines += ["", f"## Article lists: {sum(s[1] == 'pass' for s in summary)} of {len(summary)} match the contents", "",
              "| Contract | Result | Articles | Problems | Sections |", "|---|---|---|---|---|"]
    lines += [f"| {s[0][:-4]} | {s[1]} | {s[2]} | {s[3]} | {s[4]} |" for s in summary]
    lines += ["", "Details per article: phase0_articles.csv"]
    with open(os.path.join(HERE, "phase0_report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0 if all(x["ok"] for x in wages) and all(s[1] == "pass" for s in summary) else 1


if __name__ == "__main__":
    sys.exit(main())
