"""ContractComps web app (MVP). Comparator view of Oregon community college contracts.

Reads extractions.csv (rebuild it with `python run_extract.py --report`, no model calls)
and serves PDFs from pdfs/. Only records whose final status is ok or accepted are shown.

Run (PowerShell, from this folder):
    $env:CC_PASSWORD = "pick-a-password"
    python -m uvicorn app:app --port 8000
then open http://localhost:8000 (any user name, that password).
"""
import csv, io, json, os, re, secrets, statistics
from html import escape
from urllib.parse import urlencode
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from contractcomps.taxonomy import BY_KEY, PAYMENT_TYPE_NOTES
from contractcomps import instance, refemp

HERE = Path(__file__).parent
SECTIONS = {"Wages": ["wage_increase", "step_schedule", "one_time_payment", "reopener"],
            "Benefits": ["health_insurance", "retirement", "sick_leave", "vacation", "holidays"],
            "Contract topics": ["grievance", "layoff_bumping", "evaluation"]}
CLAUSES = [x for xs in SECTIONS.values() for x in xs]
HOME = os.environ.get("CC_HOME", "")   # the user's own college as the data spells it, for rank and gap
# Claude-reviewed records show only when CC_SHOW_CLAUDE=1 (after a person's spot-check of Claude's calls passes).
SHOWN = ("ok", "accepted", "sourced") + (("claude_accepted",) if os.environ.get("CC_SHOW_CLAUDE") == "1" else ())

security = HTTPBasic(auto_error=False)
# Library routes that other colleges' copies call; they check a per-college library token instead.
TOKEN_ROUTES = {"/library/intake", "/library/release.zip", "/library/version.json"}


def check_password(request: Request, creds: HTTPBasicCredentials = Depends(security)):
    if request.url.path in TOKEN_ROUTES:
        return
    pw = os.environ.get("CC_PASSWORD", "")
    if not pw or creds is None or not secrets.compare_digest(creds.password.encode(), pw.encode()):
        raise HTTPException(401, "Wrong password", headers={"WWW-Authenticate": "Basic"})


app = FastAPI(dependencies=[Depends(check_password)])


def contract_label(file):
    """'Lane_CC_Faculty_LCCEA_2025_2029.pdf' -> ('Lane CC', 'Faculty LCCEA 2025 2029')."""
    stem = file.removesuffix(".pdf")
    college, _, unit = stem.partition("_CC_")
    return college.replace("_", " ") + " CC", unit.replace("_", " ")


def unit_type(file):
    """Bargaining-unit type from the contract file name. Academic professionals in faculty units count as faculty."""
    return "classified" if "Classified" in file or "Child_Development" in file else "faculty"


PART_TIME = re.compile(r"part[- ]time|adjunct|hourly|less than", re.I)


def peer_class(file, group=""):
    """Like-for-like class: faculty, academic professionals and classified, full- or part-time, are never ranked together."""
    g = group or ""
    if unit_type(file) == "classified":
        base = "Classified"
    elif re.search(r"academic prof", g, re.I) and not re.search(r"faculty", g, re.I):
        base = "Academic professionals"
    else:
        base = "Faculty"
    return base + (", part-time" if PART_TIME.search(g) else "")


def corrections(path=HERE / "corrections.csv"):
    """Reviewed fixes to one field of a shown record: {(file, clause, group): [(field, value, note)]}."""
    out = {}
    if Path(path).exists():
        for c in csv.DictReader(open(path, encoding="utf-8-sig")):
            out.setdefault((c["file"], c["clause"], c["group"]), []).append((c["field"], c["value"], c["note"]))
    return out


def load(path=HERE / "extractions.csv", fixes_path=HERE / "corrections.csv", extra_path=HERE / "supplements.csv"):
    rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
    if Path(extra_path).exists():   # figures from a published source other than the contract PDF
        rows += [dict(r, final="sourced", source_url=r["source_url"] if r.get("source_url", "").startswith("https://") else "")
                 for r in csv.DictReader(open(extra_path, encoding="utf-8-sig"))]
    fixes = corrections(fixes_path)
    for r in rows:
        r["college"], r["unit"] = contract_label(r["file"])
        r["unit_type"] = unit_type(r["file"])
        r["fields"] = json.loads(r["fields"]) if r["fields"] else {}
        for f, v, note in fixes.get((r["file"], r["clause"], r["group"]), []):
            old = r["fields"].get(f)
            r["fields"][f] = v
            r["reviewer_note"] = "; ".join(x for x in (r.get("reviewer_note", ""), f"{f.replace('_', ' ')} corrected from {old} to {v}: {note}") if x)
        # no checker-matched page: fall back to the page the model cited
        r["page_cited_only"] = not r["pdf_page"] and bool(r.get("model_page"))
        if r["page_cited_only"]:
            r["pdf_page"] = r["model_page"]
    return rows


def in_scope(r, kind="", colleges=()):
    return (not kind or r["unit_type"] == kind) and (not colleges or r["college"] in colleges)


def comparison(rows, clause, payment_type="", kind="", colleges=()):
    """Shown records for one clause, plus contracts with none (never guessed)."""
    rows = [r for r in rows if in_scope(r, kind, colleges)]
    shown = [r for r in rows if r["clause"] == clause and r["final"] in SHOWN
             and (not payment_type or r["payment_type"] == payment_type)]
    shown.sort(key=lambda r: (r["college"], r["unit"], r["group"]))
    have = {r["file"] for r in shown}
    missing = sorted({r["file"] for r in rows} - have)
    return shown, missing


def field_keys(clause):
    return [f for f in BY_KEY[clause].fields if f != "payment_type"]


def status_text(r):
    if r["final"] == "sourced" and not r.get("source_url") and r.get("pdf_page"):
        return f"From the contract (PDF page {r['pdf_page']}), added by Claude from a page check; not machine-checked" + (
            f" ({r['reviewer_note']})" if r.get("reviewer_note") else "")
    if r["final"] == "sourced":
        return f"From {r.get('source_label') or 'a published source'}; not a contract quote" + (
            f" ({r['reviewer_note']})" if r.get("reviewer_note") else "")
    if r["final"] == "ok":
        return "Machine-checked: two runs agree and the quote is on the cited page"
    if r["final"] == "claude_accepted":
        return "Claude-reviewed: Claude read the quote and judged the values right; not yet checked by a person" + (
            f" ({r['reviewer_note']})" if r["reviewer_note"] else "")
    note = f" ({r['reviewer_note']})" if r["reviewer_note"] else ""
    return "Accepted by Shane" + note


def source_text(r):
    if r["final"] == "sourced" and r.get("source_url"):
        return r.get("source_label") or "Published source"
    printed = r["printed_page"] or "none"
    cited = " (as cited; not matched by the checker)" if r.get("page_cited_only") else ""
    return f"PDF page {r['pdf_page']}{cited}, printed page {printed}"


def show(v):
    return "—" if v in (None, "") else str(v)


def nice(key):
    return key.replace("_", " ").capitalize()


# ---------- comparator averages ----------
# Averages use only plain fixed percentages and dollar amounts. Anything tied to CPI, a formula,
# a flat dollar raise or a "plus" add-on is listed as not averaged rather than guessed at.

NOT_PLAIN = ("cpi", "inflation", "plus", "total", "$", "average", "lump", "federal", "minimum", "floor", "additional")
MONTHS = "january february march april may june july august september october november december".split()


def fiscal_years(text):
    """Fiscal years (by start year, July-June) named in an effective-date string."""
    text = text or ""
    years = []
    for m in re.finditer(r"([A-Za-z]+)\s+\d{1,2},\s*(\d{4})|(\d{4})\s*[-/]\s*\d{2,4}|\bFY\s?(\d{2})(\s*-\s*\d{2})?", text):
        month, year, span, fy, fy_end = m.groups()
        if year:  # a dated change; June dates start the coming fiscal year (e.g. June 21, 2023 -> 2023-24)
            y = int(year) - (month.lower() in MONTHS and MONTHS.index(month.lower()) < 5)
        else:
            # "FY 24-25" starts 2024; a bare "FY23" ends in 2023, so it starts 2022
            y = int(span) if span else 2000 + int(fy) - (0 if fy_end else 1)
        if y not in years:
            years.append(y)
    return years


def pct_by_year(fields):
    """{fiscal start year: percent} for a wage record with plain fixed percentages, else None."""
    amount = (fields.get("amount") or "")
    if not amount or any(w in amount.lower() for w in NOT_PLAIN):
        return None
    segs = [x for x in amount.split(";") if x.strip()]
    if any(fiscal_years(x) for x in segs):  # a side note on step size isn't a raise
        segs = [x for x in segs if fiscal_years(x) or "step" not in x.lower()]
    pcts, labels = [], []
    for seg in segs:
        nums = re.findall(r"(\d+(?:\.\d+)?)\s*%", seg)
        if len(nums) != 1:
            return None
        pcts.append(float(nums[0]))
        labels.append(fiscal_years(seg))
    if all(len(l) == 1 for l in labels):
        return {l[0]: p for l, p in zip(labels, pcts)}
    if any(labels):
        return None
    years = fiscal_years(fields.get("effective_date"))
    if len(pcts) == 1 and years:
        return {y: pcts[0] for y in years}
    if years and len(pcts) == len(years):
        return dict(zip(years, pcts))
    return None


def plain_number(text, unit):
    """A single plain '$1,500' or '3%' amount, else None."""
    text = (text or "").strip()
    pat = r"\$\s?([\d,]+(?:\.\d+)?)" if unit == "$" else r"(\d+(?:\.\d+)?)\s*%"
    m = re.fullmatch(pat, text)
    return float(m.group(1).replace(",", "")) if m else None


def stats(values):
    return {"n": len(values), "avg": sum(values) / len(values), "min": min(values), "max": max(values)} if values else None


# Contracts where steps are not one a year: file -> (years, note citing the contract page). Fill only from the
# contract's own step rule, with its page. "by load" = steps follow hours or credits taught, not years.
YEARS_TO_TOP = {
    "Clackamas_CC_Full_time_faculty.pdf": (15, "3 years at Step 3, 5 at Step 2, 7 at Step 1; Art. J.2, PDF pp. 25-26"),
    "Clackamas_CC_Associate_part_time_faculty.pdf": ("by load", "one level per 510 contact hours, level 5 at 3,060; "
                                                     "PDF p. 25"),
    "Mt_Hood_CC_Part_time_Faculty_and_Tutor.pdf": ("by load", "levels by accumulated ILCs (45 per level) or work "
                                                   "hours (1,000 per level); Art. 18, PDF pp. 62-63"),
    "Umpqua_CC_Part_time_faculty_UCCPTFA_2022_2025.pdf": ("by load", "one step per 30 ILCs or 9 terms taught, "
                                                          "with a satisfactory evaluation; PDF p. 19"),
}


def years_to_top(file, c):
    """(years, note) from entry to the top step, or None when there is no schedule or override."""
    if file in YEARS_TO_TOP:
        return YEARS_TO_TOP[file]
    if c and c.get("steps", 0) > 1:
        return c["steps"] - 1, "assumes one step a year"
    return None


def load_schedules(path=HERE / "step_schedules_v2.csv", extra_path=HERE / "step_schedules_extra.csv",
                   fixes_path=HERE / "schedule_fixes.csv"):
    """Step % per contract, recomputed here from the printed step amounts written by step_schedules_v2.py,
    plus schedule lines from published non-contract sources (step_schedules_extra.csv, with source_url).
    schedule_fixes.csv holds reviewed fixes per line (file + pdf_page + text in its name): the year when only
    the page heading gives it, a ranked_as label (contracts with two ranked groups), or exclude."""
    lines = []
    for p in (path, extra_path):
        if Path(p).exists():
            lines += list(csv.DictReader(open(p, encoding="utf-8-sig")))
    fixes = list(csv.DictReader(open(fixes_path, encoding="utf-8-sig"))) if Path(fixes_path).exists() else []
    for r in lines:
        for x in fixes:
            if x["file"] == r["file"] and x["pdf_page"] == r["pdf_page"] and x["match"] in r["schedule"]:
                r.update({k: x[k] for k in ("year", "ranked_as") if x.get(k)})
                if x.get("exclude"):
                    r["flags"] = f"left out: {x.get('note', '')}"
    out = {}
    for r in lines:
        vals = [float(v.replace("$", "").replace(",", "")) for v in r["values"].split(";") if v.strip()]
        pcts = [round((b / a - 1) * 100, 2) for a, b in zip(vals, vals[1:]) if a > 0]
        line = dict(r, pcts=pcts)
        c = out.setdefault(r["file"], {"lines": [], "pcts": [], "flagged_pcts": [], "pages": set(), "steps": 0})
        if not r.get("flags"):  # flagged lines (tiers, non-annual steps) don't count as yearly steps
            c["steps"] = max(c["steps"], len(vals))
        c["lines"].append(line)
        c["pages"].add(r["pdf_page"])
        c["flagged_pcts" if r.get("flags") else "pcts"] += pcts
    for c in out.values():
        # a contract whose only schedule is flagged still gets a figure, marked as flagged
        c["flagged"] = not c["pcts"] and bool(c["flagged_pcts"])
        if c["flagged"]:
            c["pcts"] = c["flagged_pcts"]
        c["typical"] = statistics.median(c["pcts"]) if c["pcts"] else None
    return out


