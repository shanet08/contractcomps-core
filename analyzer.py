"""Proposal analyzer: one report for one bargaining proposal, built from the phase modules.

  1. What changed  - redline against prior versions and the current contract article; history rows from file names
  2. What it costs - the article's sheet of a line-item cost-out (contractcomps/costout.py), if one is given
  3. Comparison    - filled in by app.py from the shown contract records (Phases 3 and 6, total comp)
  4. Risk flags    - the rules in contractcomps/risk.py, for the side set in CC_SIDE
  5. Counters      - 2-3 drafts with checked cites (Phase 4); one paid model call, only on request

The proposal and the cost-out are the user's bargaining data. They arrive as uploads or pasted text, are read
in memory and are never written to disk or the repository. Every value carries a cite: a proposal
page, a cost-out sheet and item, or a contract PDF page."""
import io
import os
import re

from contractcomps import redline as rl, risk, workload
from contractcomps.articles import HEAD, body_articles, is_heading, to_int, toc_articles
from contractcomps.pdftext import read_pages, needs_ocr
from contractcomps.proposal import map_to_clause, split_sections
from contractcomps.raises import amount_numbers
from contractcomps.history import history_rows

MAX_UPLOAD = 20 * 1024 * 1024
SIDE = os.environ.get("CC_SIDE", "both")   # whose exposure risk flags look for: management, union or both


def read_upload(name, data):
    """[{page, text}] of an uploaded .docx, .pdf or .txt, read from memory. page is None outside PDFs.
    Raises ValueError for other types and for scanned PDFs (no text layer)."""
    low = (name or "").lower()
    if low.endswith(".docx"):
        import docx
        return [{"page": None, "text": "\n".join(p.text for p in docx.Document(io.BytesIO(data)).paragraphs)}]
    if low.endswith(".pdf"):
        pages = read_pages(io.BytesIO(data))
        if needs_ocr(pages):
            raise ValueError(f"{name} is a scanned PDF with no text layer: paste its text instead")
        return [{"page": p["pdf_page"], "text": p["text"]} for p in pages]
    if low.endswith(".txt"):
        return [{"page": None, "text": data.decode("utf-8", errors="replace")}]
    raise ValueError(f"{name}: upload a .docx, .pdf or .txt file")


def full_text(pages):
    return "\n".join(p["text"] for p in pages)


def cite(name, page):
    return f"{name}, page {page}" if page else name


def article_text(pages, number):
    """(text, first page dict, title) of article `number` in a contract's read_pages() output, or None."""
    arts = body_articles(pages, toc_articles(pages))
    i = next((k for k, a in enumerate(arts) if a["number"] == number), None)
    if i is None:
        return None
    a = arts[i]
    end = arts[i + 1]["pdf_page"] if i + 1 < len(arts) else pages[-1]["pdf_page"]
    first = next(p for p in pages if p["pdf_page"] == a["pdf_page"])
    lines = "\n".join(p["text"] for p in pages if a["pdf_page"] <= p["pdf_page"] <= end).splitlines()
    head = lambda l: (m := HEAD.match(l)) and is_heading(m.group(2)) and to_int(m.group(1))
    start = next(k for k, l in enumerate(lines) if head(l) == number)
    stop = next((k for k in range(start + 1, len(lines)) if head(lines[k]) not in (None, False, number)), len(lines))
    return "\n".join(lines[start:stop]), first, a["title"]


def changes(name, words_new, base_name, words_base):
    ops = rl.redline(words_base, words_new)
    return {"against": base_name, "proposal": name, "ops": ops,
            "added": sum(len(w) for o, w in ops if o == "insert"),
            "deleted": sum(len(w) for o, w in ops if o == "delete"),
            "similarity": round(rl.similarity(words_base, words_new), 3)}


def proposal_numbers(name, pages):
    """Every % and $ figure in the proposal with the sentence it is in and its page."""
    out = []
    for p in pages:
        for s in workload.sentences(p["text"]):
            nums = sorted(amount_numbers(s))
            if nums:
                out.append({"numbers": nums, "sentence": s[:400], "cite": cite(name, p["page"])})
    return out


def topics(text):
    """(clause types, workload terms) the proposal is about. Clause types come from the taxonomy
    keywords of each section (proposal.map_to_clause); workload terms from the Phase 3 patterns."""
    clauses = []
    for sec in split_sections(text):
        k = map_to_clause(sec["text"])
        if k and k not in clauses:
            clauses.append(k)
    terms = [t for t in workload.TERMS if workload.find([{"pdf_page": 1, "text": text}], t)]
    return clauses, terms


def risk_flags(name, pages):
    out = []
    for p in pages:
        for f in risk.scan(p["text"], side=SIDE):
            out.append({**f, "cite": cite(name, p["page"])})
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(out, key=lambda f: order[f["severity"]])


def costing(data, sheet="", article=""):
    """Cost-out from a line-item workbook (bytes, read in memory). Picks the sheet named, or the one
    whose name holds the article number. Returns {sheet, items, totals, changes, sheets}."""
    import openpyxl
    from contractcomps.costout import read_rows, totals, changes as moved
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    names = wb.sheetnames
    if not sheet and article:
        n = re.search(r"\d+", article)
        sheet = next((s for s in names if n and re.search(rf"(?<!\d){n.group()}(?!\d)", s)), "")
    if sheet not in names and len(names) == 1:
        sheet = names[0]
    if sheet not in names:
        return {"sheet": sheet, "sheets": names, "items": [], "error": "Pick the article's sheet: " + ", ".join(names)}
    try:
        items = read_rows(wb[sheet].iter_rows(values_only=True))
    except ValueError as e:
        return {"sheet": sheet, "sheets": names, "items": [], "error": f"Sheet '{sheet}': {e}"}
    return {"sheet": sheet, "sheets": names, "items": items, "totals": totals(items), "changes": moved(items)}


def history(names):
    return history_rows([n for n in names if n])


def build(proposal_name, pages, priors=(), contract=None, series_names=(), cost=None):
    """The report minus comparisons and counters (app.py adds those).
    priors: [(name, pages)]; contract: (label, article text, first-page dict, title) or None."""
    text = full_text(pages)
    words = rl.words(text)
    redlines = [changes(proposal_name, words, n, rl.words(full_text(p))) for n, p in priors]
    if contract:
        label, atext, first, title = contract
        redlines.append(changes(proposal_name, words, f"{label}, Article {title} (from PDF page {first['pdf_page']}, "
                                f"printed page {first.get('printed_page') or 'none'})", rl.words(atext)))
    clauses, terms = topics(text)
    return {"name": proposal_name, "text": text, "pages": pages, "redlines": redlines,
            "history": history([proposal_name, *(n for n, _ in priors), *series_names]),
            "numbers": proposal_numbers(proposal_name, pages), "clauses": clauses, "terms": terms,
            "risks": risk_flags(proposal_name, pages), "cost": cost, "comparisons": [], "counters": None}


# ---------- Word ----------

def _redline_para(doc, ops):
    from docx.enum.text import WD_COLOR_INDEX
    para = doc.add_paragraph()
    for op, ws in ops:
        run = para.add_run(" ".join(ws) + " ")
        if op == "delete":
            run.font.strike = True
        elif op == "insert":
            run.font.highlight_color = WD_COLOR_INDEX.YELLOW


def _table(doc, headers, rows, cites, notes):
    """Table whose first cell in each row gets a footnote with that row's cite."""
    from contractcomps.exhibit import footnote_mark
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    for cell, h in zip(t.rows[0].cells, headers):
        cell.paragraphs[0].add_run(str(h)).bold = True
    for row, c in zip(rows, cites):
        cells = t.add_row().cells
        for cell, v in zip(cells, row):
            cell.text = "" if v is None else str(v)
        notes.append(c)
        footnote_mark(cells[0].paragraphs[0], len(notes))