def averages(rows, kind="", colleges=()):
    """Basic comparator figures from shown records in scope."""
    rows = [r for r in rows if r["final"] in SHOWN and in_scope(r, kind, colleges)]
    contracts = {r["file"] for r in rows} or set()
    out = {"contracts": len(contracts)}

    wages, skipped = {}, []
    for r in rows:
        if r["clause"] != "wage_increase":
            continue
        got = pct_by_year(r["fields"])
        if got is None:
            skipped.append(r)
        for y, p in (got or {}).items():
            wages.setdefault(y, []).append(p)
    out["wages"] = {y: stats(v) for y, v in sorted(wages.items())}
    out["wages_skipped"] = skipped

    steps = [r for r in rows if r["clause"] == "step_schedule"]
    out["step_contracts"] = len({r["file"] for r in steps})
    out["step_pct"] = stats([v for r in steps if (v := plain_number(r["fields"].get("approx_pct_per_step"), "%")) is not None])
    sched = load_schedules()
    out["step_calc"] = stats([sched[f]["typical"] for f in sorted(contracts) if f in sched and sched[f]["typical"] is not None])

    lumps = {}
    for r in rows:
        if r["clause"] == "one_time_payment":
            t = lumps.setdefault(r["payment_type"] or "other", {"records": 0, "contracts": set(), "dollars": []})
            t["records"] += 1
            t["contracts"].add(r["file"])
            if (v := plain_number(r["fields"].get("amount"), "$")) is not None:
                t["dollars"].append(v)
    out["lumps"] = {k: dict(v, contracts=len(v["contracts"]), dollars=stats(v["dollars"])) for k, v in sorted(lumps.items())}
    out["reopener_contracts"] = len({r["file"] for r in rows if r["clause"] == "reopener"})
    return out


def fy(y):
    return f"{y}-{(y + 1) % 100:02d}"


# ---------- pages ----------

CSS = """body{font:15px/1.45 system-ui,sans-serif;margin:0;color:#1c2430;background:#f6f7f9}
header{background:#1f3a5f;color:#fff;padding:14px 24px}header h1{margin:0;font-size:20px}
header p{margin:2px 0 0;opacity:.8;font-size:13px}main{padding:16px 24px;max-width:1400px}
nav a{display:inline-block;padding:6px 12px;margin:0 6px 8px 0;border-radius:6px;background:#e3e8ef;color:#1f3a5f;text-decoration:none}
nav a.on{background:#1f3a5f;color:#fff}table{border-collapse:collapse;width:100%;background:#fff}
th,td{border-bottom:1px solid #e1e4e8;padding:8px;text-align:left;vertical-align:top}
th{background:#eef1f5;font-size:13px;position:sticky;top:0}td.c{font-weight:600}
details summary{cursor:pointer;color:#1f3a5f}blockquote{margin:6px 0;padding:6px 10px;border-left:3px solid #9bb0c9;background:#f3f6fa;font-size:13px;white-space:pre-wrap}
.note{font-size:12px;color:#5a6472}.tag{display:inline-block;background:#fff4d6;border-radius:4px;padding:1px 6px;font-size:12px}
.ok{color:#17663a}.acc{color:#8a5a00}.cl{color:#5a3d8a}.src{color:#0b5c73}.bar{margin:10px 0;display:flex;gap:12px;align-items:center;flex-wrap:wrap}
.btn{background:#1f3a5f;color:#fff;padding:6px 12px;border-radius:6px;text-decoration:none}
.panel{background:#fff;border:1px solid #e1e4e8;border-radius:8px;padding:10px 14px;margin:0 0 12px}
.panel h2{font-size:16px;margin:6px 0}.panel h3{font-size:14px;margin:12px 0 4px}table.sum{width:auto}table.sum td,table.sum th{padding:4px 12px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:4px;margin:8px 0}.cb{font-size:14px}
button.btn{border:0;font:inherit;cursor:pointer}nav.toggle a{border-radius:16px}
tr.home td{background:#fff4d6;font-weight:600}tr.cls th{background:#eef2f6;text-align:left}.rl{margin:6px 0}
ins{background:#fff3a0;text-decoration:none}del{color:#a11}
footer{padding:16px 24px;font-size:12px;color:#5a6472}"""


def page(title, body):
    return HTMLResponse(f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)} · ContractComps</title>