def write_docx(rep, out):
    """The whole report as Word, cites as footnotes. out: path or file object."""
    from docx import Document
    from contractcomps.exhibit import attach_footnotes, footnote_mark
    from contractcomps.drafting import LABEL
    doc, notes = Document(), []
    doc.add_heading(f"Proposal analysis: {rep['name']}", 1)
    doc.add_paragraph("Prepared from the proposal, the cost-out (if given) and published Oregon "
                      "public-sector contracts. Each row's source is in its footnote. Risk flags are prompts for review, "
                      "not legal advice.")
    if rep.get("library"):
        doc.add_paragraph(rep["library"] + ".")
    doc.add_heading("1. What changed", 2)
    if rep["history"]:
        _table(doc, ["Date", "Status", "Title"],
               [[h["Date"], h["Status"], h["Title"]] for h in rep["history"]],
               ["From the file names of the proposal series"] * len(rep["history"]), notes)
    for r in rep["redlines"]:
        doc.add_heading(f"Against {r['against']}", 3)
        doc.add_paragraph(f"{r['added']} words added, {r['deleted']} deleted (struck = deleted, highlighted = added).")
        _redline_para(doc, r["ops"])
    if not rep["redlines"]:
        doc.add_paragraph("No prior version or contract article was given.")

    doc.add_heading("2. What it costs", 2)
    c = rep["cost"]
    if c and c.get("items"):
        t = c["totals"]
        doc.add_paragraph(f"Sheet '{c['sheet']}': estimated cost ${t['cost']:,.0f} (ongoing ${t['ongoing']:,.0f}, one-time "
                          f"${t['one_time']:,.0f}), FTE {t['fte']:g}"
                          + (f"; {t['previous_label']} ${t['previous']:,.0f}, change {t['change']:+,.0f}" if "previous" in t else ""))
        _table(doc, ["Item", "Type", "Cost", "FTE", "Previous"],
               [[i["item"], i["type"], f"${i['cost']:,.0f}" if i["cost"] is not None else "", i["fte"] or "",
                 f"${i['previous']:,.0f}" if i["previous"] is not None else ""] for i in c["items"]],
               [f"Cost-out, sheet '{c['sheet']}', item '{i['item']}'" + (f", reference {i['ref']}" if i["ref"] else "")
                for i in c["items"]], notes)
    else:
        doc.add_paragraph((c or {}).get("error") or "No cost-out was given.")
    cz = rep.get("census_cost")
    if cz:
        from contractcomps.census import combine_small
        doc.add_heading("Cost against the employee census", 3)
        doc.add_paragraph(cz["cite"] + (f". {cz['warnings']} census warnings are open." if cz["warnings"] else "."))
        _table(doc, ["Year", "Baseline", "With proposal", "Ongoing change", "One-time", "Total change"],
               [[y["year"], f"${y['baseline']:,.0f}", f"${y['scenario']:,.0f}", f"{y['ongoing']:+,.0f}", f"{y['one_time']:+,.0f}",
                 f"{y['change']:+,.0f}"] for y in cz["years"]], [cz["cite"]] * len(cz["years"]), notes)
        groups = combine_small(cz["groups"])
        _table(doc, ["Group", "Employees", "FTE", "Change over all years"],
               [[k, int(g["employees"]), f"{g['fte']:g}", f"{g['change']:+,.0f}"] for k, g in groups.items()],
               [f"Census totals by group; groups under 5 employees combined. {cz['cite']}"] * len(groups), notes)
    if rep["numbers"]:
        doc.add_heading("Figures in the proposal", 3)
        _table(doc, ["Figures", "Sentence"], [[", ".join(f"{n:g}" for n in x["numbers"]), x["sentence"]] for x in rep["numbers"]],
               [x["cite"] for x in rep["numbers"]], notes)

    doc.add_heading("3. How it compares", 2)
    for block in rep["comparisons"]:
        doc.add_heading(block["title"], 3)
        if block.get("note"):
            doc.add_paragraph(block["note"])
        if block["rows"]:
            _table(doc, block["headers"], [r["cells"] for r in block["rows"]], [r["cite"] for r in block["rows"]], notes)
    if not rep["comparisons"]:
        doc.add_paragraph("No clause type or workload term was recognized in the proposal.")

    doc.add_heading("4. Risk flags", 2)
    if rep["risks"]:
        _table(doc, ["Severity", "Rule", "Proposal sentence", "Why it matters", "Sample alternative"],
               [[f["severity"], f["rule"].replace("_", " "), f["sentence"], f["why"] + (f" Basis: {f['basis']}" if f.get("basis") else ""), f["suggested_alternative"]] for f in rep["risks"]],
               [f["cite"] for f in rep["risks"]], notes)
    else:
        doc.add_paragraph("No risk rule matched.")

    doc.add_heading("5. Counter options", 2)
    if rep["counters"] and rep["counters"].get("options"):
        doc.add_paragraph(LABEL).runs[0].bold = True
        for k, o in enumerate(rep["counters"]["options"], 1):
            mark = {"use": " (team: using this)", "aside": " (team: set aside)"}.get(o.get("decision"), "")
            doc.add_heading(f"Option {k}: {o.get('title', '')}{mark}", 3)
            doc.add_paragraph(o.get("language", ""))
            doc.add_paragraph(f"Why: {o.get('rationale', '')}")
            doc.add_paragraph(f"Citations: {o['status']}")
            for ch in o["checks"]:
                p = doc.add_paragraph(f"\"{ch.get('quote')}\" ({ch['status']})", style="List Bullet")
                notes.append(f"{ch.get('contract')}, PDF page {ch.get('pdf_page')}")
                footnote_mark(p, len(notes))
    else:
        doc.add_paragraph("Not drafted. Drafting makes one paid model call and runs only when asked.")
    if notes:
        attach_footnotes(doc, notes)
    doc.save(out)


# ---------- cost against an employee census ----------
RAISE_WORDS = re.compile(r"increase|cola|raise|salary schedule", re.I)
LUMP_WORDS = re.compile(r"one[- ]time|lump|ratification|signing", re.I)


def suggested_levers(rep):
    """Raise % by year and a lump sum read from the proposal's sentences, to pre-fill the census form.
    Only a suggestion: nothing is costed until the person confirms the levers."""
    raises, lump = [], None
    for x in rep["numbers"]:
        s = x["sentence"]
        if RAISE_WORDS.search(s):
            raises += [float(m) for m in re.findall(r"(\d+(?:\.\d+)?)\s*%", s) if 0 < float(m) < 20]
        if lump is None and LUMP_WORDS.search(s):
            m = re.search(r"\$\s?([\d,]+(?:\.\d+)?)", s)
            lump = float(m.group(1).replace(",", "")) if m else None
    return {"raises": raises[:4], "lump": lump}


def describe(levers, years):
    parts = [f"{years} year(s) from the census year"]
    parts += [f"year {x['year']} raise {x['pct']:g}% from month {x.get('month') or 7}"
              + (f" for {', '.join(g if isinstance(g, str) else ' '.join(g) for g in x['groups'])}" if x.get("groups") else "")
              for x in levers.get("raises", ())]
    parts += [f"year {x['year']} lump sum ${x['amount']:,.0f}" + (" (top step only)" if x.get("top_only") else "")
              + ("" if x.get("pers", True) else " (not PERS-subject)") + (f" FTE >= {x['min_fte']:g}" if x.get("min_fte") else "")
              for x in levers.get("lumps", ())]
    if levers.get("freeze"):
        parts.append("no step movement in year(s) " + ", ".join(map(str, sorted(levers["freeze"]))))
    if levers.get("health_cap"):
        parts.append("employer health cap $/month " + ", ".join(f"{k} {v:,.0f}" for k, v in levers["health_cap"].items()))
    grp = lambda x: f" for {', '.join(x['groups'])}" if x.get("groups") else ""
    parts += [f"from year {x['year']} a new top step {x['pct']:g}% above the old top{grp(x)}" for x in levers.get("new_top", ())]
    if levers.get("floor"):
        f = levers["floor"]
        parts.append(f"from year {f.get('year', 1)} pay floor ${f['amount']:,.0f} per 1.0 FTE{grp(f)}")
    for x in levers.get("other_costs", ()):
        l = x["line"]
        parts.append(f"from year {x['year']} {x['name']} " + (f"{l['pct'] * 100:g}% of pay" if "pct" in l else f"${l['per_fte']:,.0f} per 1.0 FTE a year")
                     + grp(x))
    if levers.get("opt_out_monthly") is not None:
        parts.append(f"opt-out ${levers['opt_out_monthly']:,.0f}/month")
    return "; ".join(parts)


def census_cost(profile, years, levers):
    """Totals only: per year baseline, scenario, ongoing and one-time change; change by group over all years."""
    from contractcomps import costing
    res = costing.project(profile["rows"], profile["groups"], years, **levers)
    t = lambda x: x["total"].get("total", 0)
    groups = {}
    for y in res:
        for name, g in y["baseline"]["groups"].items():
            s = y["scenario"]["groups"].get(name, {})
            out = groups.setdefault(name, {"employees": g["employees"], "fte": g["fte"], "change": 0.0})
            out["change"] = round(out["change"] + s.get("total", 0) - g.get("total", 0), 2)
    classes = {}
    for y in res:
        for name, g in y["baseline"]["classes"].items():
            out = classes.setdefault(name, {"employees": g["employees"], "change": 0.0})
            out["change"] = round(out["change"] + y["scenario"]["classes"].get(name, {}).get("total", 0) - g["total"], 2)
    missing = {}
    for g in res[0]["baseline"]["groups"].values():
        for k, v in g["missing"].items():
            missing[k] = missing.get(k, 0) + v
    return {"years": [{"year": y["year"], "status_quo": y["status_quo"], "baseline": t(y["baseline"]), "scenario": t(y["scenario"]),
                       "ongoing": y["ongoing_change"], "one_time": y["one_time"], "change": round(t(y["scenario"]) - t(y["baseline"]), 2),
                       "by_line": y["change"]} for y in res],
            "groups": groups, "classes": classes, "missing": missing,
            "cite": f"Census as of {profile['date']} ({profile['fy']}), {len(profile['rows'])} rows, fingerprint "
                    f"{profile['fingerprint'][:12]}; scenario: {describe(levers, years)}",
            "warnings": len(profile["warnings"])}