<style>{CSS}</style></head><body><header><h1>ContractComps</h1>
<p>Oregon community college contracts · comparator view for HR and labor relations</p></header>
<main>{body}</main><footer>Every value links to its contract quote and page. "Machine-checked" means two model runs agree and the quote
is on the cited page with matching numbers; it is not a person's check, so confirm the clause is the right kind for your comparison.
Not legal advice. {escape(library_note())} · <a href="/library">Contract library</a></footer></body></html>""")


def library_note():
    from contractcomps.library import version
    v = version(HERE)
    return f"Library as of {v}" if v else "Library: this copy's own data (no library release applied)"


KINDS = {"": "All units", "classified": "Classified", "faculty": "Faculty"}


def scope(kind, c):
    """Validate the employee-type toggle and comparator list against the data."""
    rows = load()
    if kind not in KINDS:
        raise HTTPException(404, "Unknown employee type")
    colleges = sorted({r["college"] for r in rows})
    if any(x not in colleges for x in c):
        raise HTTPException(404, "Unknown college")
    return rows, colleges, tuple(c)


def money(v):
    return f"${v:,.0f}"


def summary_html(a, kind, comps):
    who = ", ".join(comps) if comps else "all colleges"
    head = (f"<p class='note'>{escape(KINDS[kind])} · {escape(who)} · "
            f"{a['contracts']} contracts. Averages count each record (unit or group) once and use only "
            f"plain fixed figures; CPI-linked, formula and flat-dollar terms are listed, not averaged.</p>")
    w = "".join(f"<tr><td>{fy(y)}</td><td><b>{v['avg']:.2f}%</b></td><td>{v['min']:g}% to {v['max']:g}%</td>"
                f"<td>{v['n']}</td></tr>" for y, v in a["wages"].items())
    wages = (f"<table class='sum'><thead><tr><th>Fiscal year</th><th>Average raise</th><th>Range</th>"
             f"<th>Records</th></tr></thead><tbody>{w}</tbody></table>" if w else "<p>No plain fixed raises.</p>")
    sk = "".join(f"<li>{escape(r['college'])} · {escape(r['unit'])} ({escape(r['group'])}): "
                 f"{escape(show(r['fields'].get('amount')))}</li>" for r in a["wages_skipped"])
    if sk:
        wages += f"<details><summary>Not averaged ({len(a['wages_skipped'])})</summary><ul class='note'>{sk}</ul></details>"
    sp = a["step_pct"]
    sc = a["step_calc"]
    calc = (f"<p>Typical step calculated from salary schedules: <b>{sc['avg']:.2f}%</b> average across "
            f"{sc['n']} contracts ({sc['min']:.2f}% to {sc['max']:.2f}%).</p>" if sc else "")
    steps = calc + (f"<p>{a['step_contracts']} of {a['contracts']} contracts have step increases"
             + (f"; average step where a single % is stated: <b>{sp['avg']:.2f}%</b> ({sp['n']} records, "
                f"{sp['min']:g}% to {sp['max']:g}%)." if sp else ".") + "</p>")
    l = "".join(f"<tr><td>{escape(nice(t))}</td><td>{v['contracts']}</td><td>{v['records']}</td><td>"
                + (f"{money(v['dollars']['avg'])} ({v['dollars']['n']} with a single $ amount; "
                   f"{money(v['dollars']['min'])} to {money(v['dollars']['max'])})" if v["dollars"] else "—")
                + "</td></tr>" for t, v in a["lumps"].items())
    lumps = (f"<table class='sum'><thead><tr><th>Payment type</th><th>Contracts</th><th>Records</th>"
             f"<th>Average flat amount</th></tr></thead><tbody>{l}</tbody></table>")
    reo = f"<p>{a['reopener_contracts']} of {a['contracts']} contracts have a wage or economic reopener.</p>"
    return (f"<details open class='panel'><summary><b>Comparator averages</b></summary>{head}"
            f"<h3>Wage increases</h3>{wages}<h3>Step increases</h3>{steps}"
            f"<h3>One-time payments</h3>{lumps}<h3>Reopeners</h3>{reo}</details>")


def schedules_html(rows, kind, comps):
    sched = load_schedules()
    files = sorted({r["file"] for r in rows if in_scope(r, kind, comps)})
    out = []
    for f in files:
        college, unit = contract_label(f)
        c = sched.get(f)
        ytt = years_to_top(f, c)
        ytt = f"<td>{ytt[0]} <span class='note'>({escape(ytt[1])})</span></td>" if ytt else "<td>–</td>"
        if not c or c["typical"] is None:
            out.append(f"<tr><td class='c'>{escape(college)}</td><td>{escape(unit)}</td><td colspan='3'>"
                       f"<span class='note'>No usable salary schedule found</span></td>{ytt}</tr>")
            continue
        where = lambda l: (f"{escape(l['source_label'])}, not a contract quote" if l.get("source_url") else
                           f"PDF p. {escape(l['pdf_page'])}, printed p. {escape(l['printed_page'] or 'none')}")
        lines = "".join(f"<li>{escape(l['schedule'])} ({where(l)}): {escape(l['values'])} → "
                        f"{', '.join(f'{p:g}%' for p in l['pcts'])}{' ⚠ ' + escape(l['flags']) if l.get('flags') else ''}</li>"
                        for l in c["lines"])
        pages = ", ".join(sorted(c["pages"] - {""}, key=lambda p: int(p) if p.isdigit() else 0)) or ""
        url = next((l["source_url"] for l in c["lines"] if l.get("source_url", "").startswith("https://")), "")
        out.append(f"<tr><td class='c'>{escape(college)}</td><td>{escape(unit)}</td><td><b>{c['typical']:.2f}%</b>{' ⚠ flagged, check the page' if c['flagged'] else ''}</td>"
                   f"<td>{min(c['pcts']):g}% to {max(c['pcts']):g}%</td><td><details><summary>{len(c['lines'])} "
                   f"schedule lines, {'PDF pages ' + escape(pages) if pages else 'from a published schedule (not the contract)'}</summary><ul class='note'>{lines}</ul>"
                   + (f"<a href='{escape(url)}' target='_blank'>Open source</a>" if url else
                      f"<a href='/pdf/{escape(f)}#page={escape(min(c['pages'], key=lambda p: int(p) if p.isdigit() else 0))}' target='_blank'>Open PDF</a>")
                   + f"</details></td>{ytt}</tr>")
    return ("<h3>Step % calculated from salary schedules</h3><p class='note'>Typical step is the median "
            "step-to-step increase across the contract's printed schedule lines; flagged lines are shown but not counted. "
            "Contract amounts were matched to the cited page; rows from a published schedule say so and link to it.</p><table><thead><tr><th>College</th><th>Unit</th>"
            "<th>Typical step</th><th>Range</th><th>Source</th><th>Years to top</th></tr></thead><tbody>" + "".join(out) +
            "</tbody></table><h3>Step language in the contract</h3>")


def one_number(v):
    """A field value that is exactly one plain number ('11', '6%', '$1,450'), else None. Ranges,
    tables and formulas are left out rather than guessed at."""
    text = re.sub(r"\b(article|section|sec\.|§)\s*[\d.]+", "", str(v or ""), flags=re.I)   # references aren't values
    nums = re.findall(r"\d[\d,]*(?:\.\d+)?", text)
    if re.search(r"\bplus\b", text, re.I):   # '9 plus the winter closure' is more than 9
        return None
    return float(nums[0].replace(",", "")) if len(nums) == 1 else None


# Fields worth a median/rank, with the time unit their numbers must be in (None = no unit check).
# Text fields (conditions, names) and mixed-unit fields (accrual_cap) are left out.
RANKED = {"employer_share_pct": None, "monthly_cap": None, "opt_out_amount": None, "pers_pickup_pct": None,
          "match_pct": None, "hours_per_year": "hour", "days_per_year": "day", "holiday_count": None,
          "personal_days": "day", "notice_days": "day", "recall_months": "month", "step_count": None,
          "filing_days": "day", "cycle_years": "year"}
UNITS = ("hour", "day", "week", "month", "term", "quarter", "semester", "year")


def in_unit(v, unit):
    """False when the value names a different time unit ('24 hours per year' in a days field)."""
    if unit is None:
        return True
    words = re.sub(r"\b(per|a|each|every)\s+\w+", "", str(v).lower())
    named = {u for u in UNITS if re.search(rf"\b{u}s?\b", words)}
    return not named or named == {unit}


def metrics(shown, clause):
    """[(label, [(record, number)])] for every countable figure on this tab."""
    out = []
    if clause == "wage_increase":
        years = {}
        for r in shown:
            for y, p in (pct_by_year(r["fields"]) or {}).items():
                years.setdefault(y, []).append((r, p))
        out += [(f"Raise % {fy(y)}", v) for y, v in sorted(years.items())]
    elif clause == "step_schedule":
        out.append(("Approx % per step", [(r, v) for r in shown
                                          if (v := plain_number(r["fields"].get("approx_pct_per_step"), "%")) is not None]))
    elif clause in ("one_time_payment", "longevity"):
        out.append(("Amount ($)", [(r, v) for r in shown if (v := plain_number(r["fields"].get("amount"), "$")) is not None]))
    for k in field_keys(clause):
        if k in RANKED:
            vals = [(r, one_number(r["fields"].get(k))) for r in shown if in_unit(r["fields"].get(k), RANKED[k])]
            out.append((nice(k), [(r, n) for r, n in vals if n is not None]))
    return [(label, vals) for label, vals in out if len(vals) >= 2]


def like_toggle(base, like):
    """Link that switches like-for-like ranking on or off (base ends with 'like=')."""
    on = like != "0"
    return (f"<p class='note'>Like-for-like ranking is <b>{'on' if on else 'off'}</b>: "
            f"{'faculty, academic professionals and classified, full- and part-time, are ranked separately' if on else 'all units are ranked together'}. "
            f"<a href='{base}{'0' if on else '1'}'>Turn {'off' if on else 'on'}</a></p>")


def topic_html(shown, clause, home=None, like=True):
    """Median, range, the home college's rank and gap, and a full ranked list for each countable figure.
    like=True ranks each peer class (faculty, academic professionals, classified; full- or part-time) on its own."""
    home = HOME if home is None else home
    out, lists, series = [], [], []
    for label, vals in metrics(shown, clause):
        if not like:
            series.append((label, vals))
            continue
        by = {}
        for r, n in vals:
            by.setdefault(peer_class(r.get("file", ""), r.get("group", "")), []).append((r, n))
        series += [(f"{label} · {cls}", v) for cls, v in sorted(by.items()) if len(v) >= 2]
    for label, vals in series:
        nums = sorted((n for _, n in vals), reverse=True)
        med = statistics.median(nums)
        rank = lambda n: 1 + sum(x > n for x in nums)
        mine = [(r, n) for r, n in vals if r["college"] == home]
        card = "<br>".join(f"{escape(r['unit'])} ({escape(r['group'])}): <b>{n:g}</b>, rank {rank(n)} "
                           f"of {len(nums)}, {n - med:+g} vs median" for r, n in mine)
        out.append(f"<tr><td>{escape(label)}</td><td><b>{med:g}</b></td><td>{nums[-1]:g} to {nums[0]:g}</td>"
                   f"<td>{len(nums)}</td><td>{card or '–'}</td></tr>")
        items = "".join(
            f"<tr{' class=home' if r['college'] == home else ''}><td>{rank(n)}</td><td>{escape(r['college'])}</td>"
            f"<td>{escape(r['unit'])} <span class='note'>{escape(r['group'])}</span></td><td><b>{n:g}</b></td></tr>"
            for r, n in sorted(vals, key=lambda x: (-x[1], x[0]["college"])))
        lists.append(f"<details class='rl'><summary>Ranked list: {escape(label)}"
                     f"{' (' + escape(home) + ' highlighted)' if mine else ''}</summary><table class='sum'><thead><tr>"
                     f"<th>Rank</th><th>College</th><th>Unit / group</th><th>Value</th></tr></thead>"
                     f"<tbody>{items}</tbody></table></details>")
    if not out:
        return ""
    who = escape(home) if home else "Home college (pick one above)"
    return ("<details open class='panel'><summary><b>Across colleges</b></summary><p class='note'>Only values that are "
            "a single plain number in the field's own unit are counted (e.g. a personal-leave value given in hours is left out "
            "of a days field); tables, ranges, formulas and text fields are shown below but not counted. "
            "Rank: highest = 1; ties share a rank. Each unit or group is ranked separately"
            + (", and only against its own peer class (like-for-like)." if like else "; all classes pooled.") + "</p>"
            "<table class='sum'><thead><tr><th>Figure</th><th>Median</th><th>Range</th><th>Records</th>"
            f"<th>{who}: rank and gap</th></tr></thead><tbody>{''.join(out)}</tbody></table>{''.join(lists)}</details>")


@app.get("/", response_class=HTMLResponse)
def home(clause: str = Query("wage_increase"), payment_type: str = "", kind: str = "",
         c: list[str] = Query(default=[]), home: str = "", like: str = "1"):
    if clause not in CLAUSES:
        raise HTTPException(404, "Unknown clause")
    if payment_type and payment_type not in PAYMENT_TYPE_NOTES:
        raise HTTPException(404, "Unknown payment type")
    rows, colleges, comps = scope(kind, c)
    if home and home != "-" and home not in colleges:
        raise HTTPException(404, "Unknown college")
    mine = "" if home == "-" else (home or HOME)   # "-" = no home college, even when CC_HOME is set
    shown, missing = comparison(rows, clause, payment_type, kind, comps)
    keys = field_keys(clause)
    qs = lambda **kw: urlencode({"clause": clause, "kind": kind, "payment_type": payment_type, "c": comps,
                                 "home": home, "like": like, **kw}, doseq=True)

    nav = "<br>".join(f"<b>{sec}:</b> " + "".join(
        f'<a class="{"on" if x == clause else ""}" href="/?{qs(clause=x, payment_type="")}">'
        f'{escape(BY_KEY[x].label)}</a>' for x in xs) for sec, xs in SECTIONS.items()) + (
        f' <a href="/totalcomp?{urlencode({"kind": kind, "c": comps, "home": home}, doseq=True)}">Total compensation</a>'
        f' <a href="/analyze">Proposal analyzer</a> · <a href="/census">Employee census</a>')
    toggle = "".join(f'<a class="{"on" if k == kind else ""}" href="/?{qs(kind=k)}">{v}</a>' for k, v in KINDS.items())
    boxes = "".join(f'<label class="cb"><input type="checkbox" name="c" value="{escape(x)}"'
                    f'{" checked" if x in comps else ""}> {escape(x)}</label>' for x in colleges)
    homes = "".join(f'<option value="{escape(x)}"{" selected" if x == mine else ""}>{escape(x)}</option>' for x in colleges)
    keep = "".join(f'<input type="hidden" name="c" value="{escape(x)}">' for x in comps)
    home_form = (f'<form class="bar"><input type="hidden" name="clause" value="{clause}"><input type="hidden" name="kind" '
                 f'value="{escape(kind)}">{keep}<label><b>Home college</b> <select name="home" onchange="this.form.submit()">'
                 f'<option value="-">(none)</option>{homes}</select></label></form>')
    picker = home_form + (f'<details class="panel"><summary><b>Comparators</b> ({len(comps) or "all"} selected)</summary>'
              f'<form><input type="hidden" name="clause" value="{clause}"><input type="hidden" name="kind" '
              f'value="{escape(kind)}"><input type="hidden" name="home" value="{escape(home)}"><div class="grid">{boxes}</div><button class="btn">Apply</button> '
              f'<a href="/?{qs(c=[])}">Clear (all colleges)</a></form></details>')
    bar = f'<a class="btn" href="/export.docx?{qs()}">Export to Word</a>'
    if clause == "one_time_payment":
        opts = "".join(f'<option value="{t}"{" selected" if t == payment_type else ""}>{nice(t)}</option>'
                       for t in PAYMENT_TYPE_NOTES)
        hidden = "".join(f'<input type="hidden" name="c" value="{escape(x)}">' for x in comps)
        bar = (f'<form><input type="hidden" name="clause" value="{clause}"><input type="hidden" name="kind" '
               f'value="{escape(kind)}">{hidden}<label>Payment type <select name="payment_type" '
               f'onchange="this.form.submit()"><option value="">All</option>{opts}</select></label></form>') + bar

    head = "".join(f"<th>{nice(k)}</th>" for k in keys)
    if clause == "one_time_payment":
        head = "<th>Payment type</th>" + head
    body_rows = []
    for r in shown:
        cells = "".join(f"<td>{escape(show(r['fields'].get(k)))}</td>" for k in keys)
        if clause == "one_time_payment":
            cells = (f'<td><span class="tag">{escape(nice(r["payment_type"] or "other"))}</span>'
                     f'<div class="note">{escape(r["payment_type_note"])}</div></td>') + cells
        cls = {"ok": "ok", "claude_accepted": "cl", "sourced": "src"}.get(r["final"], "acc")
        pdf = (escape(r["source_url"]) if r.get("source_url")
               else f'/pdf/{escape(r["file"])}#page={escape(r["pdf_page"])}')
        body_rows.append(
            f'<tr><td class="c">{escape(r["college"])}</td><td>{escape(r["unit"])}'
            f'<div class="note">{escape(r["group"])}</div></td>{cells}'
            f'<td><details><summary>{escape(source_text(r))}</summary><blockquote>{escape(r["quote"])}</blockquote>'
            f'<a href="{pdf}" target="_blank">{"Open source" if r.get("source_url") else "Open PDF at this page"}</a></details>'
            f'<div class="note {cls}">{escape(status_text(r))}</div></td></tr>')
    table = (f"<table><thead><tr><th>College</th><th>Unit / group</th>{head}<th>Source</th></tr></thead>"
             f"<tbody>{''.join(body_rows)}</tbody></table>")
    if clause == "step_schedule":
        table = schedules_html(rows, kind, comps) + table
    gaps = "".join(f"<li>{escape(' · '.join(contract_label(f)))}</li>" for f in missing)
    gaps_html = (f"<h3>No verified record for this clause ({len(missing)})</h3><p class='note'>Not found in the "
                 f"contract, rejected on review, or not yet checked. Nothing is guessed.</p><ul>{gaps}</ul>"
                 if missing else "")
    # the home college is always ranked, even when it isn't one of the picked comparators
    ranked = shown if not comps or mine in comps else comparison(rows, clause, payment_type, kind, comps + (mine,))[0]
    panel = ((summary_html(averages(rows, kind, comps), kind, comps) if clause in SECTIONS["Wages"] else "")
             + like_toggle(f"/?{qs(like='')}", like)
             + topic_html(ranked, clause, mine, like != "0"))
    return page(BY_KEY[clause].label,
                f"<nav class='toggle'>{toggle}</nav>{picker}{panel}"
                f"<nav>{nav}</nav><div class='bar'>{bar}<span class='note'>{len(shown)} records</span></div>"
                f"{table}{gaps_html}")


MAIN_GROUP_SKIP = ("part-time", "part time", "adjunct", "retire", "laid off", "job share", "less th", "hire", "district-funded",
                   "ten 10", "twenty", "additional")


def main_record(rows, f, clause):
    """The contract's record for its main (full-time) group, or None."""
    rs = [r for r in rows if r["file"] == f and r["clause"] == clause and r["final"] in SHOWN]
    rs = [r for r in rs if not any(w in r["group"].lower() for w in MAIN_GROUP_SKIP)]
    from contractcomps.refemp import TARGET_FY
    plan = lambda r: int(r["plan_year"][:4]) if (r.get("plan_year") or "")[:4].isdigit() else None
    rs = [r for r in rs if (plan(r) or 0) <= TARGET_FY]   # a future plan year doesn't apply yet
    # a dated family-tier record (the latest plan year, history kept) beats an older contract figure
    rs.sort(key=lambda r: (not (r["final"] == "sourced" and "family" in str(r["fields"].get("tier", "")).lower()), -(plan(r) or 0)))
    return rs[0] if rs else None


def premiums(path=HERE / "premiums.csv"):
    """Entered family premiums ($/month) for contracts that set a % share: {file: (monthly, source)}."""
    if not Path(path).exists():
        return {}
    return {r["file"]: (float(r["family_monthly"]), r["source"]) for r in csv.DictReader(open(path, encoding="utf-8-sig"))}


def ranked_groups(lines):
    """A contract's separately ranked groups (schedule_fixes ranked_as); [None] = one line for the contract."""
    return sorted({l["ranked_as"] for l in lines if l.get("ranked_as")}) or [None]


def reference_employee(rows, f, sched, prem=None, group=None):
    """Total compensation of the reference employee (median step, family health tier) under one contract.
    When the contract has ranked groups, only the given group's schedule lines count."""
    from contractcomps import costing, refemp
    lines = sched.get(f, {}).get("lines", [])
    if any(l.get("ranked_as") for l in lines):
        lines = [l for l in lines if l.get("ranked_as") == group]
    pts, s_how = refemp.schedule_points(lines)
    salary = pts["median"] if pts else None
    terms, notes = {}, [f"Salary: median step, {s_how}" if pts else f"Salary: {s_how}"]
    years = {"pay_year": pts["year"] if pts else None, "health_year": None}
    h = main_record(rows, f, "health_insurance")
    if h:
        m, how = refemp.family_monthly(h["fields"])
        published = h["final"] == "sourced" and h.get("source_url")
        plan = (h.get("plan_year") or "")[:4]
        hy = int(plan) if plan.isdigit() else refemp.latest_year(h.get("quote", ""), m)
        if plan.isdigit():
            years["health_year"] = hy
            how += f" (plan year {refemp.fy_label(hy)})"
        if h["final"] == "sourced" and not published:   # contract figure added from a page check, not a published rate
            how = how.replace("(published rate)", f"(contract, PDF page {h.get('pdf_page') or '?'}, added from a page check)")
        if m is not None and hy is not None and hy < refemp.TARGET_FY - 2:
            m, how = None, f"{how}, but dated {hy} in the contract: too old to compare"
        elif m is not None and hy and not plan.isdigit():
            how += f" (the quote names years up to {hy}; plan year not recorded)"   # a year range's end year, so not the plan year itself
        if m is not None:
            terms["health_monthly"] = {"family": m}
        elif (share := refemp.family_share(h["fields"])) is not None:
            p = (prem or {}).get(f)
            if p:
                terms.update(health_pct=share, premium_monthly={"family": p[0]})
                how = f"college pays {share:.0%} of a ${p[0]:,.2f}/month family premium (entered: {p[1]})"
            else:
                how = f"college pays {share:.0%} of the family premium; premium amount not in the contract (add it to premiums.csv)"
        notes.append(f"Health: {how}")
    else:
        notes.append("Health: no shown record for the main group")
    r = main_record(rows, f, "retirement")
    pk, how = refemp.pickup(r["fields"]) if r else (None, "no shown record")
    if pk is not None:
        terms["pers_pickup_pct"] = pk
    notes.append(f"PERS pickup: {how}")
    if salary is None:
        return None, notes
    c = costing.cost_employee({"salary": salary, "fte": 1, "health_tier": "family", "pers_tier": "any"}, terms, {})
    c["missing"] = [m for m in c["missing"] if m != "pers_employer"]   # employer PERS rates are not contract terms
    c.update(years, points=pts)
    return c, notes


def ranking(rows, kind, comps, mine, like=True):
    """Total-comp lines: (ranked best first, incomplete, no schedule, ranked totals, median).
    Each line is (file, cost, notes, unit); a ranked cost also carries peer_class, rank and median (within its
    peer class when like=True). The home college is always included."""
    sched, prem = load_schedules(), premiums()
    files = sorted({r["file"] for r in rows if in_scope(r, kind, comps) or (mine and r["college"] == mine and in_scope(r, kind))})
    done, gaps = [], []
    for f in files:
        for g in ranked_groups(sched.get(f, {}).get("lines", [])):
            cost, notes = reference_employee(rows, f, sched, prem, g)
            unit = contract_label(f)[1] + (f" ({g})" if g else "")
            (done if cost else gaps).append((f, cost, notes, unit))
    partial = [x for x in done if x[1]["missing"]]
    done = [x for x in done if not x[1]["missing"]]
    for f, cst, notes, unit in done:
        cst["peer_class"] = peer_class(f, unit.rpartition("(")[2]) if like else "All units"
    for cls in {x[1]["peer_class"] for x in done}:
        ts = [x[1]["total"] for x in done if x[1]["peer_class"] == cls]
        for x in done:
            if x[1]["peer_class"] == cls:
                x[1].update(rank=1 + sum(t > x[1]["total"] for t in ts), median=statistics.median(ts), of=len(ts))
    done.sort(key=lambda x: (x[1]["peer_class"], -x[1]["total"]))
    totals = [x[1]["total"] for x in done]
    return done, partial, gaps, totals, statistics.median(totals) if totals else 0


@app.get("/totalcomp", response_class=HTMLResponse)
def totalcomp(kind: str = "", c: list[str] = Query(default=[]), home: str = "", like: str = "1", step: int = 0):
    rows, colleges, comps = scope(kind, c)
    if home and home != "-" and home not in colleges:
        raise HTTPException(404, "Unknown college")
    mine = "" if home == "-" else (home or HOME)
    step = max(0, min(step, 60))
    done, partial, gaps, totals, med = ranking(rows, kind, comps, mine, like != "0")
    money_ = lambda v: f"${v:,.0f}" if v is not None else "–"
    fyl = lambda y: refemp.fy_label(y) if y else "?"
    how = lambda notes: ("<details><summary>How</summary><ul class='note'>"
                         + "".join(f"<li>{escape(n)}</li>" for n in notes) + "</ul></details>")

    def years(cst):
        p, h = cst.get("pay_year"), cst.get("health_year")
        warn = " ⚠ years differ" if p and h and abs(p - h) >= 2 else ""
        return f"pay {fyl(p)}<br>health {fyl(h) if h else 'not recorded'}{warn}"

    head = lambda cls: (f"<tr class='cls'><th colspan='10'>{escape(cls)}</th></tr>")
    body, last = [], None
    for f, cst, notes, unit in done:
        if cst["peer_class"] != last:
            body.append(head(cst["peer_class"]))
            last = cst["peer_class"]
        body.append(
            f"<tr{' class=home' if contract_label(f)[0] == mine else ''}><td>{cst['rank']} of {cst['of']}</td>"
            f"<td class='c'>{escape(contract_label(f)[0])}</td><td>{escape(unit)}</td>"
            f"<td>{money_(cst['salary'])}</td><td>{money_(cst['health'])}</td><td>{money_(cst['pers_pickup'])}</td>"
            f"<td><b>{money_(cst['total'])}</b></td><td>{cst['total'] - cst['median']:+,.0f}</td>"
            f"<td class='note'>{years(cst)}</td><td>{how(notes)}</td></tr>")
    # entry / chosen step / median / top, ranked within the same peer class
    pts = [(f, unit, cst) for f, cst, _, unit in done + partial if cst.get("points")]
    cols = ["entry"] + (["step"] if step else []) + ["median", "top"]
    names = {"entry": "Entry", "step": f"Step {step}", "median": "Median step", "top": "Top step"}
    by = {}
    for f, unit, cst in pts:
        by.setdefault(peer_class(f, unit.rpartition("(")[2]) if like != "0" else "All units", []).append((f, unit, cst))
    sched_rows = []
    for cls, items in sorted(by.items()):
        sched_rows.append(f"<tr class='cls'><th colspan='{3 + len(cols)}'>{escape(cls)}</th></tr>")
        for f, unit, cst in sorted(items, key=lambda x: -(x[2]["points"]["top"] or x[2]["points"]["median"])):
            cells = []
            for k in cols:
                v = cst["points"][k]
                vs = [i[2]["points"][k] for i in items if i[2]["points"][k] is not None]
                cells.append(f"<td>{money_(v)}" + (f" <span class='note'>({1 + sum(x > v for x in vs)} of {len(vs)})</span>" if v is not None else "") + "</td>")
            sched_rows.append(f"<tr{' class=home' if contract_label(f)[0] == mine else ''}><td class='c'>{escape(contract_label(f)[0])}</td>"
                              f"<td>{escape(unit)}</td><td>{fyl(cst['points']['year'])}</td>{''.join(cells)}</tr>")
    part_list = "".join(f"<tr{' class=home' if contract_label(f)[0] == mine else ''}><td class='c'>{escape(contract_label(f)[0])}</td>"
                        f"<td>{escape(unit)}</td><td>{escape(', '.join(nice(m) for m in cst['missing']))}</td>"
                        f"<td>{how(notes)}</td></tr>" for f, cst, notes, unit in partial)
    gap_list = "".join(f"<li>{escape(contract_label(f)[0] + ' · ' + unit)}: {escape(notes[0])}</li>" for f, _, notes, unit in gaps)
    q = lambda **kw: urlencode({"kind": kind, "c": comps, "home": home, "like": like, "step": step or "", **kw}, doseq=True)
    toggle = "".join(f'<a class="{"on" if k == kind else ""}" href="/totalcomp?{q(kind=k)}">{v}</a>' for k, v in KINDS.items())
    keep = "".join(f'<input type="hidden" name="{k}" value="{escape(str(v))}">' for k, v in
                   [("kind", kind), ("home", home), ("like", like)] + [("c", x) for x in comps])
    step_form = (f"<form class='bar'>{keep}<label>Also show step <input type='number' name='step' min='1' max='60' "
                 f"value='{step or ''}' style='width:4em'></label> <button class='btn'>Show</button></form>")
    return page("Total compensation", f"""<nav class='toggle'>{toggle}</nav><p><a href="/?{urlencode({"kind": kind, "c": comps, "home": home}, doseq=True)}">Back to comparisons</a></p>
{like_toggle(f"/totalcomp?{q(like='')}", like)}
<div class='panel'><h2>Total compensation: reference employee</h2><p class='note'>One full-time employee at the median step of each
contract's salary schedule, with family health coverage. Total = salary + the college's family health contribution (12 months) +
PERS pickup. Employer PERS rates, payroll taxes and paid time off are left out: they are not contract terms. Pay comes from
each contract's latest schedule year up to {refemp.fy_label(refemp.TARGET_FY)}; health comes from the latest dated plan year
recorded for it. The Years column shows both, and flags a gap of two years or more. Contracts missing a piece are listed below,
not ranked. Rank: highest = 1, within each peer class when like-for-like is on.</p>
<table><thead><tr><th>Rank</th><th>College</th><th>Contract</th><th>Salary (median step)</th><th>Family health</th><th>PERS pickup</th>
<th>Total</th><th>vs class median</th><th>Years</th><th>Source</th></tr></thead><tbody>{''.join(body)}</tbody></table>
<h3>Salary schedule: entry, median and top</h3><p class='note'>From each contract's latest schedule year: the value at each point on
every annual schedule line, then the median across lines (the middle level of a grid). Rank in brackets, within the class.</p>
{step_form}<table><thead><tr><th>College</th><th>Contract</th><th>Year</th>{''.join(f"<th>{names[k]}</th>" for k in cols)}</tr></thead>
<tbody>{''.join(sched_rows)}</tbody></table>
<h3>Incomplete: not ranked ({len(partial)})</h3><p class='note'>A piece of the total could not be read from the contract,
so these are left out of the rank and the median rather than shown low.</p><table><thead><tr><th>College</th><th>Contract</th>
<th>Missing</th><th>Source</th></tr></thead><tbody>{part_list}</tbody></table>
<h3>No annual salary schedule ({len(gaps)})</h3><ul class='note'>{gap_list}</ul></div>""")


@app.get("/pdf/{name}")
def pdf(name: str):
    known = {r["file"] for r in load()}
    path = HERE / "pdfs" / name
    if name not in known or not path.is_file():  # only files the data names, never arbitrary paths
        raise HTTPException(404, "Not found")
    return FileResponse(path, media_type="application/pdf")


@app.get("/export.docx")
def export(clause: str = Query("wage_increase"), payment_type: str = "", kind: str = "",
           c: list[str] = Query(default=[])):
    if clause not in CLAUSES:
        raise HTTPException(404, "Unknown clause")
    from docx import Document
    rows, _, comps = scope(kind, c)
    shown, missing = comparison(rows, clause, payment_type, kind, comps)
    a = averages(rows, kind, comps)
    doc = Document()
    title = BY_KEY[clause].label + (f": {nice(payment_type)}" if payment_type else "")
    doc.add_heading(title, 1)
    doc.add_paragraph(library_note() + ".")
    doc.add_paragraph(f"{KINDS[kind]} · comparators: {', '.join(comps) or 'all colleges'} · {a['contracts']} contracts. "
                      "Each entry gives the contract quote and its PDF and printed page. Machine-checked means two runs agree and the quote "
                      "is on the cited page and its numbers match.")
    doc.add_heading("Comparator averages", 2)
    doc.add_paragraph("Averages count each record once and use only plain fixed figures; CPI-linked, "
                      "formula and flat-dollar terms are not averaged.")
    for y, v in a["wages"].items():
        doc.add_paragraph(f"Wage increase {fy(y)}: average {v['avg']:.2f}% ({v['n']} records, "
                          f"{v['min']:g}% to {v['max']:g}%)", style="List Bullet")
    if a["wages_skipped"]:
        doc.add_paragraph("Wage terms not averaged: " + "; ".join(
            f"{r['college']} {r['unit']} ({r['group']}): {show(r['fields'].get('amount'))}" for r in a["wages_skipped"]))
    sp, sc = a["step_pct"], a["step_calc"]
    if sc:
        doc.add_paragraph(f"Typical step calculated from salary schedules: average {sc['avg']:.2f}% across "
                          f"{sc['n']} contracts ({sc['min']:.2f}% to {sc['max']:.2f}%)", style="List Bullet")
    doc.add_paragraph(f"Step increases: {a['step_contracts']} of {a['contracts']} contracts"
                      + (f"; average stated step {sp['avg']:.2f}% ({sp['n']} records)" if sp else ""), style="List Bullet")
    for t, v in a["lumps"].items():
        d = v["dollars"]
        doc.add_paragraph(f"{nice(t)}: {v['contracts']} contracts, {v['records']} records"
                          + (f"; average flat amount {money(d['avg'])} ({d['n']} records)" if d else ""), style="List Bullet")
    doc.add_paragraph(f"Reopeners: {a['reopener_contracts']} of {a['contracts']} contracts", style="List Bullet")
    for r in shown:
        doc.add_heading(f"{r['college']}, {r['unit']} ({r['group']})", 2)
        if clause == "one_time_payment":
            p = doc.add_paragraph()
            p.add_run(f"Payment type: {nice(r['payment_type'] or 'other')}. ").bold = True
            p.add_run(r["payment_type_note"])
        for k in field_keys(clause):
            doc.add_paragraph(f"{nice(k)}: {show(r['fields'].get(k))}", style="List Bullet")
        doc.add_paragraph(f"Source: {source_text(r)}. {status_text(r)}.")
        doc.add_paragraph(r["quote"], style="Intense Quote")
    if missing:
        doc.add_heading("No verified record", 2)
        for f in missing:
            doc.add_paragraph(" · ".join(contract_label(f)), style="List Bullet")
    buf = io.BytesIO(); doc.save(buf)
    return Response(buf.getvalue(),
                    media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f'attachment; filename="ContractComps_{clause}.docx"'})


# ---------- proposal analyzer ----------
# The proposal and cost-out are the user's bargaining data: uploads are held in memory (never spooled to disk,
# never saved) and reports live in this process only, so a restart clears them.
import analyzer
from functools import lru_cache
from starlette.formparsers import MultiPartParser

MultiPartParser.spool_max_size = analyzer.MAX_UPLOAD
REPORTS = {}          # token -> report; shortcut: in-process only, last 20 kept; fine for one pilot user
COST_CLAUSES = {"wage_increase", "step_schedule", "health_insurance", "retirement"}
LLM = None            # tests put a stub here; None = the Anthropic API (paid)


@lru_cache(maxsize=8)
def contract_pages(file):
    from contractcomps.pdftext import read_pages
    return read_pages(HERE / "pdfs" / file)


def contracts_here(rows):
    return sorted({r["file"] for r in rows if (HERE / "pdfs" / r["file"]).is_file()})


def workload_results(terms, path=HERE / "phase3_results.csv"):
    if not Path(path).exists():
        return []
    return [r for r in csv.DictReader(open(path, encoding="utf-8-sig")) if r["term"] in terms and r["found"] == "True"]


def proposal_comparisons(rep, rows, kind, mine):
    """Comparison blocks for the report: shown records per clause type, wage averages,
    workload terms (Phase 3) and the total-comp rank. Every row has a cite."""
    blocks = []
    rec = lambda r: {"cells": [r["college"], f"{r['unit']} ({r['group']})"], "quote": r["quote"],
                     "href": r.get("source_url") or f"/pdf/{r['file']}#page={r['pdf_page']}",
                     "cite": f"{r['college']} {r['unit']}: {source_text(r)}. {status_text(r)}"}
    if set(rep["clauses"]) & set(SECTIONS["Wages"]):
        a = averages(rows, kind)
        mine_pct = sorted({n for x in rep["numbers"] for n in x["numbers"] if n < 20})
        blocks.append({"title": "Wage increase averages", "headers": ["Fiscal year", "Average", "Range", "Records"],
                       "note": "Figures in the proposal (%): " + (", ".join(f"{n:g}" for n in mine_pct) or "none")
                               + ". Averages use plain fixed raises only; CPI-linked and formula raises are not averaged.",
                       "rows": [{"cells": [fy(y), f"{v['avg']:.2f}%", f"{v['min']:g}% to {v['max']:g}%", v["n"]],
                                 "cite": f"Average of {v['n']} shown wage-increase records ({KINDS[kind]}); each record's PDF page "
                                         "is on the Wage increase screen"} for y, v in a["wages"].items()]})
    for t in rep["terms"]:
        from contractcomps.workload import TERMS
        out = [{"cells": [contract_label(r["contract"])[0], contract_label(r["contract"])[1], r["quote"]],
                "href": f"/pdf/{r['contract']}#page={r['pdf_page']}", "quote": "",
                "cite": f"{' '.join(contract_label(r['contract']))}: PDF page {r['pdf_page']}, printed page {r['printed_page'] or 'none'}"
                        " (Phase 3 search, spot-checked 20/20 Dec 6)"} for r in workload_results([t])]
        blocks.append({"title": TERMS[t][0], "headers": ["College", "Contract", "Language"], "rows": out,
                       "note": "" if out else "phase3_results.csv is missing or has no found rows for this term."})
    if set(rep["clauses"]) & COST_CLAUSES:
        done, _, _, totals, med = ranking(rows, kind, (), mine)
        blocks.append({"title": "Total compensation rank (reference employee)", "headers": ["Rank", "College", "Contract", "Total", "vs median"],
                       "note": ("Median step salary + family health + PERS pickup, ranked within each peer class (faculty, academic "
                                "professionals, classified). Details on the Total compensation screen."
                                if done else "No ranked lines: the salary schedule files (step_schedules_v2.csv) are not on this computer."),
                       "rows": [{"cells": [f"{c['rank']} of {c['of']} ({c['peer_class']})", contract_label(f)[0], unit, f"${c['total']:,.0f}",
                                           f"{c['total'] - c['median']:+,.0f}"], "home": contract_label(f)[0] == mine,
                                 "cite": f"{' '.join(contract_label(f))}: " + "; ".join(notes)} for f, c, notes, unit in done]})
    for clause in rep["clauses"]:
        if clause not in CLAUSES:
            continue
        shown, missing = comparison(rows, clause, kind=kind)
        keys = field_keys(clause)
        out = []
        for r in shown:
            x = rec(r)
            x["cells"] += [show(r["fields"].get(k)) for k in keys]
            x["home"] = r["college"] == mine
            out.append(x)
        blocks.append({"title": BY_KEY[clause].label, "headers": ["College", "Unit / group"] + [nice(k) for k in keys],
                       "rows": out, "note": f"{len(shown)} shown records ({KINDS[kind]}); {len(missing)} contracts have none."})
    return blocks


def _report(token):
    rep = REPORTS.get(token)
    if not rep:
        raise HTTPException(404, "Report not found (reports are kept in memory only; the app may have restarted)")
    return rep


async def _upload(form, key):
    f = form.get(key)
    if not f or isinstance(f, str) or not f.filename:
        return None
    data = await f.read()
    if len(data) > analyzer.MAX_UPLOAD:
        raise HTTPException(413, "File too large")
    return f.filename, data


@app.get("/analyze", response_class=HTMLResponse)
def analyze_form(error: str = ""):
    rows = load()
    opts = "".join(f'<option value="{escape(f)}">{escape(" · ".join(contract_label(f)))}</option>'
                   for f in contracts_here(rows))
    homes = "".join(f'<option{" selected" if x == HOME else ""}>{escape(x)}</option>' for x in sorted({r["college"] for r in rows}))
    err = f"<p class='panel' style='color:#a11'>{escape(error)}</p>" if error else ""
    return page("Proposal analyzer", f"""<p><a href="/">Back to comparisons</a></p>{err}
<form class='panel' method='post' action='/analyze' enctype='multipart/form-data'>
<h2>Proposal analyzer</h2><p class='note'>Drop in one proposal and get one report: what changed, what it costs, how it compares,
risk flags and (on request) counter drafts. Files are read in memory only: nothing is saved to this computer or the repository,
and a restart clears reports. Upload them, or paste their text.</p>
<h3>1. The proposal</h3><p><input type='file' name='proposal' accept='.docx,.pdf,.txt'> or paste: <input name='proposal_name'
placeholder='file name, e.g. 2026.03.02 - Art 12 Salary - Union Proposal' size='60'></p>
<textarea name='proposal_text' rows='6' style='width:100%'></textarea>
<h3>2. What to compare it with (optional)</h3>
<p>Prior version: <input type='file' name='prior' accept='.docx,.pdf,.txt'> or paste: <input name='prior_name' placeholder='its file name' size='50'></p>
<textarea name='prior_text' rows='3' style='width:100%'></textarea>
<p>Current contract <select name='contract'><option value=''>(none)</option>{opts}</select> article number <input name='article' size='4'></p>
<p>Other file names in the series, one per line (for the article history):</p><textarea name='series' rows='3' style='width:100%'></textarea>
<h3>3. Costing (optional)</h3><p>Cost-out (.xlsx: columns Item, Type, Cost, FTE, Reference, Notes, Previous cost)
<input type='file' name='workbook' accept='.xlsx'> sheet <input name='sheet' placeholder='blank = sheet with the article number'></p>
<h3>4. Comparators</h3><p><select name='kind'><option value='faculty'>Faculty</option><option value='classified'>Classified</option>
<option value=''>All units</option></select> Home college <select name='home'>{homes}</select></p>
<button class='btn'>Analyze</button></form>""")


@app.post("/analyze")
async def analyze(request: Request):
    form = await request.form(max_part_size=analyzer.MAX_UPLOAD)
    g = lambda k: (form.get(k) or "").strip() if isinstance(form.get(k) or "", str) else ""
    rows = load()
    kind, home = g("kind"), g("home")
    if kind not in KINDS or home not in {r["college"] for r in rows}:
        raise HTTPException(404, "Unknown employee type or college")
    try:
        up = await _upload(form, "proposal")
        if up:
            name, pages = up[0], analyzer.read_upload(*up)
        elif g("proposal_text"):
            name, pages = g("proposal_name") or "Pasted proposal", [{"page": None, "text": g("proposal_text")}]
        else:
            raise ValueError("Upload the proposal or paste its text")
        priors = []
        up = await _upload(form, "prior")
        if up:
            priors.append((up[0], analyzer.read_upload(*up)))
        elif g("prior_text"):
            priors.append((g("prior_name") or "Pasted prior version", [{"page": None, "text": g("prior_text")}]))
        contract = None
        if g("contract"):
            if g("contract") not in contracts_here(rows) or not g("article").isdigit():
                raise ValueError("Pick a contract and give the article number")
            got = analyzer.article_text(contract_pages(g("contract")), int(g("article")))
            if not got:
                raise ValueError(f"Article {g('article')} was not found in that contract")
            contract = (" ".join(contract_label(g("contract"))), *got)
        cost = None
        wb = await _upload(form, "workbook")
        if wb:
            cost = analyzer.costing(wb[1], g("sheet"), g("article") or name)
        rep = analyzer.build(name, pages, priors, contract, g("series").splitlines(), cost)
    except ValueError as e:
        return analyze_form(str(e))
    except ImportError as e:   # the PC may lack openpyxl
        return analyze_form(f"Missing package on this computer: {e.name}. Install it with pip.")
    rep.update(kind=kind, home=home, article=(f"Article {g('article')}" if g("article") else name))
    rep["comparisons"] = proposal_comparisons(rep, rows, kind, home)
    token = secrets.token_urlsafe(12)
    rep["library"] = library_note()
    REPORTS[token] = rep
    while len(REPORTS) > 20:
        REPORTS.pop(next(iter(REPORTS)))
    return RedirectResponse(f"/analyze/{token}", status_code=303)


def _redline_html(ops):
    tag = {"delete": "del", "insert": "ins"}
    return "".join(f"<{tag[o]}>{escape(' '.join(w))}</{tag[o]}> " if o in tag else escape(" ".join(w)) + " " for o, w in ops)


def _rows_html(headers, rows):
    body = "".join(
        f"<tr{' class=home' if r.get('home') else ''}>" + "".join(f"<td>{escape(str(v))}</td>" for v in r["cells"])
        + f"<td><details><summary>{escape(r['cite'].split('. ')[0])}</summary>"
        + (f"<blockquote>{escape(r['quote'])}</blockquote>" if r.get("quote") else "")
        + (f"<p class='note'>{escape(r['cite'])}</p>" if ". " in r["cite"] else "")
        + (f"<a href='{escape(r['href'])}' target='_blank'>Open source</a>" if r.get("href") else "") + "</details></td></tr>"
        for r in rows)
    return (f"<table><thead><tr>{''.join(f'<th>{escape(h)}</th>' for h in headers)}<th>Source</th></tr></thead>"
            f"<tbody>{body}</tbody></table>")


@app.get("/analyze/{token}", response_class=HTMLResponse)
def analyze_report(token: str, request: Request):
    from contractcomps.drafting import LABEL
    from contractcomps.workload import TERMS
    rep = _report(token)
    hist = _rows_html(["Date", "Status", "Title"], [{"cells": [h["Date"], h["Status"], h["Title"]],
                      "cite": "From the file names of the proposal series"} for h in rep["history"]]) if rep["history"] else ""
    reds = "".join(f"<h3>Against {escape(r['against'])}</h3><p class='note'>{r['added']} words added, {r['deleted']} deleted, "
                   f"similarity {r['similarity']:.0%}</p><div class='panel rl'>{_redline_html(r['ops'])}</div>" for r in rep["redlines"])
    changed = hist + (reds or "<p>No prior version or contract article was given.</p>")
    c = rep["cost"]
    if c and c.get("items"):
        t = c["totals"]
        cost = (f"<p>Sheet <b>{escape(c['sheet'])}</b>: estimated cost <b>${t['cost']:,.0f}</b> (ongoing ${t['ongoing']:,.0f}, "
                f"one-time ${t['one_time']:,.0f}), FTE {t['fte']:g}"
                + (f"; {escape(str(t['previous_label']))} ${t['previous']:,.0f}, change <b>{t['change']:+,.0f}</b>" if "previous" in t else "")
                + "</p>" + _rows_html(["Item", "Type", "Cost", "FTE", "Previous"], [
                    {"cells": [i["item"], i["type"], f"${i['cost']:,.0f}" if i["cost"] is not None else "—", i["fte"] or "—",
                               f"${i['previous']:,.0f}" if i["previous"] is not None else "—"],
                     "cite": f"Cost-out, sheet '{c['sheet']}', item '{i['item']}'" + (f", reference {i['ref']}" if i["ref"] else "")}
                    for i in c["items"]]))
    else:
        cost = f"<p>{escape((c or {}).get('error') or 'No costing workbook was given.')}</p>"
    cost += census_section(token, rep, request)
    if rep["numbers"]:
        cost += "<h3>Figures in the proposal</h3>" + _rows_html(["Figures", "Sentence"], [
            {"cells": [", ".join(f"{n:g}" for n in x["numbers"]), x["sentence"]], "cite": x["cite"]} for x in rep["numbers"]])
    comp = "".join(f"<h3>{escape(b['title'])}</h3>" + (f"<p class='note'>{escape(b['note'])}</p>" if b.get("note") else "")
                   + (_rows_html(b["headers"], b["rows"]) if b["rows"] else "") for b in rep["comparisons"]) \
        or "<p>No clause type or workload term was recognized in the proposal.</p>"
    risks = _rows_html(["Severity", "Rule", "Proposal sentence", "Why it matters", "Sample alternative"], [
        {"cells": [f["severity"], f["rule"].replace("_", " "), f["sentence"], f["why"] + (f" Basis: {f['basis']}" if f.get("basis") else ""), f["suggested_alternative"]], "cite": f["cite"]}
        for f in rep["risks"]]) if rep["risks"] else "<p>No risk rule matched.</p>"
    cn = rep["counters"]
    if cn and cn.get("options"):
        counters = f"<p><b>{escape(LABEL)}</b></p>" + "".join(
            f"<div class='panel'><h3>Option {k}: {escape(o.get('title', ''))}</h3><blockquote>{escape(o.get('language', ''))}</blockquote>"
            f"<p>Why: {escape(o.get('rationale', ''))}</p><p class='note'>Citations: {escape(o['status'])}</p><ul class='note'>"
            + "".join(f"<li>{escape(str(ch.get('contract')))}, PDF page {escape(str(ch.get('pdf_page')))} ({escape(ch['status'])}): "
                      f"\"{escape(str(ch.get('quote')))}\"</li>" for ch in o["checks"]) + "</ul></div>"
            for k, o in enumerate(cn["options"], 1))
    else:
        terms = ",".join(rep["terms"] + [x for x in rep["clauses"] if x in SECTIONS["Wages"]])
        counters = ((f"<p style='color:#a11'>{escape(cn['error'])}</p>" if cn and cn.get("error") else "")
                    + f"""<form method='post' action='/analyze/{token}/counters'><p class='note'>Drafts 2-3 counter options from the
comparable contract language and checks every borrowed quote against its page. <b>This makes one paid model call.</b></p>
<p>Article <input name='article' value='{escape(rep['article'])}' size='40'> terms <input name='terms' value='{escape(terms)}' size='50'></p>
<p class='note'>Terms: {escape(', '.join(list(TERMS) + SECTIONS['Wages']))}</p>
<label><input type='checkbox' name='confirm' value='yes'> I approve one paid model call for this proposal</label>
<button class='btn'>Draft counters</button>
<button class='btn' name='mode' value='prompt'>No API key? Get a prompt for your own chatbot (free)</button></form>""")
        if cn and cn.get("prompt"):
            counters += f"""<div class='panel'><h3>Paste this into your chatbot</h3><p class='note'>Copy the whole prompt into
ChatGPT, Claude, Gemini or another chatbot your college allows, then paste its whole reply below. ContractComps checks every
borrowed quote against its contract page, the same as a paid call. The prompt includes the proposal text, so use a chatbot
your college has approved for bargaining material.</p>
<textarea id='chatprompt' rows='8' style='width:100%' readonly>{escape(cn['prompt'])}</textarea>
<button class='btn' type='button' onclick="navigator.clipboard.writeText(document.getElementById('chatprompt').value)">Copy prompt</button>
<form method='post' action='/analyze/{token}/counters/paste'><textarea name='reply' rows='8' style='width:100%'
placeholder="Paste the chatbot's reply here"></textarea><button class='btn'>Check the reply</button></form></div>"""
    return page(f"Analysis: {rep['name']}", f"""<p><a href="/analyze">New analysis</a> · <a href="/">Comparisons</a></p>
<div class='bar'><h2 style='margin:0'>{escape(rep['name'])}</h2><a class='btn' href='/analyze/{token}/report.docx'>Export to Word</a></div>
<p class='note'>Recognized: {escape(', '.join([BY_KEY[x].label for x in rep['clauses'] if x in BY_KEY] + rep['terms']) or 'nothing')}.
Comparators: {escape(KINDS[rep['kind']])}; home college {escape(rep['home'])} highlighted.</p>
<details open class='panel'><summary><b>1. What changed</b></summary>{changed}</details>
<details open class='panel' id='cost'><summary><b>2. What it costs</b></summary>{cost}</details>
<details open class='panel'><summary><b>3. How it compares</b></summary>{comp}</details>
<details open class='panel'><summary><b>4. Risk flags ({len(rep['risks'])})</b></summary><p class='note'>Rule-based flags
({escape(analyzer.SIDE)} side). Prompts for review, not legal advice.</p>{risks}</details>
<details open class='panel' id='counters'><summary><b>5. Counter options</b></summary>{counters}</details>""")


@app.get("/analyze/{token}/report.docx")
def analyze_docx(token: str):
    rep = _report(token)
    buf = io.BytesIO()
    analyzer.write_docx(rep, buf)
    safe = re.sub(r"[^\w .-]", "", rep["name"])[:80] or "proposal"
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f'attachment; filename="{safe} - analysis.docx"'})


@app.post("/analyze/{token}/counters")
async def analyze_counters(token: str, request: Request):
    import phase4
    from contractcomps.drafting import draft
    rep = _report(token)
    form = await request.form()
    chat = form.get("mode") == "prompt"          # no-key mode: the user pastes the prompt into their own chatbot
    if form.get("confirm") != "yes" and not chat:
        rep["counters"] = {"error": "Tick the box to approve the paid model call."}
        return RedirectResponse(f"/analyze/{token}#counters", status_code=303)
    terms = [t.strip() for t in str(form.get("terms") or "").split(",") if t.strip()]
    comps = phase4.comparators(terms, str(HERE / "phase3_results.csv"))
    if not comps:
        rep["counters"] = {"error": "No comparable contract language for those terms, so nothing to draft from."}
        return RedirectResponse(f"/analyze/{token}", status_code=303)
    article = str(form.get("article") or rep["article"])
    if chat:
        from contractcomps.drafting import chat_prompt
        rep["counters"] = {"prompt": chat_prompt(article, rep["text"], comps), "terms": terms}
        return RedirectResponse(f"/analyze/{token}#counters", status_code=303)
    try:
        llm = instance.get_llm("counter drafts", LLM)
        rep["counters"] = {"options": draft(llm, article, rep["text"], comps, phase4.pages_lookup(comps))}
    except Exception as e:   # no key, cap reached, network, or an unusable reply: say so, never showing the key
        rep["counters"] = {"error": "Drafting failed: " + instance.redact(e)}
    return RedirectResponse(f"/analyze/{token}", status_code=303)


@app.post("/analyze/{token}/counters/paste")
async def analyze_counters_paste(token: str, request: Request):
    """Checks a chatbot's pasted answer exactly as a paid call's answer is checked: every quote against its page."""
    import phase4
    from contractcomps.drafting import parse_reply
    rep = _report(token)
    cn = rep.get("counters") or {}
    form = await request.form()
    comps = phase4.comparators(cn.get("terms") or [], str(HERE / "phase3_results.csv"))
    try:
        rep["counters"] = {"options": parse_reply(str(form.get("reply") or ""), phase4.pages_lookup(comps))}
    except ValueError:
        rep["counters"] = {**cn, "error": "That answer has no options in the requested JSON form. Paste the chatbot's whole reply."}
    return RedirectResponse(f"/analyze/{token}#counters", status_code=303)


# ---------- employee census (client setup step 4; Census_Design_2026-12-11, approved Dec 12) ----------
# The census is employer data: read from the request in memory, held in this process only, never written.
# Cleared on restart, after 4 idle hours, or with Forget. Screens and exports show totals only.
import time
from contractcomps import census as cs

CENSUS = {}                 # id -> profile (in memory only)
IDLE = 4 * 3600
COST_SESSIONS = {}          # cookie token -> expiry, when CC_COSTING_PASSWORD is set
MONTHS = ["July", "August", "September", "October", "November", "December", "January", "February", "March", "April", "May", "June"]


# Published pay schedules and benefit rate sheet for the employer whose census is costed (public data files).
# Lane's 2026-27 files are the only published pack in data/ so far; set these for any other employer.
PAY_SCHEDULES = os.environ.get("CC_PAY_SCHEDULES", "lane_payroll_schedules_2026-27.csv")
RATE_SHEET = os.environ.get("CC_RATE_SHEET", "lane_insurance_rates_2026-27.csv")


def _public(name):
    return next((p for p in (HERE / name, HERE / "data" / name) if p.exists()), None)


def _purge():
    now = time.time()
    for k in [k for k, p in CENSUS.items() if now - p["used"] > IDLE]:
        CENSUS.pop(k)
    for k in [k for k, t in COST_SESSIONS.items() if t < now]:
        COST_SESSIONS.pop(k)


def _unlocked(request):
    """Census screens need the separate costing passphrase when CC_COSTING_PASSWORD is set."""
    _purge()
    return not os.environ.get("CC_COSTING_PASSWORD") or request.cookies.get("cc_cost") in COST_SESSIONS


def _profile(cid):
    _purge()
    p = CENSUS.get(cid)
    if not p:
        raise HTTPException(404, "Census not loaded (it is kept in memory only; the app may have restarted or 4 idle hours passed)")
    p["used"] = time.time()
    return p


def _tables(form_text):
    return cs.read_text(form_text) if (form_text or "").strip() else ([], [])


def one_pct(p):
    """Ready-when check: year-1 cost of a 1% raise from July, by group (salary + pay-based lines)."""
    from contractcomps import costing
    y = costing.project(p["rows"], p["groups"], 1, raises=[{"year": 1, "pct": 1.0, "month": 7}])[0]
    return {k: round(y["scenario"]["groups"][k]["total"] - g["total"], 2) for k, g in y["baseline"]["groups"].items()}


@app.get("/census", response_class=HTMLResponse)
def census_page(request: Request, error: str = ""):
    if not _unlocked(request):
        return page("Employee census", f"""<p><a href="/">Back to comparisons</a></p>
<form class='panel' method='post' action='/census/unlock'><h2>Employee census</h2>
<p>Costing screens need the costing passphrase.</p>{f"<p style='color:#a11'>{escape(error)}</p>" if error else ""}
<input type='password' name='passphrase' autocomplete='off'> <button class='btn'>Unlock</button></form>""")
    err = f"<p class='panel' style='color:#a11'>{escape(error)}</p>" if error else ""
    from contractcomps.library import rates_for
    rates_year, rates_pre = rates_for(HERE, HOME) if HOME else (None, "")
    rates_note = (f"<p class='note'>Prefilled from the contract library ({escape(HOME)}, plan year {escape(rates_year)}; "
                  f"{escape(library_note())}). Change any line as needed: your changes stay in this copy, in memory only.</p>"
                  if rates_year else "")
    loaded = ""
    for cid, p in CENSUS.items():
        tot = cs.totals(p)
        pct = one_pct(p) if not p["errors"] else {}
        rows = "".join(f"<tr><td>{escape(k)}</td><td>{t['employees']}{' (fewer than 5)' if t['employees'] < cs.SMALL else ''}</td>"
                       f"<td>{t['vacant']}</td><td>{t['fte']:g}</td><td>${t['base_payroll']:,.0f}</td>"
                       f"<td>{'$' + format(pct[k], ',.0f') if k in pct else '—'}</td></tr>" for k, t in tot.items())
        issues = "".join(f"<li style='color:#a11'>{escape(e)}</li>" for e in p["errors"]) + "".join(
            f"<li>{escape(w)}</li>" for w in p["warnings"])
        loaded += f"""<div class='panel'><h3>Census as of {escape(p['date'])} ({escape(p['fy'])}) · {len(p['rows'])} rows ·
fingerprint {p['fingerprint'][:12]}</h3><p class='note'>{escape(p['source'])}</p>
<p><b>{'Not ready: fix the errors below and load it again.' if p['errors'] else 'Ready to cost.'}</b>
{len(p['errors'])} errors, {len(p['warnings'])} warnings.</p>
<table><thead><tr><th>Unit and group</th><th>Employees</th><th>Vacancies</th><th>FTE</th><th>Base payroll + extra pay</th>
<th>Cost of 1% (year 1, salary + pay-based lines)</th></tr></thead><tbody>{rows}</tbody></table>
<p class='note'>Reconciliation: check these totals against your budget's cost of a 1% raise for each group
before trusting a cost. Suggested tolerance: within 2%.</p>
{f"<details><summary>Errors and warnings</summary><ul>{issues}</ul></details>" if issues else ""}
<form method='post' action='/census/{cid}/forget'><button class='btn'>Forget this census</button></form></div>"""
    return page("Employee census", f"""<p><a href="/">Back to comparisons</a> · <a href="/analyze">Proposal analyzer</a></p>{err}
{loaded}<form class='panel' method='post' action='/census' enctype='multipart/form-data'>
<h2>Load an employee census</h2><p class='note'>Employer data: read in memory only, never saved to this computer or the repository;
cleared on restart, after 4 idle hours, or with Forget. Screens show totals only. The census must not hold names, IDs,
birth dates or any column not on the template (Census_Template_blank.xlsx); extra columns stop the load.</p>
<p>Paste each tab from your spreadsheet (select all cells, copy, paste), or upload the filled template (.xlsx).</p>
<p><input type='file' name='workbook' accept='.xlsx'></p>
<p>Snapshot date <input name='snapshot_date' placeholder='YYYY-MM-DD' size='12'> fiscal year <input name='fiscal_year'
placeholder='2026-27' size='8'> source <input name='source_report' size='40'> (ignored when the upload has a Snapshot tab)</p>
<h3>Census tab</h3><textarea name='census' rows='6' style='width:100%' autocomplete='off'></textarea>
<h3>Rates tab</h3>{rates_note}<textarea name='rates' rows='4' style='width:100%'>{escape(rates_pre)}</textarea>
<h3>Unit rules tab</h3><textarea name='rules' rows='3' style='width:100%'></textarea>
<button class='btn'>Load census</button></form>""")


@app.post("/census/unlock")
async def census_unlock(request: Request):
    form = await request.form()
    want = os.environ.get("CC_COSTING_PASSWORD", "")
    if not want or not secrets.compare_digest(str(form.get("passphrase") or "").encode(), want.encode()):
        return census_page(request, "Wrong passphrase")
    token = secrets.token_urlsafe(24)
    COST_SESSIONS[token] = time.time() + IDLE
    r = RedirectResponse("/census", status_code=303)
    r.set_cookie("cc_cost", token, httponly=True, samesite="strict")
    return r


@app.post("/census")
async def census_load(request: Request):
    if not _unlocked(request):
        raise HTTPException(403, "Unlock costing first")
    form = await request.form(max_part_size=analyzer.MAX_UPLOAD)
    g = lambda k: form.get(k) if isinstance(form.get(k), str) else ""
    try:
        up = await _upload(form, "workbook")
        if up:
            tabs = cs.read_xlsx(up[1])
            census, rates, rules = (tabs.get(t, ([], [])) for t in ("census", "rates", "unit rules"))
            snap = {r.get("field", ""): r.get("value", "") for r in tabs.get("snapshot", ([], []))[1]}
            raw = up[1]
        else:
            census, rates, rules = _tables(g("census")), _tables(g("rates")), _tables(g("rules"))
            snap, raw = {}, "\x1f".join(g(k) for k in ("census", "rates", "rules"))
        if not any(v for v in snap.values()):
            snap = {k: g(k).strip() for k in ("snapshot_date", "fiscal_year", "source_report")}
        if not census[1]:
            raise ValueError("No census rows: paste the Census tab (with its header row) or upload the template")
        p = cs.build(census, rates, rules, snap, cs.load_schedules(_public(PAY_SCHEDULES)),
                     cs.load_premiums(_public(RATE_SHEET)), raw)
    except ValueError as e:
        return census_page(request, str(e))
    except Exception as e:      # never let a cell value reach the error log through a traceback
        return census_page(request, f"Could not read the census ({type(e).__name__}). Check it matches the template.")
    p["used"] = time.time()
    cid = p["fingerprint"][:16]
    CENSUS[cid] = p
    return RedirectResponse("/census", status_code=303)


@app.post("/census/{cid}/forget")
def census_forget(cid: str, request: Request):
    CENSUS.pop(cid, None)
    return RedirectResponse("/census", status_code=303)


@app.post("/analyze/{token}/census")
async def analyze_census(token: str, request: Request):
    """Cost the proposal against a loaded census with the levers the person confirmed on the form."""
    rep = _report(token)
    if not _unlocked(request):
        raise HTTPException(403, "Unlock costing first")
    form = await request.form()
    g = lambda k: str(form.get(k) or "").strip()
    num = lambda k: float(g(k).replace(",", "").replace("$", "").replace("%", "")) if g(k) else None
    try:
        p = _profile(g("census"))
        if p["errors"]:
            raise ValueError("That census has errors; fix and reload it on the Employee census screen")
        years = int(g("years") or 1)
        if not 1 <= years <= 6:
            raise ValueError("Years must be 1 to 6")
        month = int(g("month") or 7)
        raises = [{"year": y, "pct": num(f"raise{y}"), "month": month if y == int(g("raise_from") or 1) else 7}
                  for y in range(1, years + 1) if num(f"raise{y}")]
        lumps = [{"year": int(g("lump_year") or 1), "amount": num("lump"), "min_fte": num("lump_min_fte") or 0,
                  "top_only": bool(g("lump_top")), "pers": g("lump_pers") != "no"}] if num("lump") else []
        cap = {t: num(f"cap_{t}") for t in ("ee_only", "ee_spouse", "ee_children", "family") if num(f"cap_{t}") is not None}
        levers = {"raises": raises, "lumps": lumps, "freeze": [int(x) for x in re.findall(r"\d", g("freeze"))],
                  "health_cap": cap or None, "opt_out_monthly": num("opt_out")}
        rep["census_cost"] = analyzer.census_cost(p, years, levers)
        rep.pop("census_error", None)
    except (ValueError, HTTPException) as e:
        rep["census_error"] = getattr(e, "detail", None) or str(e)
    return RedirectResponse(f"/analyze/{token}#cost", status_code=303)


def census_section(token, rep, request):
    """Section 2 addition on the report page: the census form (pre-filled, confirmed by the person) and its result."""
    _purge()
    cz = rep.get("census_cost")
    out = f"<p style='color:#a11'>{escape(rep['census_error'])}</p>" if rep.get("census_error") else ""
    if cz:
        out += (f"<h3>Cost against the employee census</h3><p class='note'>{escape(cz['cite'])}"
                + (f". {cz['warnings']} census warnings are open." if cz["warnings"] else "")
                + (f" Not costed (inputs missing): {escape(', '.join(f'{k} x{v}' for k, v in cz['missing'].items()))}." if cz["missing"] else "")
                + "</p>" + _rows_html(["Year", "Baseline", "With proposal", "Ongoing change", "One-time", "Total change"], [
                    {"cells": [y["year"], f"${y['baseline']:,.0f}", f"${y['scenario']:,.0f}", f"{y['ongoing']:+,.0f}",
                               f"{y['one_time']:+,.0f}", f"{y['change']:+,.0f}"],
                     "cite": "Change by line: " + ", ".join(f"{k} {v:+,.0f}" for k, v in y["by_line"].items() if v and k not in ("total", "benefits"))}
                    for y in cz["years"]])
                + _rows_html(["Group", "Employees", "FTE", "Change over all years"], [
                    {"cells": [k, g["employees"], f"{g['fte']:g}", f"{g['change']:+,.0f}"],
                     "cite": "Census totals" + (" (fewer than 5 employees: combined as other in the Word export)" if g["employees"] < cs.SMALL else "")}
                    for k, g in cz["groups"].items()]))
    if not _unlocked(request):
        return out + "<p class='note'>To cost against the employee census, <a href='/census'>unlock costing</a>.</p>"
    ready = {cid: p for cid, p in CENSUS.items() if not p["errors"]}
    if not ready:
        return out + "<p class='note'>No employee census is loaded. <a href='/census'>Load one</a> to cost this proposal against it.</p>"
    s = analyzer.suggested_levers(rep)
    opts = "".join(f"<option value='{cid}'>As of {escape(p['date'])} ({escape(p['fy'])}), {len(p['rows'])} rows</option>" for cid, p in ready.items())
    raise_inputs = " ".join(f"year {y} <input name='raise{y}' size='4' value='{s['raises'][y - 1]:g}' >%" if y <= len(s["raises"])
                            else f"year {y} <input name='raise{y}' size='4'>%" for y in range(1, 5))
    month_opts = "".join(f"<option value='{(k + 6) % 12 + 1}'>{m}</option>" for k, m in enumerate(MONTHS))
    return out + f"""<form class='panel' method='post' action='/analyze/{token}/census'><h3>Cost against the employee census</h3>
<p class='note'>Pre-filled from the proposal's figures where it names raises or a one-time payment. Check them: nothing is costed
until you press Cost. Year 1 is the census fiscal year; steps move as usual in the baseline and the proposal.</p>
<p>Census <select name='census'>{opts}</select> years <input name='years' size='2' value='{max(1, len(s['raises']))}'></p>
<p>Raise: {raise_inputs} · first raise starts in year <input name='raise_from' size='2' value='1'> month
<select name='month'>{month_opts}</select></p>
<p>Lump sum $<input name='lump' size='7' value='{'' if s['lump'] is None else format(s['lump'], 'g')}'> in year <input name='lump_year' size='2' value='1'>
minimum FTE <input name='lump_min_fte' size='4'> <label><input type='checkbox' name='lump_top' value='1'> top step only</label>
PERS-subject <select name='lump_pers'><option value='yes'>yes (default)</option><option value='no'>no</option></select></p>
<p>No step movement in year(s) <input name='freeze' size='6' placeholder='e.g. 2'> · employer health cap $/month: employee
<input name='cap_ee_only' size='5'> +spouse <input name='cap_ee_spouse' size='5'> +children <input name='cap_ee_children' size='5'>
family <input name='cap_family' size='5'> · opt-out $/month <input name='opt_out' size='5'></p>
<button class='btn'>Cost</button></form>"""


# ---------- admin: this copy's AI provider, key, spending cap and usage (deployment plan, Dec 12) ----------
# Off unless CC_ADMIN_PASSWORD is set; every change needs that password. The key is never sent back to a page.
from contractcomps.llm import PROVIDERS


def admin_page(msg=""):
    s = instance.settings()
    prov = s.get("provider", "anthropic")
    provs = "".join(f"<option value='{k}'{' selected' if k == prov else ''}>{escape(v[0])}</option>" for k, v in PROVIDERS.items())
    models = "".join(f"<option>{escape(m)}</option>" for v in PROVIDERS.values() for m in v[2])
    key = (f"stored, ending in {escape(s['key_last4'])}" if s.get("key_last4") else
           "none stored: paid calls use the server's ANTHROPIC_API_KEY if it has one")
    rows = instance.usage_rows()[-20:][::-1]
    usage = _rows_html(["When", "Provider", "Model", "Purpose", "Tokens in", "Tokens out", "Est. $"],
                       [{"cells": [r[f] for f in instance.FIELDS], "cite": "Usage log (no contract or census text)"} for r in rows]) \
        if rows else "<p class='note'>No paid calls yet.</p>"
    return page("Admin", f"""<p><a href="/">Comparisons</a> · <a href="/library">Contract library</a></p><h2>Admin</h2>
{f"<p style='color:#a11'>{escape(msg)}</p>" if msg else ""}
<form class='panel' method='post' action='/admin' autocomplete='off'><h3>AI provider</h3>
<p class='note'>Use a paid API key from your own account. A chat subscription (ChatGPT Plus, Claude Pro, Gemini) can't be used
here; for that, use the copy-and-paste option on the Counter options panel. Google's free tier may use prompts to improve its
products, so use a paid tier. Also set a spending limit in your provider's own console.</p>
<p>Provider <select name='provider'>{provs}</select> Model <input name='model' list='models' value='{escape(s.get("model", ""))}'
placeholder='default for the provider'><datalist id='models'>{models}</datalist></p>
<p>API key <input name='key' type='password' size='40' placeholder='leave blank to keep the stored key'> ({key})</p>
<p>Monthly spending cap $<input name='cap' size='6' value='{s.get("cap", instance.DEFAULT_CAP):g}'> · this month so far
${instance.month_spend():,.2f} (estimate from list prices)</p>
<p>Admin password <input name='admin' type='password'> <button class='btn' name='do' value='save'>Save</button>
<button class='btn' name='do' value='test'>Save and test (one tiny paid call)</button></p></form>
<div class='panel'><h3>Usage, last 20 calls</h3>{usage}<p><a href='/admin/usage.csv'>Download the full usage log</a></p></div>""")


def _admin_on():
    if not os.environ.get("CC_ADMIN_PASSWORD"):
        raise HTTPException(404, "Admin is off on this copy (set CC_ADMIN_PASSWORD to turn it on)")


@app.get("/admin", response_class=HTMLResponse)
def admin():
    _admin_on()
    return admin_page()


@app.post("/admin")
async def admin_save(request: Request):
    _admin_on()
    form = await request.form()
    if not secrets.compare_digest(str(form.get("admin") or "").encode(), os.environ["CC_ADMIN_PASSWORD"].encode()):
        return admin_page("Wrong admin password; nothing changed.")
    try:
        cap = float(form.get("cap") or instance.DEFAULT_CAP)
        if cap < 0:
            raise ValueError
    except ValueError:
        return admin_page("The cap must be a dollar amount; nothing changed.")
    try:
        instance.save(str(form.get("provider")), str(form.get("model") or "").strip(), str(form.get("key") or ""), cap)
    except ValueError as e:
        return admin_page(instance.redact(e))
    if form.get("do") != "test":
        return admin_page("Saved.")
    try:
        reply = instance.get_llm("admin test", LLM).complete("Reply with the single word OK.", "Test")
        return admin_page(f"Saved. Test call answered: {instance.redact(reply)[:40]}")
    except Exception as e:
        return admin_page("Saved, but the test call failed: " + instance.redact(e))


@app.get("/admin/usage.csv")
def admin_usage():
    _admin_on()
    p = instance.data_dir() / "usage.csv"
    return Response(p.read_bytes() if p.exists() else ",".join(instance.FIELDS).encode() + b"\n", media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="contractcomps_usage.csv"'})


# ---------- shared contract library (deployment plan 3a, approved Dec 12) ----------
# Every copy: library date, Check for updates, Submit to library. The hub (CC_HUB=1) also takes submissions,
# matches them against a public copy, and publishes releases. Only public documents ever move here.
import uuid
import httpx
from contractcomps import library as lib


def _tokens():
    """{token: college} from CC_LIBRARY_TOKENS ('Lane CC=abc;Rogue CC=def'), hub side."""
    pairs = [x.split("=", 1) for x in os.environ.get("CC_LIBRARY_TOKENS", "").split(";") if "=" in x]
    return {t.strip(): c.strip() for c, t in pairs if t.strip()}


def _college_for(request):
    t = request.headers.get("x-library-token", "")
    college = next((c for k, c in _tokens().items() if secrets.compare_digest(k.encode(), t.encode())), None)
    if not os.environ.get("CC_HUB") or not college:
        raise HTTPException(403, "Not a library hub, or unknown library token")
    return college


def _admin_ok(form):
    want = os.environ.get("CC_ADMIN_PASSWORD", "")
    return bool(want) and secrets.compare_digest(str(form.get("admin") or "").encode(), want.encode())


def _intake_dir():
    d = instance.data_dir() / "intake"
    d.mkdir(exist_ok=True)
    return d


def _intake():
    out = []
    for d in sorted(_intake_dir().iterdir()):
        if (d / "meta.json").exists():
            out.append(json.loads((d / "meta.json").read_text()))
    return out


def _save_meta(m):
    (_intake_dir() / m["id"] / "meta.json").write_text(json.dumps(m))


def library_page(msg="", warn=None):
    kinds = "".join(f"<option value='{k}'>{escape(v)}</option>" for k, v in lib.KINDS.items())
    hub = os.environ.get("CC_LIBRARY_URL", "")
    warn_html = ""
    if warn:
        warn_html = (f"<p style='color:#a11'>Check before sending: {escape(', '.join(warn['flags']))}. Tracked changes, comments "
                     "or highlights can carry bargaining notes. Send the clean, signed copy instead, or tick the box to send this one.</p>")
    queue = ""
    if os.environ.get("CC_HUB"):
        items = _intake()
        queue = "<div class='panel'><h3>Hub: review queue</h3>" + (_rows_html(
            ["Received", "College", "Kind", "File", "Plan year", "Status"],
            [{"cells": [m["received"][:10], m["college"], lib.KINDS.get(m["kind"], m["kind"]), m["name"], m.get("plan_year", ""),
                        m["status"]], "cite": "Submission", "href": f"/library/queue/{m['id']}"} for m in items[::-1]])
            if items else "<p class='note'>No submissions.</p>") + """<form method='post' action='/library/publish'>
<p>Admin password <input type='password' name='admin'> <button class='btn'>Publish a library release</button></p></form></div>"""
    return page("Contract library", f"""<p><a href="/">Comparisons</a></p><h2>Contract library</h2>
{f"<p style='color:#a11'>{escape(msg)}</p>" if msg else ""}
<p>{escape(library_note())}. Comparator data comes only from public, ratified copies: a college or union website, a board
packet, a public-records response, or OEBB, PEBB and PERS publications.</p>
<form class='panel' method='post' action='/library/update'><h3>Check for updates</h3>
<p class='note'>Downloads the newest library release{' from ' + escape(hub) if hub else ' (no library address is set on this copy)'}.
Only public library files are replaced; this copy's settings and anything in memory are not touched.</p>
<p>Admin password <input type='password' name='admin'> <button class='btn'>Check for updates</button></p></form>
<form class='panel' method='post' action='/library/submit' enctype='multipart/form-data'><h3>Submit to library</h3>
<p class='note'>Sends this one file, and nothing else from this copy, to the library for review. It becomes comparator data
only after it is matched to a public, ratified copy. Use this for your current contracts, side letters, benefit rate sheets
and salary schedules.</p>{warn_html}
<p>File <input type='file' name='file' accept='.pdf,.docx,.txt'> Kind <select name='kind'>{kinds}</select></p>
<p>Unit <input name='unit' size='30'> Effective date <input name='effective_date' placeholder='YYYY-MM-DD' size='11'>
Plan year <input name='plan_year' placeholder='2026-27' size='8'></p>
<p>Where is the public copy, if you know? <input name='source_url' size='60'></p>
<label><input type='checkbox' name='confirm' value='yes'> Send it even if it has tracked changes or comments</label>
<button class='btn'>Submit to library</button></form>{queue}""")


def _reapply_library():
    """Containers start from the image's data, so the last pulled release is applied again at start."""
    p = instance.data_dir() / "release_applied.zip"
    if p.exists() and not os.environ.get("CC_HUB"):
        try:
            lib.apply_release(HERE, p.read_bytes())
        except (ValueError, KeyError):
            pass                     # the copy keeps its built-in data; Check for updates fixes it


_reapply_library()


@app.get("/library", response_class=HTMLResponse)
def library_home():
    return library_page()


@app.post("/library/update")
async def library_update(request: Request):
    form = await request.form()
    if not _admin_ok(form):
        return library_page("Wrong admin password (or admin is off on this copy); nothing changed.")
    url, token = os.environ.get("CC_LIBRARY_URL", "").rstrip("/"), os.environ.get("CC_LIBRARY_TOKEN", "")
    if not url:
        return library_page("No library address is set on this copy (CC_LIBRARY_URL).")
    try:
        r = httpx.get(url + "/library/release.zip", headers={"x-library-token": token}, timeout=120)
        r.raise_for_status()
        date = lib.apply_release(HERE, r.content)
        (instance.data_dir() / "release_applied.zip").write_bytes(r.content)   # re-applied at start (containers reset)
    except (httpx.HTTPError, ValueError, KeyError) as e:
        return library_page(f"Update failed: {type(e).__name__}: {instance.redact(e)[:200]}")
    contract_pages.cache_clear()
    return library_page(f"Updated: library as of {date}.")


@app.post("/library/submit")
async def library_submit(request: Request):
    form = await request.form()
    f = form.get("file")
    data = await f.read() if f is not None and getattr(f, "filename", "") else b""
    if not data:
        return library_page("Choose a file to submit.")
    if len(data) > analyzer.MAX_UPLOAD or not f.filename.lower().endswith((".pdf", ".docx", ".txt")):
        return library_page("Submit a .pdf, .docx or .txt file under 20 MB.")
    flags = lib.review_flags(f.filename, data)
    if flags and form.get("confirm") != "yes":
        return library_page(warn={"flags": flags})
    url, token = os.environ.get("CC_LIBRARY_URL", "").rstrip("/"), os.environ.get("CC_LIBRARY_TOKEN", "")
    if not url:
        return library_page("No library address is set on this copy (CC_LIBRARY_URL), so nothing was sent.")
    fields = {k: str(form.get(k) or "") for k in ("kind", "unit", "effective_date", "plan_year", "source_url")}
    try:
        r = httpx.post(url + "/library/intake", headers={"x-library-token": token}, data=fields,
                       files={"file": (f.filename, data)}, timeout=120)
        r.raise_for_status()
    except httpx.HTTPError as e:
        return library_page(f"Not sent: {type(e).__name__}. Try again later.")
    return library_page(f"Sent {f.filename} to the library for review. Thank you.")


# ----- hub only -----

@app.post("/library/intake")
async def library_intake(request: Request):
    college = _college_for(request)
    form = await request.form()
    f = form.get("file")
    data = await f.read() if f is not None else b""
    name = Path(getattr(f, "filename", "") or "").name
    if not data or len(data) > analyzer.MAX_UPLOAD or not name.lower().endswith((".pdf", ".docx", ".txt")):
        raise HTTPException(400, "A .pdf, .docx or .txt file under 20 MB is required")
    kind = str(form.get("kind") or "other")
    m = {"id": uuid.uuid4().hex[:12], "college": college, "name": name, "kind": kind if kind in lib.KINDS else "other",
         "received": time.strftime("%Y-%m-%dT%H:%M:%S"), "status": "waiting for a public copy",
         "flags": lib.review_flags(name, data), **{k: str(form.get(k) or "")[:300] for k in ("unit", "effective_date", "plan_year", "source_url")}}
    (_intake_dir() / m["id"]).mkdir()
    (_intake_dir() / m["id"] / ("submitted_" + name)).write_bytes(data)
    _save_meta(m)
    return {"id": m["id"], "status": m["status"]}


@app.get("/library/release.zip")
def library_release(request: Request):
    _college_for(request)
    p = instance.data_dir() / "release.zip"
    if not p.exists():
        raise HTTPException(404, "No library release has been published yet")
    return Response(p.read_bytes(), media_type="application/zip")


@app.get("/library/version.json")
def library_version(request: Request):
    _college_for(request)
    p = instance.data_dir() / "release.json"
    return json.loads(p.read_text()) if p.exists() else {"date": None}


def _hub_item(item_id):
    if not os.environ.get("CC_HUB"):
        raise HTTPException(404, "This copy is not the library hub")
    p = _intake_dir() / re.sub(r"[^0-9a-f]", "", item_id) / "meta.json"
    if not p.exists():
        raise HTTPException(404, "No such submission")
    return json.loads(p.read_text())


def queue_page(m, msg=""):
    srcs = "".join(f"<option value='{k}'>{escape(v)}</option>" for k, v in lib.SOURCES.items())
    cmp = m.get("compare")
    result = ""
    if cmp:
        result = (f"<p><b>{'Match' if cmp['match'] else 'Not a match'}</b>: {cmp['ratio']:.1%} of words line up."
                  + (f" Numbers in the submission but not the public copy: {escape(', '.join(cmp['missing_numbers']))}." if cmp["missing_numbers"] else "")
                  + "</p>" + (_rows_html(["Submission says", "Public copy says"],
                                         [{"cells": [a or "(nothing)", b or "(nothing)"], "cite": "Word comparison"} for a, b in cmp["diffs"]])
                              if cmp["diffs"] else ""))
    rates = ("<p>Rates rows for the census Rates tab (optional; paste with header line, basis, value, wage_cap, applies_to_units, "
             "fiscal_year, source). Every value must appear in the public copy.</p><textarea name='rates' rows='4' style='width:100%'></textarea>"
             if m["kind"] in ("rate_sheet", "pers_rates") else "")
    return page("Review submission", f"""<p><a href="/library">Library</a></p><h2>{escape(m['name'])}</h2>
{f"<p style='color:#a11'>{escape(msg)}</p>" if msg else ""}
<p>{escape(m['college'])} · {escape(lib.KINDS.get(m['kind'], m['kind']))} · unit {escape(m.get('unit', ''))} · effective
{escape(m.get('effective_date', ''))} · plan year {escape(m.get('plan_year', ''))} · status <b>{escape(m['status'])}</b>
{(' · flags: ' + escape(', '.join(m['flags']))) if m.get('flags') else ''}</p>
<p class='note'>Suggested public copy: {escape(m.get('source_url') or 'none given')}</p>
<form class='panel' method='post' action='/library/queue/{m['id']}' enctype='multipart/form-data'>
<h3>1. Match against the public copy</h3><p>Public copy <input type='file' name='public' accept='.pdf,.docx,.txt'>
source <select name='source_type'>{srcs}</select> address or records-request reference <input name='source_url' size='40'
value='{escape(m.get('public_source_url') or m.get('source_url', ''))}'></p>
<button class='btn' name='do' value='compare'>Compare</button>{result}
<h3>2. Decide</h3>{rates}<p><label><input type='checkbox' name='override' value='yes'> Accept even though it is not a match
(the public copy is what gets stored and cited)</label></p>
<p>Admin password <input type='password' name='admin'> <button class='btn' name='do' value='accept'>Accept public copy into the library</button>
<button class='btn' name='do' value='reject'>Reject</button></p></form>""")


@app.get("/library/queue/{item_id}", response_class=HTMLResponse)
def library_queue_item(item_id: str):
    return queue_page(_hub_item(item_id))


@app.post("/library/queue/{item_id}")
async def library_queue_act(item_id: str, request: Request):
    m = _hub_item(item_id)
    form = await request.form()
    d = _intake_dir() / m["id"]
    pub = form.get("public")
    pdata = await pub.read() if pub is not None and getattr(pub, "filename", "") else b""
    if pdata:
        pname = Path(pub.filename).name
        if not pname.lower().endswith((".pdf", ".docx", ".txt")):
            return queue_page(m, "The public copy must be a .pdf, .docx or .txt file.")
        for old in d.glob("public_*"):
            old.unlink()
        (d / ("public_" + pname)).write_bytes(pdata)
        m.update(public_name=pname, source_type=str(form.get("source_type") or ""), public_source_url=str(form.get("source_url") or "")[:300])
    pub_path = next(d.glob("public_*"), None)
    do = form.get("do")
    if do == "reject":
        if not _admin_ok(form):
            return queue_page(m, "Wrong admin password; nothing changed.")
        m["status"] = "rejected"
        _save_meta(m)
        return queue_page(m, "Rejected.")
    if not pub_path:
        return queue_page(m, "Add the public copy first.")
    try:
        sub_pages = analyzer.read_upload(m["name"], next(d.glob("submitted_*")).read_bytes())
        pub_pages = analyzer.read_upload(pub_path.name[len("public_"):], pub_path.read_bytes())
    except ValueError as e:
        return queue_page(m, str(e))
    m["compare"] = lib.compare(m["kind"], sub_pages, pub_pages)
    m["status"] = "matched" if m["compare"]["match"] else "differs from the public copy"
    if do != "accept":
        _save_meta(m)
        return queue_page(m)
    if not _admin_ok(form):
        _save_meta(m)
        return queue_page(m, "Wrong admin password; not accepted.")
    if not m["compare"]["match"] and form.get("override") != "yes":
        _save_meta(m)
        return queue_page(m, "Not a match: tick the box to accept anyway, or reject.")
    if m.get("source_type") not in lib.SOURCES:
        return queue_page(m, "Choose where the public copy came from.")
    rate_rows = []
    if (form.get("rates") or "").strip():
        hdr, rate_rows = cs.read_text(str(form.get("rates")))
        probs = lib.check_rates(rate_rows, pub_pages)
        if probs:
            _save_meta(m)
            return queue_page(m, "Rates not accepted: " + "; ".join(probs[:5]))
    if not m["public_name"].lower().endswith(".pdf"):
        return queue_page(m, "The library stores PDFs so every cite has a page: add the public copy as a PDF.")
    from collect import slug
    contract = m["kind"] in ("contract", "side_letter")
    stored = slug(m["college"], m.get("unit") or m["kind"], *([] if contract else [m["kind"], m.get("plan_year", "")])) + ".pdf"
    (HERE / "pdfs").mkdir(exist_ok=True)
    (HERE / "pdfs" / stored).write_bytes(pub_path.read_bytes())
    lib.register(HERE, {"file": stored, "college": m["college"], "unit": m.get("unit", ""), "kind": m["kind"],
                        "effective_date": m.get("effective_date", ""), "plan_year": m.get("plan_year", ""),
                        "source_type": m["source_type"], "source_url": m.get("public_source_url", ""),
                        "accepted_on": time.strftime("%Y-%m-%d"),
                        "status": "accepted by Shane; extraction pending" if m["kind"] not in ("rate_sheet", "pers_rates") else "accepted by Shane"})
    if contract:     # the existing collect/extract pipeline picks it up from the manifest
        with open(HERE / "manifest.csv", "a", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerow([m["college"], m.get("unit") or m["kind"], m.get("public_source_url", "")])
    if rate_rows:
        lib.add_rates(HERE, m["college"], m.get("plan_year", ""), m.get("effective_date", ""), rate_rows)
    m["status"] = "accepted" + ("" if m["compare"]["match"] else " (with differences)")
    _save_meta(m)
    return queue_page(m, f"Accepted: stored as pdfs/{stored} and added to the library register. Contract extraction is a "
                         "separate paid run (two independent model runs that must agree); start it with run_extract.py.")


@app.post("/library/publish")
async def library_publish(request: Request):
    if not os.environ.get("CC_HUB"):
        raise HTTPException(404, "This copy is not the library hub")
    form = await request.form()
    if not _admin_ok(form):
        return library_page("Wrong admin password; nothing published.")
    data, v = lib.build_release(HERE)
    (instance.data_dir() / "release.zip").write_bytes(data)
    (instance.data_dir() / "release.json").write_text(json.dumps({"date": v["date"], "files": len(v["files"])}))
    return library_page(f"Published a release dated {v['date']} with {len(v['files'])} files.")
