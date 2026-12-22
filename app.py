"""ContractComps web app (MVP). Comparator view of Oregon community college contracts.

Reads extractions.csv (rebuild it with `python run_extract.py --report`, no model calls)
and serves PDFs from pdfs/. Only records whose final status is ok or accepted are shown.

Run (PowerShell, from this folder):
    $env:CC_PASSWORD = "pick-a-password"
    python -m uvicorn app:app --port 8000
then open http://localhost:8000 (any user name, that password).
"""
import csv, gzip, io, json, os, re, secrets, shutil, statistics
from html import escape
from urllib.parse import urlencode
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from contractcomps.taxonomy import BY_KEY, PAYMENT_TYPE_NOTES
from contractcomps import instance, refemp, users
from contractcomps import reviews as rv
from contractcomps.verify import numbers as verify_numbers

HERE = Path(__file__).parent


def data_path(name):
    """A data file at the folder root (a local copy wins), else the repository's data/ copy."""
    return HERE / name if (HERE / name).exists() else HERE / "data" / name
SECTIONS = {"Wages": ["wage_increase", "step_schedule", "one_time_payment", "reopener"],
            "Benefits": ["health_insurance", "retirement", "sick_leave", "vacation", "holidays"],
            "Contract topics": ["grievance", "layoff_bumping", "evaluation"]}
CLAUSES = [x for xs in SECTIONS.values() for x in xs]
HOME = os.environ.get("CC_HOME", "")
REVIEWS = HERE / "reviews.csv"   # people's accept/reject decisions (run_extract.py reads the same file)
if os.environ.get("CC_DATA"):   # hosted copy: the checkout is replaced on every update, so decisions live in the data volume
    REVIEWS = instance.data_dir() / "reviews.csv"   # the shipped reviews.csv is read as central decisions instead


def central_paths():
    """Central decisions: the latest library release's file, then the reviews.csv shipped with the code (unless
    that is this copy's own file, as on a copy without CC_DATA)."""
    shipped = HERE / "reviews.csv"
    return (HERE / rv.CENTRAL_PATH,) + ((shipped,) if shipped != REVIEWS else ())


def local_fixes_path():
    return REVIEWS.parent / "corrections_local.csv"   # this copy's own corrections, beside its own decisions
# Claude-reviewed records show only when CC_SHOW_CLAUDE=1 (after a person's spot-check of Claude's calls passes).
SHOWN = ("ok", "accepted", "sourced") + (("claude_accepted",) if os.environ.get("CC_SHOW_CLAUDE") == "1" else ())

security = HTTPBasic(auto_error=False)
# Library routes that other colleges' copies call; they check a per-college library token instead.
TOKEN_ROUTES = {"/library/intake", "/library/release.zip", "/library/version.json", "/library/reviews"}


def check_password(request: Request, creds: HTTPBasicCredentials = Depends(security)):
    if request.url.path in TOKEN_ROUTES:
        return
    request.state.user, request.state.role = None, None
    if users.load():   # named sign-ins: the shared password stops working once the first user is added
        role = users.check(creds.username, creds.password) if creds else None
        if not role:
            raise HTTPException(401, "Wrong user name or password", headers={"WWW-Authenticate": "Basic"})
        request.state.user, request.state.role = creds.username, role
        return
    pw = os.environ.get("CC_PASSWORD", "")
    if not pw or creds is None or not secrets.compare_digest(creds.password.encode(), pw.encode()):
        raise HTTPException(401, "Wrong password", headers={"WWW-Authenticate": "Basic"})


app = FastAPI(dependencies=[Depends(check_password)])


def _friendly(request, status, detail):
    """Browser page loads get a readable page with a way back instead of raw JSON; scripts and token routes keep JSON."""
    if request.method != "GET" or "text/html" not in request.headers.get("accept", ""):
        return None
    r = page("Something went wrong", f"<h1>Couldn't show that page</h1><p class='note'>{escape(str(detail))}</p>"
                                      "<p><a href='javascript:history.back()'>Go back</a> or <a href='/'>start over</a>.</p>")
    r.status_code = status
    return r


@app.exception_handler(RequestValidationError)
async def _bad_input(request, exc):
    fields = ", ".join(str(e["loc"][-1]) for e in exc.errors())
    return _friendly(request, 422, f"One of the boxes on the form didn't make sense ({fields}).") or \
        JSONResponse({"detail": jsonable_encoder(exc.errors())}, status_code=422)


@app.exception_handler(StarletteHTTPException)
async def _http_error(request, exc):
    if exc.status_code != 401:
        r = _friendly(request, exc.status_code, exc.detail)
        if r:
            return r
    return await http_exception_handler(request, exc)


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


def corrections(path=data_path("corrections.csv")):
    """Reviewed fixes to one field of a shown record: {(file, clause, group): [(field, value, note)]}."""
    out = {}
    if Path(path).exists():
        for c in csv.DictReader(open(path, encoding="utf-8-sig")):
            out.setdefault((c["file"], c["clause"], c["group"]), []).append((c["field"], c["value"], c["note"]))
    return out


def load(path=HERE / "extractions.csv", fixes_path=data_path("corrections.csv"), extra_path=data_path("supplements.csv")):
    rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
    if Path(extra_path).exists():   # figures from a published source other than the contract PDF
        rows += [dict(r, final="sourced", source_url=r["source_url"] if r.get("source_url", "").startswith("https://") else "")
                 for r in csv.DictReader(open(extra_path, encoding="utf-8-sig"))]
    fixes = corrections(fixes_path)
    mine = {}
    if local_fixes_path().exists():
        for c in csv.DictReader(open(local_fixes_path(), encoding="utf-8-sig")):
            mine.setdefault((c["file"], c["clause"], c["group"]), []).append(c)
    cpaths = central_paths()
    people = rv.load(REVIEWS, None, HERE / rv.SHARED_PATH, cpaths)
    central = rv.load(None, None, None, cpaths)
    for r in rows:
        r["college"], r["unit"] = contract_label(r["file"])
        r["unit_type"] = unit_type(r["file"])
        r["fields"] = json.loads(r["fields"]) if r["fields"] else {}
        for f, v, note in fixes.get((r["file"], r["clause"], r["group"]), []):
            old = r["fields"].get(f)
            r["fields"][f] = v
            r["reviewer_note"] = "; ".join(x for x in (r.get("reviewer_note", ""), f"{f.replace('_', ' ')} corrected from {old} to {v}: {note}") if x)
        if r["final"] != "sourced":   # a person's decision made since the last report rebuild applies now
            key = f"{r['file']}|{r['clause']}|{r['group']}"
            d = rv.decision_for(key, r, people)
            if d and d.get("source") == "local":
                for c in mine.get((r["file"], r["clause"], r["group"]), []):   # this copy's corrections, on this quote only
                    if c.get("quote_fp") == rv.fingerprint(r["quote"]):
                        r["fields"][c["field"]] = c["value"]
                cd = rv.decision_for(key, r, central)
                if cd:
                    now = f"{cd['decision']}ed {cd.get('date', '')}".strip()
                    r["central_now"] = now
                    if d.get("central_seen") and d["central_seen"] != now:
                        r["central_changed"] = True
            if d:
                r.update(final="accepted" if d["decision"] == "accept" else "rejected", reviewer=d.get("reviewer", ""),
                         review_date=d.get("date", ""), reviewer_note=d.get("note") or r.get("reviewer_note", ""),
                         decision_source=d.get("source", ""), share=d.get("share", ""), quote_fp=d.get("quote_fp", ""))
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
    if r.get("decision_source") == "central":
        return "Centrally reviewed" + (f" on {r['review_date']}" if r.get("review_date") else "") + note
    who = (r.get("reviewer") or "").strip() or "a person (name not recorded)"
    return f"Accepted by {who}" + (f" on {r['review_date']}" if r.get("review_date") else "") + note


CHECKS = {"machine-checked": "two model runs agree and the quote is on the cited page; not a person's check",
          "accepted by a person": "a reviewer read the quote and accepted the values",
          "centrally reviewed": "a central reviewer read the quote and accepted the values for every college",
          "Claude-reviewed": "Claude read the quote and judged the values right; not yet checked by a person",
          "Claude page check": "added by Claude from the contract page; not machine-checked",
          "published source": "from a published schedule or rate sheet, not a contract quote",
          "check not recorded": "no check status on file"}


def check_label(r):
    """The short form of status_text, for ranks and counts (a key of CHECKS)."""
    if r.get("final") == "sourced":
        return "published source" if r.get("source_url") or not r.get("pdf_page") else "Claude page check"
    if r.get("final") == "accepted" and r.get("decision_source") == "central":
        return "centrally reviewed"
    return {"ok": "machine-checked", "accepted": "accepted by a person", "claude_accepted": "Claude-reviewed"}.get(
        r.get("final"), "check not recorded")


def check_mix(rs):
    """'6 machine-checked, 3 Claude-reviewed' for a list of records."""
    got = [check_label(r) for r in rs]
    return ", ".join(f"{got.count(k)} {k}" for k in CHECKS if k in got)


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

NOT_PLAIN = ("cpi", "inflation", "plus", "total", "$", "average", "lump", "federal", "minimum", "maximum", "less than", "floor", "additional")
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


def wage_years(fields):
    """({fiscal start year: percent}, [(years, text) left out]) for a wage record. Each year is judged on its own:
    a plain fixed raise counts even when another year is CPI-linked. If any raise can't be tied to a year, nothing
    counts, because it could land in a year that looks complete."""
    amount = (fields.get("amount") or "")
    segs = [x.strip() for x in amount.split(";") if x.strip()]
    if any(fiscal_years(x) for x in segs):  # a side note on step size isn't a raise
        segs = [x for x in segs if fiscal_years(x) or "step" not in x.lower()]
    labels, dated = [fiscal_years(x) for x in segs], fiscal_years(fields.get("effective_date"))
    if not segs:
        return {}, []
    if not all(labels):
        if len(segs) == len(dated) and all(not l or l == [y] for l, y in zip(labels, dated)):
            labels = [[y] for y in dated]
        elif len(segs) == 1 and dated:
            labels = [dated]
        else:
            return {}, [([], amount)]
    elif any(len(l) > 1 for l in labels):
        labels = [l if len(l) == 1 else l + [None] for l in labels]   # several years in one label: left out below
    out, left = {}, []
    for seg, years in zip(segs, labels):
        nums = re.findall(r"(\d+(?:\.\d+)?)\s*%", seg)
        once = all(sum(y in l for l in labels) == 1 for y in years)   # two raises in one year: neither is the year's raise
        if len(nums) == 1 and None not in years and once and not any(w in seg.lower() for w in NOT_PLAIN):
            out.update({y: float(nums[0]) for y in years})
        else:
            left.append(([y for y in years if y is not None], seg))
    return out, left


def pct_by_year(fields):
    """{fiscal start year: percent} for a wage record's plain fixed percentages, else None."""
    return wage_years(fields)[0] or None


def left_out(r):
    """What a wage record's averages leave out, by year: '2026-27: CPI-U increase ...'."""
    parts = [(", ".join(fy(y) for y in years) + ": " if years else "") + text
             + ("" if years else " (not every raise has a year)") for years, text in wage_years(r["fields"])[1]]
    return "; ".join(parts) or show(r["fields"].get("amount"))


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


def load_schedules(path=data_path("step_schedules_v2.csv"), extra_path=data_path("step_schedules_extra.csv"),
                   fixes_path=data_path("schedule_fixes.csv")):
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
        pcts = [] if str(r.get("flags") or "").startswith("range only") else [  # entry-to-max is not a step
            round((b / a - 1) * 100, 2) for a, b in zip(vals, vals[1:]) if a > 0]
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
        got, left = wage_years(r["fields"])
        if left or not got:
            skipped.append(r)
        for y, p in got.items():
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

CSS = """.cards{display:flex;flex-wrap:wrap;gap:12px;margin:8px 0 12px}.card{background:#fff;border:1px solid #e1e7ef;border-radius:8px;padding:10px 14px;min-width:170px}
.card .big{font-size:26px;font-weight:600;color:#0d2138}.legend .lg{margin-right:14px;font-size:13px}
.legend i{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:5px;vertical-align:-1px}
.tip{display:inline-block;position:relative;width:15px;height:15px;line-height:15px;margin-left:4px;border-radius:50%;
background:#e4edff;color:#1557d6;font-size:11px;font-weight:700;text-align:center;cursor:help;vertical-align:1px}
.tip:hover::after,.tip:focus::after{content:attr(data-tip);position:absolute;left:0;top:20px;z-index:5;width:260px;padding:8px 10px;
background:#0d2138;color:#fff;font-weight:400;font-size:12px;line-height:1.4;text-align:left;border-radius:6px;white-space:normal}
table.raises{width:auto}table.raises td,table.raises th{padding:3px 6px}
body{font:14px/1.45 Inter,system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;color:#0d2138;background:#fff;font-variant-numeric:tabular-nums}
.side{position:fixed;top:0;bottom:0;left:0;width:210px;background:#f0f5ff;border-right:1px solid #e1e7ef;padding:18px 12px;overflow-y:auto}
.side .brand{display:block;font-weight:600;font-size:15px;color:#1557d6;text-decoration:none;padding:0 10px}
.side .sub{display:block;font-size:12px;color:#56667a;padding:0 10px 10px}
.side p{margin:16px 10px 4px;font-size:13px;color:#56667a}
.side nav a{display:block;margin:1px 0;padding:5px 10px;border-radius:6px;background:none;color:#435468;font-size:14px}
.side nav a:hover{background:#e1ebff}.side nav a.on{background:#d6e4ff;color:#1557d6;font-weight:600}
.wrap{margin-left:235px}main{padding:24px 28px;max-width:1360px}
h2.title{font-size:20px;font-weight:600;margin:0 0 2px}.sub2{color:#56667a;font-size:13px;margin:0 0 16px}
.scope{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:0 0 16px}
.scope form{margin:0}.bar select,.scope select{font:inherit;padding:4px 6px;border:1px solid #d3dce8;border-radius:8px;background:#fff}
.seg{display:inline-flex;border:1px solid #d3dce8;border-radius:6px;overflow:hidden}.seg a{padding:4px 12px;color:#435468;text-decoration:none;font-size:14px}
.seg a.on{background:#dbe7ff;color:#1557d6;font-weight:600}
.pop{position:relative}.pop>summary{list-style:none;padding:4px 10px;border:1px solid #d3dce8;border-radius:8px;color:#0d2138}
.pop[open]>div{position:absolute;z-index:10;top:36px;left:0;width:min(640px,80vw);background:#fff;border:1px solid #e1e7ef;border-radius:8px;padding:12px 14px;box-shadow:0 8px 24px rgba(0,0,0,.12)}
.tabs{display:flex;gap:4px;border-bottom:1px solid #e1e7ef;margin:0 0 16px}nav.tabs a{padding:8px 14px;margin:0 0 -1px;background:none;border-radius:0;color:#56667a;text-decoration:none;border-bottom:2px solid transparent}
nav.tabs a.on{background:none;color:#1557d6;font-weight:600;border-color:#1557d6}.count{background:#edf2fa;border-radius:10px;padding:0 7px;font-size:12px;margin-left:4px}
h3.sec{font-size:15px;font-weight:600;margin:24px 0 10px}h3.sec small{font-size:13px;font-weight:400;color:#56667a;margin-left:8px}
.strip{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:1px;background:#e1e7ef;border:1px solid #e1e7ef;border-radius:8px;overflow:hidden}
.strip>*{background:#fff;padding:12px 16px;color:#0d2138;text-decoration:none}.strip a:hover{background:#f5f8ff}
.strip .mine{background:#f0f5ff}.strip .mine .big{color:#1557d6}.strip .lbl{font-size:13px;color:#435468}.strip .big{font-size:24px;font-weight:500;letter-spacing:-.02em}
a{color:#1557d6}a.btn{color:#fff}.tw td.c a{text-decoration:none}.tw td.c a:hover{text-decoration:underline}
.tw{border:1px solid #e1e7ef;border-radius:8px;overflow-x:auto;margin:0 0 8px}.tw table{border-collapse:separate;border-spacing:0}
.tw tbody tr:last-child td{border-bottom:0}.tw tbody tr:hover td{background:#f5f8ff}.tw td,.tw th{padding:7px 12px}.tw th{white-space:nowrap}
table.one td{white-space:nowrap}table.yrs td,table.yrs th{padding:7px 8px}table.yrs td.wide{min-width:140px}table.yrs details[open]{width:300px}
.muted{color:#435468}.pill{display:inline-block;padding:1px 8px;border-radius:6px;font-size:13px;font-weight:500;white-space:nowrap;background:#e9eef5;color:#435468}
.pill.below{background:#ffeedd;color:#963f00}.pill.above,.pill.acc{background:#dcf5ea;color:#08654a}.pill.src,.pill.s0{background:#e1ebff;color:#1557d6}
.pill.cl{background:#eee8fb;color:#5a3d8a}.pill.s1{background:#d9f3ef;color:#08655f}.pill.s2{background:#fde6f1;color:#9a2a68}
.cov{display:flex;align-items:center;gap:12px}.cov span{min-width:56px;text-align:right}.cov i{flex:1;min-width:80px;height:3px;border-radius:2px;background:#e1e7ef}
.cov b{display:block;height:3px;border-radius:2px;background:#5b8def}.cov .s1{background:#2fa99f}.cov .s2{background:#d9689f}
.rng{position:relative;height:14px;margin:3px 0;min-width:150px}.rng i{position:absolute;display:block}.rng .axis{left:0;right:0;top:6px;height:1px;background:#e1e7ef}
.rng .span{top:5px;height:3px;border-radius:2px;background:#a9c4f7}.rng .med{top:1px;width:2px;height:11px;margin-left:-1px;background:#435468}
.rng .dot{top:3px;width:7px;height:7px;margin-left:-4px;border-radius:50%;background:#1557d6;box-shadow:0 0 0 2px #fff}
.head{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap}
@media (max-width:800px){.side{position:static;width:auto;border-right:0}.side nav{columns:2}.wrap{margin-left:0}main{padding:16px}}
nav a{display:inline-block;padding:6px 12px;margin:0 6px 8px 0;border-radius:6px;background:#e4edff;color:#1557d6;text-decoration:none}
nav a.on{background:#1557d6;color:#fff}table{border-collapse:collapse;width:100%;background:#fff}
th,td{border-bottom:1px solid #e1e7ef;padding:8px;text-align:left;vertical-align:top}
th{background:#f5f8ff;color:#56667a;font-size:12px;font-weight:600;position:sticky;top:0}td.c{font-weight:600}
details summary{cursor:pointer;color:#1557d6}blockquote{margin:6px 0;padding:6px 10px;border-left:3px solid #a9c4f7;background:#f5f8ff;font-size:13px;white-space:pre-wrap}
.note{font-size:12px;color:#56667a}.tag{display:inline-block;background:#ffeedd;color:#963f00;border-radius:6px;padding:1px 8px;font-size:12px}
.ok{color:#08654a}.acc{color:#963f00}.cl{color:#5a3d8a}.src{color:#1557d6}.bar{margin:10px 0;display:flex;gap:12px;align-items:center;flex-wrap:wrap}
.btn{background:#1557d6;color:#fff;padding:6px 12px;border-radius:6px;text-decoration:none}.btn.ghost{background:#fff;color:#0d2138;border:1px solid #d3dce8}
.panel{background:#fff;border:1px solid #e1e7ef;border-radius:8px;padding:12px 16px;margin:0 0 14px}
.panel h2{font-size:16px;margin:6px 0}.panel h3{font-size:14px;margin:12px 0 4px}table.sum{width:auto}table.sum td,table.sum th{padding:4px 12px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:4px;margin:8px 0}.cb{font-size:14px}
button.btn{border:0;font:inherit;cursor:pointer}nav.toggle a{border-radius:16px}
tr.home td,.tw tr.home:hover td{background:#eef4ff}tr.cls th{background:#f0f5ff;text-align:left}.rl{margin:6px 0}
ins{background:#fff3a0;text-decoration:none}del{color:#a11}
td.num,th.num{text-align:right}td.ref{background:#f5f8ff}.up{color:#a11;font-size:12px}.down{color:#08654a;font-size:12px}
tr.bottom td{border-top:2px solid #1557d6}.gap{display:inline-block;padding:3px 10px;border-radius:4px;color:#fff;font-size:14px;font-weight:600}
.gap.up{background:#c0392b}.gap.down{background:#1e8449}
.env{margin-top:8px;font-size:12px;color:#08654a}.env.over{color:#a11}.meter{height:6px;background:#e1e7ef;border-radius:3px;margin-top:4px;overflow:hidden}
.meter i{display:block;height:100%;background:#1e8449}.env.over .meter i{background:#c0392b}
.ccard{min-width:300px}.trio{display:flex;gap:18px;margin:4px 0}.trio b{font-size:20px}
ol.steps{margin:6px 0;padding-left:22px}ol.steps li{margin:3px 0;font-size:14px}
.conf{display:inline-flex;align-items:flex-end;gap:2px;vertical-align:-2px}.conf i{display:block;width:4px;background:#d3dce8;border-radius:1px}
.conf i.on{background:#1557d6}.band{display:inline-block;padding:0 6px;border-radius:8px;font-size:11px;font-weight:600}
.band.on{background:#e9eef5;color:#435468}.band.below{background:#ffeedd;color:#963f00}.band.above{background:#dcf5ea;color:#08654a}
.panel.aside{opacity:.55}form.rv,details.rv{display:inline-block;margin:6px 8px 0 0;font-size:13px}form.rv .btn{padding:3px 10px}details.rv form input:not([type=hidden]),details.rv form select{width:100%;box-sizing:border-box;margin:2px 0}
footer{padding:16px 28px;font-size:12px;color:#56667a;max-width:1360px}"""


NAV = (("Prepare", (("Employee census", "/census"), ("Proposal analyzer", "/analyze"), ("Scenarios", "/scenarios"))),
       ("Compare", (("Overview", "/"), ("Topics", "/?clause=wage_increase"), ("Total compensation", "/totalcomp"))),
       ("Track", (("Peer groups", "/peers"), ("Contracts and settlements", "/contracts"), ("Search", "/search"),
                  ("Contract library", "/library"))))
# Sidebar links keep the comparison scope (type, comparators, home, like-for-like) and mark the current screen.
NAV_JS = """<script>(function(){var u=new URL(location.href),q=u.searchParams,clause=q.has('clause');
document.querySelectorAll('.side a').forEach(function(a){var h=new URL(a.href);
if(h.pathname===u.pathname&&(h.pathname!=='/'||h.searchParams.has('clause')===clause))a.classList.add('on');
if(a.dataset.scoped){['kind','home','like'].forEach(function(k){if(q.get(k))h.searchParams.set(k,q.get(k))});
q.getAll('c').forEach(function(c){h.searchParams.append('c',c)});a.href=h.pathname+h.search}});})();</script>"""


def page(title, body):
    scoped = ("/", "/?clause=wage_increase", "/totalcomp")
    side = "".join(f"<p>{sec}</p>" + "".join(
        f'<a href="{href}"{" data-scoped=1" if href in scoped else ""}>{escape(name)}</a>' for name, href in links)
        for sec, links in NAV)
    return HTMLResponse(f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)} · ContractComps</title>
<style>{CSS}</style></head><body><aside class="side"><a class="brand" href="/">ContractComps</a>
<span class="sub">Oregon community college contracts</span><nav>{side}</nav></aside><div class="wrap">
<main>{body}</main><footer>Every value links to its contract quote and page. "Machine-checked" means two model runs agree and the quote
is on the cited page with matching numbers; it is not a person's check, so confirm the clause is the right kind for your comparison.
Not legal advice. {escape(library_note())}</footer></div>{NAV_JS}</body></html>""")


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


def summary_html(a, kind, comps, clause=None):
    """Comparator averages; with a wage clause, only that clause's part."""
    who = ", ".join(comps) if comps else "all colleges"
    head = (f"<p class='note'>{escape(KINDS[kind])} · {escape(who)} · "
            f"{a['contracts']} contracts. Averages count each record (unit or group) once and use only "
            f"plain fixed figures, year by year; CPI-linked, formula and flat-dollar years are listed, not averaged.</p>")
    w = "".join(f"<tr><td>{fy(y)}</td><td><b>{v['avg']:.2f}%</b></td><td>{v['min']:g}% to {v['max']:g}%</td>"
                f"<td>{v['n']}</td></tr>" for y, v in a["wages"].items())
    wages = (f"<table class='sum'><thead><tr><th>Fiscal year</th><th>Average raise</th><th>Range</th>"
             f"<th>Records</th></tr></thead><tbody>{w}</tbody></table>" if w else "<p>No plain fixed raises.</p>")
    sk = "".join(f"<li>{escape(r['college'])} · {escape(r['unit'])} ({escape(r['group'])}): "
                 f"{escape(left_out(r))}</li>" for r in a["wages_skipped"])
    if sk:
        wages += f"<details><summary>Not averaged, in whole or for some years ({len(a['wages_skipped'])})</summary><ul class='note'>{sk}</ul></details>"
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
    parts = {"wage_increase": ("Wage increases", wages), "step_schedule": ("Step increases", steps),
             "one_time_payment": ("One-time payments", lumps), "reopener": ("Reopeners", reo)}
    body = "".join(f"<h3>{t}</h3>{h}" for k, (t, h) in parts.items() if clause in (None, k))
    return f"<details open class='panel'><summary><b>Comparator averages</b></summary>{head}{body}</details>"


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


STRONG = ("machine-checked", "accepted by a person", "centrally reviewed", "published source")
CONF_LABEL = {1: "low", 2: "fair", 3: "good", 4: "high"}


def confidence(rs):
    """1-4 bars for a comparison: more records and more of them machine-, person- or source-checked = more confidence.
    Fewer than 3 records is always low; under half strongly checked caps it at fair."""
    rs = list(rs)
    n = len(rs)
    if n < 3:
        return 1
    share = sum(check_label(r) in STRONG for r in rs) / n
    level = min(4, 2 + (n >= 5) + (share >= 0.8))
    return min(level, 2) if share < 0.5 else level


CONF_KEY = ("<b>Confidence</b> (bars), where strongly checked = checked by machine, by a person or against a published source: "
            "<b>Low</b>: under 3 records. <b>Fair</b>: 3-4 records with under 80% strongly checked, or under half strongly checked. "
            "<b>Good</b>: 5+ records or 80%+ strongly checked. <b>High</b>: 5+ records and 80%+ strongly checked.")


def confidence_html(rs):
    rs = list(rs)
    lv = confidence(rs)
    bars = "".join(f"<i style='height:{4 + 3 * k}px'{' class=on' if k < lv else ''}></i>" for k in range(4))
    why = (f"{len(rs)} record(s): {check_mix(rs)}. More records, and more of them checked by machine, a person or a published "
           f"source, give more confidence.")
    return f"<span class='conf' title='{escape(why)}' aria-label='Confidence {CONF_LABEL[lv]}'>{bars}</span> {CONF_LABEL[lv]}"


TOL = 5   # percent either side of the comparator median that counts as on target


def band(n, med):
    """'below' / 'on target' / 'above' the comparator median, with a tolerance of TOL percent either side."""
    if not med:
        return "on target" if n == med else ("above" if n > med else "below")
    gap = (n - med) / abs(med) * 100
    return "on target" if abs(gap) <= TOL else "above" if gap > 0 else "below"


def band_html(n, med):
    b = band(n, med)
    return f"<span class='band {b.split()[0]}'>{b}</span>"


def range_bar(nums, marks=()):
    """SVG box plot (lowest, 25th, median, 75th, highest) with the home college's value(s) marked as dots."""
    lo, hi = min(nums), max(nums)
    q1, med, q3 = statistics.quantiles(nums, n=4, method="inclusive") if len(nums) > 1 else (lo, lo, lo)
    W, L, R = 320, 10, 10
    x = lambda v: L + (W - L - R) * ((v - lo) / (hi - lo) if hi > lo else 0.5)
    lab = lambda v, anchor, y=14: f"<text x='{x(v):.1f}' y='{y}' font-size='10' fill='#56667a' text-anchor='{anchor}'>{v:,.4g}</text>"
    dots = "".join(f"<circle cx='{x(m):.1f}' cy='30' r='6' fill='#1557d6' stroke='#fff' stroke-width='2'><title>Marked: {m:g}</title></circle>"
                   for m in marks)
    return (f"<svg viewBox='0 0 {W} 52' role='img' aria-label='Range {lo:g} to {hi:g}, median {med:g}' style='width:100%;max-width:{W}px'>"
            f"<line x1='{x(lo):.1f}' x2='{x(hi):.1f}' y1='30' y2='30' stroke='#a9c4f7'/>"
            f"<line x1='{x(lo):.1f}' x2='{x(lo):.1f}' y1='24' y2='36' stroke='#a9c4f7'/><line x1='{x(hi):.1f}' x2='{x(hi):.1f}' y1='24' y2='36' stroke='#a9c4f7'/>"
            f"<rect x='{x(q1):.1f}' y='22' width='{max(x(q3) - x(q1), 1):.1f}' height='16' fill='#dbe7ff' stroke='#5b8def'/>"
            f"<line x1='{x(med):.1f}' x2='{x(med):.1f}' y1='20' y2='40' stroke='#435468' stroke-width='2'/>"
            f"{lab(med, 'middle')}<text x='{x(lo):.1f}' y='50' font-size='10' fill='#56667a'>{lo:,.4g}</text>"
            f"<text x='{x(hi):.1f}' y='50' font-size='10' fill='#56667a' text-anchor='end'>{hi:,.4g}</text>{dots}</svg>")


def comparator_card(label, nums, mine, rank, who="Home"):
    """Headline card for one figure and peer class: comparator median, the home value, its rank, and a range bar."""
    med = statistics.median(nums)
    vals = " / ".join(f"{n:g} {band_html(n, med)}" for _, n in mine) or "–"
    ranks = " / ".join(f"{rank(n)} of {len(nums)}" for _, n in mine) or "–"
    return (f"<div class='card ccard'><div class='note'>{escape(label)}</div><div class='trio'><div><div class='note'>Comparator median</div>"
            f"<b>{med:g}</b></div><div><div class='note'>{escape(who)}</div><b>{vals}</b></div><div><div class='note'>Rank</div><b>{ranks}</b>"
            f"</div></div>{range_bar(nums, [n for _, n in mine])}</div>")


def class_series(shown, clause, like=True):
    """[(figure, peer class, [(record, number)])]; one pooled entry per figure, with no class, when like=False."""
    out = []
    for label, vals in metrics(shown, clause):
        if not like:
            out.append((label, "", vals))
            continue
        by = {}
        for r, n in vals:
            by.setdefault(peer_class(r.get("file", ""), r.get("group", "")), []).append((r, n))
        out += [(label, cls, v) for cls, v in sorted(by.items()) if len(v) >= 2]
    return out


def topic_html(shown, clause, home=None, like=True):
    """Median, range, the home college's rank and gap, and a full ranked list for each countable figure.
    like=True ranks each peer class (faculty, academic professionals, classified; full- or part-time) on its own."""
    home = HOME if home is None else home
    out, lists, cards = [], [], []
    series = [(f"{label} · {cls}" if cls else label, v) for label, cls, v in class_series(shown, clause, like)]
    for label, vals in series:
        nums = sorted((n for _, n in vals), reverse=True)
        med = statistics.median(nums)
        rank = lambda n: 1 + sum(x > n for x in nums)
        mine = [(r, n) for r, n in vals if r["college"] == home]
        card = "<br>".join(f"{escape(r['unit'])} ({escape(r['group'])}): <b>{n:g}</b>, rank {rank(n)} "
                           f"of {len(nums)}, {n - med:+g} vs median {band_html(n, med)} <span class='note'>({check_label(r)})</span>" for r, n in mine)
        if mine:
            cards.append(comparator_card(label, nums, mine, rank, home))
        out.append(f"<tr><td>{escape(label)}</td><td><b>{med:g}</b></td><td>{nums[-1]:g} to {nums[0]:g}</td>"
                   f"<td>{len(nums)}<div class='note'>{check_mix(r for r, _ in vals)}</div></td><td>{confidence_html(r for r, _ in vals)}</td>"
                   f"<td>{card or '–'}</td></tr>")
        items = "".join(
            f"<tr{' class=home' if r['college'] == home else ''}><td>{rank(n)}</td><td>{escape(r['college'])}</td>"
            f"<td>{escape(r['unit'])} <span class='note'>{escape(r['group'])}</span></td><td><b>{n:g}</b></td><td>{check_label(r)}</td></tr>"
            for r, n in sorted(vals, key=lambda x: (-x[1], x[0]["college"])))
        lists.append(f"<details class='rl'><summary>Ranked list: {escape(label)}"
                     f"{' (' + escape(home) + ' highlighted)' if mine else ''}</summary><table class='sum'><thead><tr>"
                     f"<th>Rank</th><th>College</th><th>Unit / group</th><th>Value</th><th>How checked</th></tr></thead>"
                     f"<tbody>{items}</tbody></table></details>")
    if not out:
        return ""
    who = escape(home) if home else "Home college (pick one above)"
    used = {check_label(r) for _, vals in series for r, _ in vals}
    key = " ".join(f"<b>{k[0].upper() + k[1:]}</b>: {escape(v)}." for k, v in CHECKS.items() if k in used)
    return ("<details open class='panel'><summary><b>Across colleges</b></summary><p class='note'>Only values that are "
            "a single plain number in the field's own unit are counted (e.g. a personal-leave value given in hours is left out "
            "of a days field); tables, ranges, formulas and text fields are shown below but not counted. "
            "Rank: highest = 1; ties share a rank. Each unit or group is ranked separately"
            + (", and only against its own peer class (like-for-like)." if like else "; all classes pooled.") + f"</p><p class='note'>{key}</p>"
            + (f"<div class='cards'>{''.join(cards)}</div><p class='note'>Bar: lowest, 25th percentile, median, 75th percentile and highest "
               f"of the comparators; the blue dot is {who}. On target = within {TOL}% of the median.</p>" if cards else "") +
            "<table class='sum'><thead><tr><th>Figure</th><th>Median</th><th>Range</th><th>Records and how checked</th><th>Confidence</th>"
            f"<th>{who}: rank and gap</th></tr></thead><tbody>{''.join(out)}</tbody></table>"
            f"<p class='note'>{CONF_KEY}</p>{''.join(lists)}</details>")


VIEWS = {"summary": "Summary", "records": "Records", "missing": "Not found"}


def scope_bar(qs, keep, kind, colleges, comps, mine, base="/"):
    """One compact bar: employee type, home college, comparators (with saved peer groups) behind a pop-over."""
    seg = "".join(f'<a class="{"on" if k == kind else ""}" href="{base}?{qs(kind=k)}">{v}</a>' for k, v in KINDS.items())
    homes = "".join(f'<option value="{escape(x)}"{" selected" if x == mine else ""}>{escape(x)}</option>' for x in colleges)
    boxes = "".join(f'<label class="cb"><input type="checkbox" name="c" value="{escape(x)}"'
                    f'{" checked" if x in comps else ""}> {escape(x)}</label>' for x in colleges)
    return (f'<div class="scope"><span class="seg">{seg}</span>'
            f'<form>{keep("home")}<label>Home college <select name="home" onchange="this.form.submit()">'
            f'<option value="-">(none)</option>{homes}</select></label></form>'
            f'<details class="pop"><summary>Comparators: <b>{len(comps) or "all colleges"}</b> ▾</summary><div>'
            f'{peer_links(lambda cs: f"{base}?{qs(c=cs)}", comps)}'
            f'<form>{keep("c")}<div class="grid">{boxes}</div><button class="btn">Apply</button> '
            f'<a href="{base}?{qs(c=[])}">Clear (all colleges)</a></form></div></details></div>')


def source_link(r):
    return escape(r["source_url"]) if r.get("source_url") else f'/pdf/{escape(r["file"])}#page={escape(r["pdf_page"])}'


def standing(shown, mine, like):
    """The home college's raises, newest year first within each peer class: [(year, class, record, value, all values)]."""
    out = [(label.removeprefix("Raise % "), cls or "All units", r, n, [x for _, x in vals])
           for label, cls, vals in class_series(shown, "wage_increase", like) for r, n in vals if r["college"] == mine]
    return sorted(sorted(out, key=lambda x: x[0], reverse=True), key=lambda x: x[1])


def pts(v, sign=""):
    """Two decimals, or three when the third matters (3.175)."""
    return format(v, f"{sign}.3f").removesuffix("0")


def standing_html(lines, mine):
    top = max(max(nums) for *_, nums in lines)
    at = lambda v: f"{max(v, 0) / top * 100 if top else 0:.1f}%"
    body = ""
    for year, cls, r, n, nums in lines:
        med, lo, hi = statistics.median(nums), min(nums), max(nums)
        b = band(n, med)
        body += (f"<tr><td class='c'>{escape(cls)}</td><td class='muted'>{year}</td><td class='num'>{pts(n)}%</td><td class='num'>{pts(med)}%</td>"
                 f"<td><div class='rng' role='img' aria-label='{lo:g}% to {hi:g}%, median {med:g}%, {escape(mine)} {n:g}%'><i class='axis'></i>"
                 f"<i class='span' style='left:{at(lo)};width:{at(hi - max(lo, 0))}'></i><i class='med' style='left:{at(med)}'></i>"
                 f"<i class='dot' style='left:{at(n)}'></i></div></td>"
                 f"<td class='num'><span class='pill {b.split()[0]}'>{pts(n - med, '+')} {b}</span></td>"
                 f"<td class='num'>{1 + sum(x > n for x in nums)} of {len(nums)}</td>"
                 f"<td><a href='{source_link(r)}' target='_blank' title='{escape(source_text(r))}'>"
                 f"{'Published source' if r.get('source_url') else 'p. ' + escape(str(r['pdf_page']))}</a></td></tr>")
    return (f"<div class='tw'><table class='one'><thead><tr><th>Unit</th><th>Year</th><th class='num'>{escape(mine)}</th><th class='num'>Median</th>"
            f"<th>Range, 0% to {top:g}%</th><th class='num'>Gap, points</th><th class='num'>Rank</th><th>Source</th></tr></thead>"
            f"<tbody>{body}</tbody></table></div><p class='note'>Dot: {escape(mine)}. Line: median. Bar: lowest to highest. "
            f"On target = within {TOL}% of the median. Rank: highest = 1. Page numbers are PDF pages.</p>")


def overview(rows, colleges, kind, comps, mine, qs, keep, like=True):
    """The start screen: headline numbers, where the home college stands on raises, then every topic in one table."""
    from contractcomps.refemp import TARGET_FY
    a = averages(rows, kind, comps)
    yrs = [y for y in a["wages"] if y <= TARGET_FY]
    # the home college is always ranked, even when it isn't one of the picked comparators
    ranked = comparison(rows, "wage_increase", "", kind, comps if not comps or mine in comps else comps + (mine,))[0]
    lines = standing(ranked, mine, like) if mine else []
    cells = []
    if yrs:
        w = a["wages"][max(yrs)]
        cells.append(f'<a href="/?{qs(clause="wage_increase")}"><div class="lbl">Average raise, {fy(max(yrs))}</div>'
                     f'<div class="big">{w["avg"]:.2f}%</div><div class="note">{w["min"]:g}% to {w["max"]:g}% · {w["n"]} records</div></a>')
        cells += [f'<div class="mine"><div class="lbl">{escape(mine)} {escape(cls[0].lower() + cls[1:])}, {year}</div><div class="big">{pts(n)}%</div>'
                  f'<div class="note">Median {pts(statistics.median(nums))}% · rank {1 + sum(x > n for x in nums)} of {len(nums)}</div></div>'
                  for year, cls, _, n, nums in lines if year == fy(max(yrs))]
    cells.append(f'<div><div class="lbl">Contracts compared</div><div class="big">{a["contracts"]}</div>'
                 f'<div class="note">{escape(KINDS[kind])} · {escape(", ".join(comps)) if comps else "all colleges"}</div></div>')
    cells.append(f'<a href="/totalcomp?{urlencode({"kind": kind, "c": comps, "home": mine}, doseq=True)}">'
                 f'<div class="lbl">Total compensation</div><div class="big">Compare</div>'
                 f'<div class="note">Rank and gap for a typical employee →</div></a>')
    where = (f'<h3 class="sec">Where {escape(mine)} stands on raises<small>{"Ranked against the same type of unit" if like else "All units ranked together"}'
             f'</small></h3>{standing_html(lines, mine)}' if lines else
             "" if mine else '<p class="note">Pick a home college above to see where it stands on raises.</p>')
    topics = ""
    for i, (sec, xs) in enumerate(SECTIONS.items()):
        for x in xs:
            shown, missing = comparison(rows, x, "", kind, comps)
            n, got = a["contracts"], a["contracts"] - len(missing)
            topics += (f'<tr><td class="c"><a href="/?{qs(clause=x)}">{escape(BY_KEY[x].label)}</a></td><td><span class="pill s{i}">{escape(sec)}</span></td>'
                       f'<td class="num">{len(shown)}</td><td class="num">{len({r["college"] for r in shown})}</td>'
                       f'<td><div class="cov"><span>{got} of {n}</span><i aria-hidden="true"><b class="s{i}" style="width:{got / n * 100 if n else 0:.0f}%"></b></i></div></td></tr>')
    return (f'<h2 class="title">Overview</h2><p class="sub2">Pick a topic to compare it across colleges.</p>'
            f'{scope_bar(qs, keep, kind, colleges, comps, mine)}<div class="strip">{"".join(cells)}</div>{where}'
            f'<h3 class="sec">Topics</h3><div class="tw"><table class="one"><thead><tr><th>Topic</th><th>Group</th><th class="num">Records</th>'
            f'<th class="num">Colleges</th><th>Contracts with a record</th></tr></thead><tbody>{topics}</tbody></table></div>')


def year_cell(text):
    """Short form of a raise that isn't a plain percentage; the full wording is in the record's details."""
    short = re.sub(r"\s+(for|in each of) FY.*$|\s*\([^)]*\d{4}[^)]*\)", "", text).strip()
    if re.search(r"cpi|inflation", text, re.I):
        nums = re.findall(r"(\d+(?:\.\d+)?)\s*%", short)
        short = f"CPI {float(nums[0]):g}–{float(nums[1]):g}%" if len(nums) == 2 and not re.search("plus|additional", short, re.I) else "CPI, see details"
    elif len(short) > 18:
        short = "See details"
    return f"<span class='muted' title='{escape(text)}'>{escape(short)}</span>"


SHARE_LABEL = "Public text only, OK to share"
SHARE_HELP = ("What goes where: every Confirm or Reject stays in this copy only, unless you tick \"" + SHARE_LABEL + "\". "
              "A ticked decision can be sent to the shared contract library, where other colleges see it as coming from "
              "\"a reviewer at\" your college. It carries the contract name, the topic, confirm or reject, the quoted contract "
              "text, the page, the date and your note. Your name is never sent. Tick it only when your decision rests on the "
              "contract's own words. Only decisions on your own college's contracts can be shared; decisions on other "
              "colleges' contracts always stay in this copy, because each college speaks only for its own contracts. "
              "Leave it unticked if it depends on how your college actually applies the clause, on "
              "grievance or arbitration history, on bargaining plans, or on anything else that is not in the public text, or "
              "if your employer has not agreed that you may share work done on its time. You can switch any decision back "
              "to private later; it is then withdrawn from the library the next time this copy sends its shared decisions.")


def own_contract(file):
    """Sharing is limited to the home college's (CC_HOME) own contracts: a college speaks only for its own."""
    return bool(HOME) and contract_label(file)[0] == HOME


OVERRIDE_HELP = ("A central reviewer checked this record for every college. You can reject it or correct one value for this "
                 "copy only: your change stays here, is not sent anywhere, and is kept when the library updates. A corrected "
                 "value must appear in the quoted contract text. You can go back to the central version at any time.")


def share_box():
    return (f'<label class="note" title="{escape(SHARE_HELP)}"><input type="checkbox" name="share" value="yes"> '
            f'{SHARE_LABEL}</label>')


def review_buttons(r, request, back):
    """Confirm / reject for a signed-in reviewer, on records no person has decided yet; on a decision a person made
    in this copy, whether it is shared or private, with a switch."""
    if request.state.role != "reviewer":
        return ""
    ids = "".join(f'<input type="hidden" name="{k}" value="{escape(r[k])}">' for k in ("file", "clause", "group"))
    ids += f'<input type="hidden" name="back" value="/?{escape(back)}">'
    fp = f'<input type="hidden" name="quote_fp" value="{escape(r.get("quote_fp", ""))}">'
    if r.get("decision_source") == "local":
        shared = r.get("share") == "yes"
        out = ""
        if r.get("central_now"):
            out += (f"<div class='note'>Changed on this copy only. The central version is {escape(r['central_now'])}.</div>"
                    + ("<div class='note' style='color:#a11'>The central version has changed since this copy changed it. "
                       "Compare the two, then keep yours or go back to the central version.</div>" if r.get("central_changed") else "")
                    + f'<form method="post" action="/review/undo" class="rv">{ids}{fp}'
                      f'<button class="btn ghost">Go back to the central version</button></form>')
        if not own_contract(r["file"]):
            return out + "<span class='note'>Private: another college's contract, so this decision stays in this copy.</span>"
        return out + (f'<form method="post" action="/review/share" class="rv">{ids}{fp}'
                      f'<input type="hidden" name="share" value="{"" if shared else "yes"}"><span class="note">'
                      + ("Shared: public text only, may go to the library. " if shared else "Private: stays in this copy. ")
                      + f'</span><button class="btn ghost" title="{escape(SHARE_HELP)}">'
                      + ("Keep private" if shared else "Mark OK to share") + "</button></form>")
    if r.get("decision_source") == "central":
        opts = "".join(f"<option value='{k}'>{escape(nice(k))}</option>" for k in field_keys(r["clause"]))
        return (f'<details class="rv"><summary>Change on this copy</summary><p class="note">{escape(OVERRIDE_HELP)}</p>'
                f'<form method="post" action="/review">{ids}<input type="hidden" name="decision" value="reject">'
                f'<input name="note" required placeholder="Why (required)" size="28"> <button class="btn ghost">Reject here</button></form>'
                f'<form method="post" action="/review">{ids}<input type="hidden" name="decision" value="correct">'
                f'<select name="field" aria-label="Field">{opts}</select> <input name="value" required placeholder="Correct value" size="12"> '
                f'<input name="note" required placeholder="Why (required)" size="20"> <button class="btn ghost">Correct here</button></form></details>')
    if r["final"] not in ("ok", "claude_accepted"):
        return ""
    share = share_box() if own_contract(r["file"]) else ""
    return (f'<form method="post" action="/review" class="rv">{ids}<input type="hidden" name="decision" value="accept">'
            f'<button class="btn" title="Saved as confirmed by {escape(request.state.user)} with the date">Confirm</button> '
            f'{share}</form>'
            f'<details class="rv"><summary>Reject</summary><form method="post" action="/review">{ids}'
            f'<input type="hidden" name="decision" value="reject"><input name="note" required placeholder="Why (required)" size="28"> '
            f'{share} <button class="btn ghost">Reject</button></form></details>')


@app.post("/review")
async def review(request: Request):
    """A signed-in reviewer's decision on one record, saved to reviews.csv under their name. It is tied to the
    record's current quote (fingerprint), so a later re-extraction with a different quote goes back for review."""
    if request.state.role != "reviewer":
        raise HTTPException(403, "Only a signed-in reviewer can confirm or reject records")
    form = await request.form()
    decision = str(form.get("decision") or "")
    note = str(form.get("note") or "").strip()[:500]
    if decision not in rv.DECISIONS + ("correct",) or (decision in ("reject", "correct") and not note):
        raise HTTPException(400, "Choose confirm, or reject or correct with a reason")
    key = tuple(str(form.get(k) or "") for k in ("file", "clause", "group"))
    r = next((x for x in load() if (x["file"], x["clause"], x["group"]) == key and (
        x.get("decision_source") == "central" or (x["final"] in ("ok", "claude_accepted") and not x.get("decision_source")))), None)
    if not r or (decision == "correct" and r.get("decision_source") != "central"):
        raise HTTPException(404, "No undecided or centrally reviewed record with that contract, clause and group")
    central_seen = f"{'accepted' if r['final'] == 'accepted' else 'rejected'} {r.get('review_date', '')}".strip() \
        if r.get("decision_source") == "central" else ""
    if decision == "correct":
        field, value = str(form.get("field") or ""), str(form.get("value") or "").strip()[:200]
        missing = verify_numbers(value) - verify_numbers(r["quote"])
        if field not in field_keys(r["clause"]) or not value or missing or (
                not verify_numbers(value) and value.lower() not in r["quote"].lower()):
            raise HTTPException(400, "The corrected value must appear in the quoted contract text"
                                + (f" ({', '.join(sorted(missing))} is not in it)" if missing else ""))
        lp = local_fixes_path()
        new = not lp.exists()
        with open(lp, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=["file", "clause", "group", "field", "value", "note", "quote_fp", "reviewer", "date"])
            if new:
                w.writeheader()
            import datetime as _dt
            w.writerow({"file": r["file"], "clause": r["clause"], "group": r["group"], "field": field, "value": value, "note": note,
                        "quote_fp": rv.fingerprint(r["quote"]), "reviewer": request.state.user, "date": _dt.date.today().isoformat()})
        note = f"{nice(field)} corrected from {show(r['fields'].get(field))} to {value} on this copy: {note}"
        decision = "accept"
    import datetime
    rv.ensure_group_column(REVIEWS)
    new = not REVIEWS.exists()
    with open(REVIEWS, "a", newline="", encoding="utf-8-sig" if new else "utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=rv.FIELDS)
        if new:
            w.writeheader()
        w.writerow({"file": r["file"], "clause": r["clause"], "decision": decision, "quote_fp": rv.fingerprint(r["quote"]),
                    "pdf_page": r["pdf_page"], "reviewer": request.state.user, "date": datetime.date.today().isoformat(),
                    "note": note, "quote": r["quote"], "group": r["group"],
                    "share": "yes" if form.get("share") == "yes" and own_contract(r["file"]) else "",
                    "central_seen": central_seen})
    return RedirectResponse(_safe_back(str(form.get("back") or "/")), status_code=303)


@app.post("/review/undo")
async def review_undo(request: Request):
    """Drop this copy's decision and corrections on one record, so the central version applies again."""
    if request.state.role != "reviewer":
        raise HTTPException(403, "Only a signed-in reviewer can change review decisions")
    form = await request.form()
    f, cl, g, fp = (str(form.get(k) or "") for k in ("file", "clause", "group", "quote_fp"))
    if not rv.remove(REVIEWS, f, cl, g, fp):
        raise HTTPException(404, "No decision in this copy with that contract, clause, group and quote")
    lp = local_fixes_path()
    if lp.exists():
        cols, rows = rv._read(lp)
        rv._write(lp, cols, [c for c in rows if (c["file"], c["clause"], c["group"], c.get("quote_fp")) != (f, cl, g, fp)])
    return RedirectResponse(_safe_back(str(form.get("back") or "/")), status_code=303)


@app.post("/review/share")
async def review_share(request: Request):
    """Switch a person's decision in this copy between private and "public text only, OK to share"."""
    if request.state.role != "reviewer":
        raise HTTPException(403, "Only a signed-in reviewer can change whether a decision is shared")
    form = await request.form()
    args = [str(form.get(k) or "") for k in ("file", "clause", "group", "quote_fp")]
    if form.get("share") == "yes" and not own_contract(args[0]):
        raise HTTPException(400, "Only decisions on your own college's contracts can be shared")
    if not REVIEWS.exists() or not rv.set_share(REVIEWS, *args, form.get("share") == "yes"):
        raise HTTPException(404, "No decision by a person in this copy with that contract, clause, group and quote")
    return RedirectResponse(_safe_back(str(form.get("back") or "/")), status_code=303)


@app.get("/", response_class=HTMLResponse)
def home(request: Request, clause: str = Query(""), payment_type: str = "", kind: str = "",
         c: list[str] = Query(default=[]), home: str = "", like: str = "1", view: str = "summary"):
    if clause and clause not in CLAUSES:
        raise HTTPException(404, "Unknown clause")
    if view not in VIEWS:
        raise HTTPException(404, "Unknown view")
    if payment_type and payment_type not in PAYMENT_TYPE_NOTES:
        raise HTTPException(404, "Unknown payment type")
    rows, colleges, comps = scope(kind, c)
    if home and home != "-" and home not in colleges:
        raise HTTPException(404, "Unknown college")
    mine = "" if home == "-" else (home or HOME)   # "-" = no home college, even when CC_HOME is set
    qs = lambda **kw: urlencode({"clause": clause, "kind": kind, "payment_type": payment_type, "c": comps,
                                 "home": home, "like": like, "view": view, **kw}, doseq=True)
    state = [("clause", clause), ("kind", kind), ("payment_type", payment_type), ("home", home), ("like", like),
             ("view", view)] + [("c", x) for x in comps]
    keep = lambda own: "".join(f'<input type="hidden" name="{k}" value="{escape(v)}">' for k, v in state if k != own)   # a form resets only its own field
    if not clause:
        return page("Overview", alert_banner() + overview(rows, colleges, kind, comps, mine, qs, keep, like != "0"))

    shown, missing = comparison(rows, clause, payment_type, kind, comps)
    keys = field_keys(clause)
    topics = "".join(f'<optgroup label="{escape(sec)}">' + "".join(
        f'<option value="{x}"{" selected" if x == clause else ""}>{escape(BY_KEY[x].label)}</option>' for x in xs)
        + "</optgroup>" for sec, xs in SECTIONS.items())
    picker = (f'<form>{keep("clause")}<select name="clause" onchange="this.form.submit()" aria-label="Topic">'
              f'{topics}</select></form>')
    actions = (f'<a class="btn ghost" href="/export.docx?{qs()}">Export to Word</a> '
               f'<a class="btn" href="/brief.docx?{qs()}">Negotiation brief (Word)</a>')
    if clause == "one_time_payment":
        opts = "".join(f'<option value="{t}"{" selected" if t == payment_type else ""}>{nice(t)}</option>'
                       for t in PAYMENT_TYPE_NOTES)
        picker += (f'<form>{keep("payment_type")}<label>Payment type <select name="payment_type" '
                   f'onchange="this.form.submit()"><option value="">All</option>{opts}</select></label></form>')
    tabs = "".join(f'<a class="{"on" if k == view else ""}" href="/?{qs(view=k)}">{v}'
                   + (f'<span class="count">{n}</span>' if (n := {"records": len(shown), "missing": len(missing)}.get(k)) is not None else "")
                   + "</a>" for k, v in VIEWS.items())
    sec = next(s_ for s_, xs in SECTIONS.items() if clause in xs)
    top = (f'<div class="head"><div><span class="pill s{list(SECTIONS).index(sec)}">{escape(sec)}</span>'
           f'<h2 class="title">{escape(BY_KEY[clause].label)}</h2></div><div class="bar">{actions}</div></div>'
           f'<div class="bar">{picker}</div>{scope_bar(qs, keep, kind, colleges, comps, mine)}<nav class="tabs">{tabs}</nav>')

    if view == "summary":
        # the home college is always ranked, even when it isn't one of the picked comparators
        ranked = shown if not comps or mine in comps else comparison(rows, clause, payment_type, kind, comps + (mine,))[0]
        body = ((summary_html(averages(rows, kind, comps), kind, comps, clause) if clause in SECTIONS["Wages"] else "")
                + (schedules_html(rows, kind, comps) if clause == "step_schedule" else "")
                + like_toggle(f"/?{qs(like='')}", like)
                + (topic_html(ranked, clause, mine, like != "0")
                   or f"<p class='note'>No single-number figures to rank for this topic. See <a href='/?{qs(view='records')}'>Records</a>.</p>"))
    elif view == "records":
        shown = sorted(shown, key=lambda r: r["college"] != mine)   # home college first, highlighted
        wages = clause == "wage_increase"   # one column per year; the contract's own wording is in each record's details
        by_year = [wage_years(r["fields"]) for r in shown] if wages else []
        years = sorted({y for out, left in by_year for y in [*out, *(y for ys, _ in left for y in ys)]})
        head = "".join(f"<th class='num'>{fy(y)}</th>" for y in years) if wages else "".join(f"<th>{nice(k)}</th>" for k in keys)
        if clause == "one_time_payment":
            head = "<th>Payment type</th>" + head
        body_rows = []
        for i, r in enumerate(shown):
            more, cite = "", source_text(r)
            if wages:
                out, left = by_year[i]
                cells = "".join("<td class='num'>" + (f"{pts(out[y])}%" if y in out else
                                "<br>".join(year_cell(s) for ys, s in left if y in ys) or "–") + "</td>" for y in years)
                if years and not out and not any(ys for ys, _ in left):   # nothing ties to a year: the wording runs across the year columns
                    loose = "; ".join(s for _, s in left) or show(r["fields"].get("amount_type"))
                    cells = f"<td class='muted' colspan='{len(years)}'>Not set out by year: {escape(loose)}</td>"
                cite = "Source" if r.get("source_url") else f"PDF p. {r['pdf_page']}"
                more = f"<div class='note'>{escape(source_text(r))}</div>"
                more += "".join(f"<div class='note'><b>{nice(k)}</b>: {escape(show(r['fields'].get(k)))}</div>" for k in keys)
            else:
                cells = "".join(f"<td>{escape(show(r['fields'].get(k)))}</td>" for k in keys)
            if clause == "one_time_payment":
                cells = (f'<td><span class="tag">{escape(nice(r["payment_type"] or "other"))}</span>'
                         f'<div class="note">{escape(r["payment_type_note"])}</div></td>') + cells
            label = check_label(r)
            cls = {"accepted by a person": "acc", "centrally reviewed": "acc", "Claude-reviewed": "cl", "Claude page check": "cl", "published source": "src"}.get(label, "")
            body_rows.append(
                f'<tr{" class=home" if r["college"] == mine else ""}><td class="c">{escape(r["college"])}</td><td class="wide">{escape(r["unit"])}'
                f'<div class="note">{escape(r["group"])}</div></td>{cells}'
                f'<td><details><summary>{escape(cite)}</summary>{more}<blockquote>{escape(r["quote"])}</blockquote>'
                f'<a href="{source_link(r)}" target="_blank">{"Open source" if r.get("source_url") else "Open PDF at this page"}</a>'
                f'<div class="note">{escape(status_text(r))}</div></details>'
                f'<span class="pill {cls}" title="{escape(status_text(r))}">{label[0].upper() + label[1:]}</span>{review_buttons(r, request, qs())}</td></tr>')
        body = ((f"<details class='note'><summary>Sharing your review decisions: what goes where</summary><p>{escape(SHARE_HELP)}</p>"
                 "</details>" if request.state.role == "reviewer" else "")
                + f"<div class='tw'><table{' class=yrs' if wages else ''}><thead><tr><th>College</th><th>Unit / group</th>{head}<th>Source and check</th></tr></thead>"
                f"<tbody>{''.join(body_rows)}</tbody></table></div>"
                + ("<p class='note'>CPI means the raise follows inflation, between the two limits where the contract sets them. A dash means the record "
                   "gives no figure for that year. Open a source for the contract's own wording, dates and conditions.</p>" if wages else ""))
    else:
        gaps = "".join(f"<li>{escape(' · '.join(contract_label(f)))}</li>" for f in missing)
        body = ("<p class='note'>Not found in the contract, rejected on review, or not yet checked. Nothing is guessed.</p>"
                + (f"<ul>{gaps}</ul>" if gaps else "<p>Every contract in scope has a record for this topic.</p>"))
    return page(BY_KEY[clause].label, f"{alert_banner()}{top}{body}")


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


PTO_PIECES = ("holiday_days", "vacation_days", "personal_days", "closure_days")


def paid_time_off(path=data_path("paid_time_off.csv")):
    """Page-checked paid days off for the reference employee: {(file, ranked_as): row}. A blank piece = not found."""
    if not Path(path).exists():
        return {}
    return {(r["file"], r.get("ranked_as", "")): r for r in csv.DictReader(open(path, encoding="utf-8-sig"))}


def pto_figures(row, salary):
    """(paid days off, effective hourly value, pieces not found). Days and hourly are None while a piece is missing:
    a missing piece is flagged, never counted as zero. Hourly = salary / (annual hours - paid days off x hours per day),
    with hours_per_day from the row or annual hours / 260; no hourly when annual hours are not stated."""
    if not row:
        return None, None, ["no paid-time-off record"]
    missing = [k.replace("_days", "") for k in PTO_PIECES if not (row.get(k) or "").strip()]
    if missing:
        return None, None, missing
    days = sum(float(row[k]) for k in PTO_PIECES)
    if not (row.get("annual_hours") or "").strip():   # contract states work days but not hours: days still count
        return days, None, []
    hours = float(row["annual_hours"])
    per_day = float(row.get("hours_per_day") or 0) or hours / 260   # a 2,080-hour year is 260 days of 8 hours
    return days, round(salary / (hours - days * per_day), 2), []


def premiums(path=data_path("premiums.csv")):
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
    terms, notes = {}, [f"Salary: median step, {s_how}" if salary is not None else
                        f"Salary: {s_how}, entry and maximum only (no steps), so no median step" if pts else f"Salary: {s_how}"]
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
    if salary is None:   # a range-only schedule still shows its entry and top, unranked
        return ({"missing": ["median_step_salary"], "points": pts, **years} if pts else None), notes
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
def totalcomp(kind: str = "", c: list[str] = Query(default=[]), home: str = "", like: str = "1", step: str = "0"):
    rows, colleges, comps = scope(kind, c)
    if home and home != "-" and home not in colleges:
        raise HTTPException(404, "Unknown college")
    mine = "" if home == "-" else (home or HOME)
    step = max(0, min(int(step) if step.strip().isdigit() else 0, 60))   # the form sends step= when the box is blank
    done, partial, gaps, totals, med = ranking(rows, kind, comps, mine, like != "0")
    money_ = lambda v: f"${v:,.0f}" if v is not None else "–"
    fyl = lambda y: refemp.fy_label(y) if y else "?"
    how = lambda notes: ("<details><summary>How</summary><ul class='note'>"
                         + "".join(f"<li>{escape(n)}</li>" for n in notes) + "</ul></details>")

    def years(cst):
        p, h = cst.get("pay_year"), cst.get("health_year")
        warn = " ⚠ years differ" if p and h and abs(p - h) >= 2 else ""
        return f"pay {fyl(p)}<br>health {fyl(h) if h else 'not recorded'}{warn}"

    pto = paid_time_off()
    for f, cst, notes, unit in done:
        g = unit.rpartition(" (")[2].rstrip(")") if " (" in unit else ""
        row = pto.get((f, g)) or pto.get((f, ""))
        cst["pto_days"], cst["hourly"], cst["pto_missing"] = pto_figures(row, cst["salary"])
        if row:
            notes.append(f"Paid days off: " + ", ".join(f"{k.replace('_days', '')} {row[k] or 'not found'}" for k in PTO_PIECES)
                         + f"; {row['annual_hours']} standard hours a year; {row.get('basis', '')} (PDF pages {row.get('pages', '')})")
    for k in ("pto_days", "hourly"):
        for f, cst, _, _ in done:
            vs = [c[k] for _, c, _, _ in done if c["peer_class"] == cst["peer_class"] and c[k] is not None]
            cst[k + "_rank"] = f" ({1 + sum(v > cst[k] for v in vs)} of {len(vs)})" if cst[k] is not None else ""
    pto_cell = lambda cst: (f"{cst['pto_days']:g}<span class='note'>{cst['pto_days_rank']}</span>" if cst["pto_days"] is not None
                            else f"<span class='note'>not counted: {escape(', '.join(cst['pto_missing']))}</span>")
    hourly_cell = lambda cst: (f"${cst['hourly']:,.2f}<span class='note'>{cst['hourly_rank']}</span>" if cst["hourly"] is not None else "–")
    head = lambda cls: (f"<tr class='cls'><th colspan='12'>{escape(cls)}</th></tr>")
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
            f"<td>{pto_cell(cst)}</td><td>{hourly_cell(cst)}</td>"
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
    peer_nav = peer_links(lambda cs: f"/totalcomp?{q(c=cs)}", comps)
    return page("Total compensation", f"""<nav class='toggle'>{toggle}</nav>{peer_nav}<p><a href="/?{urlencode({"kind": kind, "c": comps, "home": home}, doseq=True)}">Back to comparisons</a></p>
{like_toggle(f"/totalcomp?{q(like='')}", like)}
<div class='panel'><h2>Total compensation: reference employee</h2><p class='note'>One full-time employee at the median step of each
contract's salary schedule, with family health coverage. Total = salary + the college's family health contribution (12 months) +
PERS pickup. Employer PERS rates, payroll taxes and paid time off are left out: they are not contract terms. Pay comes from
each contract's latest schedule year up to {refemp.fy_label(refemp.TARGET_FY)}; health comes from the latest dated plan year
recorded for it. The Years column shows both, and flags a gap of two years or more. Contracts missing a piece are listed below,
not ranked. Rank: highest = 1, within each peer class when like-for-like is on.</p>
<table><thead><tr><th>Rank</th><th>College</th><th>Contract</th><th>Salary (median step)</th><th>Family health</th><th>PERS pickup</th>
<th>Total</th><th>vs class median</th><th>Paid days off</th><th>Effective hourly</th><th>Years</th><th>Source</th></tr></thead><tbody>{''.join(body)}</tbody></table>
<p class='note'>The total is cash only. Paid days off = holidays + vacation (at the reference employee's years of service) +
personal days + extra paid closure days (such as paid summer days), each from a cited contract page; a contract with a piece not
found is flagged, not counted as zero. Effective hourly = median-step salary / (standard annual hours - paid days off x hours per
day), so more paid days off shows as a higher real rate. Both are ranked within the class.</p>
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
    if name not in known:  # only files the data names, never arbitrary paths
        raise HTTPException(404, "Not found")
    if path.is_file():
        return FileResponse(path, media_type="application/pdf")
    # Hosted copies ship without the PDFs: send the reader to the college's public copy (the browser keeps #page=).
    url = next((m["url"] for m in _manifest() if contract_file(m["college"], m["unit"]) + ".pdf" == name), "")
    if not url.startswith("https://"):
        raise HTTPException(404, "Not found")
    return RedirectResponse(url, status_code=307)


def word_disclaimer(doc):
    """The page footer's caution, in a Word file: once in the text and on every page."""
    doc.add_paragraph('"Machine-checked" means two model runs agree and the quote is on the cited page with matching numbers; '
                      "it is not a person's check, so confirm the clause is the right kind for your comparison. Not legal advice.")
    doc.sections[0].footer.paragraphs[0].text = "ContractComps. Not legal advice."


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
                      "Each entry gives the contract quote and its PDF and printed page.")
    word_disclaimer(doc)
    doc.add_heading("Comparator averages", 2)
    doc.add_paragraph("Averages count each record once and use only plain fixed figures, year by year; CPI-linked, "
                      "formula and flat-dollar years are not averaged.")
    for y, v in a["wages"].items():
        doc.add_paragraph(f"Wage increase {fy(y)}: average {v['avg']:.2f}% ({v['n']} records, "
                          f"{v['min']:g}% to {v['max']:g}%)", style="List Bullet")
    if a["wages_skipped"]:
        doc.add_paragraph("Wage terms not averaged: " + "; ".join(
            f"{r['college']} {r['unit']} ({r['group']}): {left_out(r)}" for r in a["wages_skipped"]))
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


@lru_cache(maxsize=None)   # 27-odd contracts; reading a PDF takes seconds, so keep them all
def contract_pages(file):
    """Page text of a contract PDF, kept on disk (pdfs/.pages/) so a restart doesn't re-read every PDF.
    The saved copy is used only while the PDF's size and date are unchanged."""
    from contractcomps.pdftext import read_pages
    path = HERE / "pdfs" / file
    st = path.stat()
    saved = HERE / "pdfs" / ".pages" / (file + ".json")
    stamp = [st.st_size, st.st_mtime]
    if saved.is_file():
        try:
            d = json.loads(saved.read_text(encoding="utf-8"))
            if d["stamp"] == stamp:
                return d["pages"]
        except (ValueError, KeyError):
            pass   # unreadable copy: read the PDF again
    pages = read_pages(path)
    saved.parent.mkdir(exist_ok=True)
    saved.write_text(json.dumps({"stamp": stamp, "pages": pages}), encoding="utf-8")
    return pages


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


def trace_html(rep):
    """'How this was found': the steps behind the report, in order, so a reader can check the sources before using it."""
    from contractcomps import risk
    steps = [("Read the proposal", f"{len(rep['pages'])} page(s), {len(rep['text'].split()):,} words: {rep['name']}")]
    steps += [("Compared with an earlier version", f"{r['against']}: {r['added']} words added, {r['deleted']} deleted")
              for r in rep["redlines"]] or [("Compared with an earlier version", "none given")]
    found = [BY_KEY[x].label for x in rep["clauses"] if x in BY_KEY] + rep["terms"]
    steps.append(("Recognized what it is about", ", ".join(found) if found else "nothing recognized, so no comparison was made"))
    steps += [("Looked up comparable contracts", f"{b['title']}: {len(b['rows'])} contract record(s), each with its quote and page")
              for b in rep["comparisons"]]
    steps.append(("Checked the risk rules", f"{len(risk.RULES)} rules ({analyzer.SIDE} side), {len(rep['risks'])} matched"))
    c = rep["cost"]
    steps.append(("Costed it", f"workbook sheet '{c['sheet']}', {len(c['items'])} line item(s)" if c and c.get("items")
                  else "no costing workbook given (an employee census can be used below)"))
    cn = rep["counters"] or {}
    if cn.get("options"):
        checks = [ch for o in cn["options"] for ch in o["checks"]]
        ok = sum(ch["status"] == "verified" for ch in checks)
        steps.append(("Drafted counter options", f"{len(cn['options'])} option(s); {ok} of {len(checks)} borrowed quote(s) found on "
                      f"their cited page" + ("" if ok == len(checks) else ": check the ones marked before using them")))
    items = "".join(f"<li><span class='ok'>&#10003;</span> <b>{escape(a)}</b>: {escape(b)}</li>" for a, b in steps)
    return (f"<details class='panel trace'><summary><b>How this was found</b> ({len(steps)} steps)</summary>"
            f"<ol class='steps'>{items}</ol><p class='note'>Nothing here is guessed: each comparison row and counter citation below "
            f"opens its quote and page.</p></details>")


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
            f"<div class='panel{' aside' if o.get('decision') == 'aside' else ''}'><h3>Option {k}: {escape(o.get('title', ''))}"
            + (f" <span class='band {'on' if o['decision'] == 'use' else 'below'}'>{DECISIONS[o['decision']]}</span>" if o.get("decision") else "")
            + f"</h3><blockquote>{escape(o.get('language', ''))}</blockquote>"
            f"<details><summary>Changes from the proposal (tracked)</summary><div class='rl'>"
            f"{_redline_html(analyzer.rl.redline(analyzer.rl.words(rep['text']), analyzer.rl.words(o.get('language', ''))))}</div></details>"
            f"<form method='post' action='/analyze/{token}/counters/decide' class='bar'><input type='hidden' name='option' value='{k}'>"
            f"<button class='btn' name='decision' value='use'>Use this option</button><button class='btn' name='decision' value='aside'>Set aside</button>"
            + ("<button class='btn' name='decision' value=''>Undo</button>" if o.get("decision") else "") + "</form>"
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
{precedent_picker([t for t in terms.split(',') if t])}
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
{trace_html(rep)}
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
    # precedent picker: leave out the contracts it showed that were unticked (contracts it didn't show stay in)
    unticked = sorted(set(map(str, form.getlist("shown_precedent"))) - set(map(str, form.getlist("precedent"))))
    comps = [q for q in comps if q["contract"] not in unticked]
    if not comps:
        rep["counters"] = {"error": "No comparable contract language for those terms" + (" in the contracts left ticked" if unticked else "")
                           + ", so nothing to draft from."}
        return RedirectResponse(f"/analyze/{token}", status_code=303)
    article = str(form.get("article") or rep["article"])
    if chat:
        from contractcomps.drafting import chat_prompt
        rep["counters"] = {"prompt": chat_prompt(article, rep["text"], comps), "terms": terms, "unticked": unticked}
        return RedirectResponse(f"/analyze/{token}#counters", status_code=303)
    try:
        llm = instance.get_llm("counter drafts", LLM)
        rep["counters"] = {"options": draft(llm, article, rep["text"], comps, phase4.pages_lookup(comps))}
    except Exception as e:   # no key, cap reached, network, or an unusable reply: say so, never showing the key
        rep["counters"] = {"error": "Drafting failed: " + instance.redact(e)}
    return RedirectResponse(f"/analyze/{token}", status_code=303)


@app.post("/analyze/{token}/counters/decide")
async def analyze_counters_decide(token: str, request: Request):
    """Mark a counter option as used or set aside (held with the report in memory, like everything else on it)."""
    rep = _report(token)
    form = await request.form()
    opts = (rep.get("counters") or {}).get("options") or []
    try:
        o = opts[int(str(form.get("option") or "")) - 1]
    except (ValueError, IndexError):
        raise HTTPException(404, "No such option")
    d = str(form.get("decision") or "")
    o["decision"] = d if d in DECISIONS else ""
    return RedirectResponse(f"/analyze/{token}#counters", status_code=303)


DECISIONS = {"use": "Using this", "aside": "Set aside"}


def precedent_picker(terms):
    """Checkboxes, all ticked, for each contract whose language the drafts would borrow from."""
    import phase4
    by = {}
    for q in phase4.comparators(terms, str(HERE / "phase3_results.csv")):
        by.setdefault(q["contract"], []).append(q)
    if not by:
        return "<p class='note'>No comparable contract language for these terms yet.</p>"
    name = lambda f: " · ".join(contract_label(f)) if "_CC_" in f else f
    boxes = "".join(f"<label class='cb'><input type='checkbox' name='precedent' value='{escape(f)}' checked> {escape(name(f))} "
                    f"<input type='hidden' name='shown_precedent' value='{escape(f)}'><span class='note'>({len(qs)} quote(s), PDF page(s) {escape(', '.join(sorted({str(q['pdf_page']) for q in qs})))})</span></label>"
                    for f, qs in sorted(by.items()))
    return (f"<details class='panel'><summary><b>Precedent</b>: {len(by)} contract(s) the drafts may borrow from</summary>"
            f"<p class='note'>Untick any contract you don't want used, e.g. a unit "
            f"that isn't comparable. Every borrowed quote is still checked against its page.</p><div class='grid'>{boxes}</div></details>")


@app.post("/analyze/{token}/counters/paste")
async def analyze_counters_paste(token: str, request: Request):
    """Checks a chatbot's pasted answer exactly as a paid call's answer is checked: every quote against its page."""
    import phase4
    from contractcomps.drafting import parse_reply
    rep = _report(token)
    cn = rep.get("counters") or {}
    form = await request.form()
    comps = phase4.comparators(cn.get("terms") or [], str(HERE / "phase3_results.csv"))
    comps = [q for q in comps if q["contract"] not in (cn.get("unticked") or [])]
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
FY_MONTHS = ["July", "August", "September", "October", "November", "December", "January", "February", "March", "April", "May", "June"]   # form order, July first; MONTHS above is calendar order for fiscal_years()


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
<p>Costing screens need the costing passphrase.{tip('passphrase')}</p>{f"<p style='color:#a11'>{escape(error)}</p>" if error else ""}
<input type='password' name='passphrase' autocomplete='off' title='{escape(TIPS["passphrase"])}'> <button class='btn'>Unlock</button></form>""")
    err = f"<p class='panel' style='color:#a11'>{escape(error)}</p>" if error else ""
    from contractcomps.library import rates_for
    rates_year, rates_pre = rates_for(HERE, HOME) if HOME else (None, "")
    rates_note = (f"<p class='note'>Prefilled from the contract library ({escape(HOME)}, plan year {escape(rates_year)}; "
                  f"{escape(library_note())}). Change any line as needed: your changes stay in this copy, in memory only.</p>"
                  if rates_year else "")
    costs = cs.employer_costs(_public("employer_costs.csv"))
    rates_pre = cs.add_statutory(rates_pre, costs)
    rates_note += ("<p class='note'>Social Security, Medicare, Paid Leave Oregon and the Workers' Benefit Fund are filled in from published "
                   "rates. Fill in your own PERS, unemployment and workers' comp rates; a line left blank is not costed and is listed as a warning. "
                   "Add a row for any other cost.</p>" + employer_cost_table(costs))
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
<p>Paste each tab from your spreadsheet (select all cells, copy, paste), or upload the filled template (.xlsx).
<a href='/census/template.xlsx'>Download the blank template</a> (Census, Snapshot, Rates and Unit rules tabs, with a column guide).</p>
<p>Template file{tip('workbook')} <input type='file' name='workbook' accept='.xlsx' title='{escape(TIPS["workbook"])}'></p>
<p>Snapshot date{tip('snapshot_date')} <input name='snapshot_date' placeholder='YYYY-MM-DD' size='12'> fiscal year{tip('fiscal_year')} <input name='fiscal_year'
placeholder='2026-27' size='8'> source{tip('source_report')} <input name='source_report' size='40'> (ignored when the upload has a Snapshot tab)</p>
<h3>Census tab{tip('census_tab')}</h3><textarea name='census' rows='6' style='width:100%' autocomplete='off' title='{escape(TIPS["census_tab"])}'></textarea>
<h3>Rates tab{tip('rates')}</h3>{rates_note}<textarea name='rates' rows='4' style='width:100%' title='{escape(TIPS["rates"])}'>{escape(rates_pre)}</textarea>
<h3>Unit rules tab{tip('rules')}</h3><textarea name='rules' rows='3' style='width:100%' title='{escape(TIPS["rules"])}'></textarea>
<button class='btn'>Load census</button></form>""")


@app.get("/census/template.xlsx")
def census_template():
    return Response(cs.template_xlsx(cs.employer_costs(_public("employer_costs.csv"))), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": "attachment; filename=Census_Template_blank.xlsx"})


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
    try:
        p = _profile(g("census"))
        if p["errors"]:
            raise ValueError("That census has errors; fix and reload it on the Employee census screen")
        years, levers = _levers(g)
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
    raise_inputs = tip("raise") + " " + " ".join(f"year {y} <input name='raise{y}' size='4' value='{s['raises'][y - 1]:g}' >%" if y <= len(s["raises"])
                            else f"year {y} <input name='raise{y}' size='4'>%" for y in range(1, 5))
    month_opts = "".join(f"<option value='{(k + 6) % 12 + 1}'>{m}</option>" for k, m in enumerate(FY_MONTHS))
    return out + with_tips(f"""<form class='panel' method='post' action='/analyze/{token}/census'><h3>Cost against the employee census</h3>
<p class='note'>Pre-filled from the proposal's figures where it names raises or a one-time payment. Check them: nothing is costed
until you press Cost. Year 1 is the census fiscal year; steps move as usual in the baseline and the proposal.</p>
<p>Census{tip('census')} <select name='census'>{opts}</select> years{tip('years')} <input name='years' size='2' value='{max(1, len(s['raises']))}'></p>
<p>Raise: {raise_inputs} · first raise starts in year{tip('raise_from')} <input name='raise_from' size='2' value='1'> month{tip('month')}
<select name='month'>{month_opts}</select></p>
<p>Lump sum ${tip('lump')}<input name='lump' size='7' value='{'' if s['lump'] is None else format(s['lump'], 'g')}'> in year{tip('lump_year')} <input name='lump_year' size='2' value='1'>
minimum FTE{tip('lump_min_fte')} <input name='lump_min_fte' size='4'> <label><input type='checkbox' name='lump_top' value='1'> top step only</label>{tip('lump_top')}
PERS-subject{tip('lump_pers')} <select name='lump_pers'><option value='yes'>yes (default)</option><option value='no'>no</option></select></p>
<p>No step movement in year(s){tip('freeze')} <input name='freeze' size='6' placeholder='e.g. 2'> · employer health cap $/month{tip('cap')}: employee
<input name='cap_ee_only' size='5'> +spouse <input name='cap_ee_spouse' size='5'> +children <input name='cap_ee_children' size='5'>
family <input name='cap_family' size='5'> · opt-out $/month{tip('opt_out')} <input name='opt_out' size='5'></p>
{college_levers()}<button class='btn'>Cost</button>
<p class='note' style='margin-top:12px'>Or keep these inputs as a saved scenario, to chart it against other offers on the
<a href='/scenarios'>Scenarios</a> screen:</p>
<p>Name{tip('name')} <input name='name' size='30' value='{escape(rep['name'][:60])}'></p>{meta_inputs(side='union')}
<button class='btn' formaction='/scenarios'>Save as scenario</button></form>""")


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
{users_panel()}{erb_panel()}<div class='panel'><h3>Usage, last 20 calls</h3>{usage}<p><a href='/admin/usage.csv'>Download the full usage log</a></p></div>""")


def users_panel():
    us = users.load()
    rows = "".join(f"<tr><td>{escape(n)}</td><td>{escape(u['role'])}</td></tr>" for n, u in sorted(us.items()))
    roles = "".join(f"<option>{r}</option>" for r in users.ROLES)
    return (f"<form class='panel' method='post' action='/admin/users' autocomplete='off'><h3>Users</h3>"
            f"<p class='note'>Each person signs in with their own name and password. Reviewers can confirm or reject records "
            f"on a topic's Records tab, and their name and the date go on the decision; viewers can only read. Once the first "
            f"user is added, the shared password stops working.</p>"
            + (f"<table class='sum'><thead><tr><th>Name</th><th>Role</th></tr></thead><tbody>{rows}</tbody></table>" if rows
               else "<p class='note'>No users yet: everyone signs in with the shared password.</p>")
            + f"<p>Name <input name='name' size='20'> Password <input name='password' type='password' size='16' "
              f"placeholder='10+ characters; blank to remove'> Role <select name='role'>{roles}</select></p>"
              f"<p>Admin password <input name='admin' type='password'> <button class='btn' name='do' value='save'>Add or update</button> "
              f"<button class='btn ghost' name='do' value='remove'>Remove user</button></p></form>")


def erb_panel():
    n = len(_erb_records())
    return (f"<form class='panel' method='post' action='/admin/erb' enctype='multipart/form-data'><h3>ERB rulings</h3>"
            f"<p class='note'>{n:,} ERB orders and awards loaded. To update, upload erb_text/erb.jsonl.gz from a copy that ran "
            f"erb_index.py; it replaces the current file. Search shows short snippets and links to the state's PDF.</p>"
            f"<p><input type='file' name='store' accept='.gz'> Admin password <input name='admin' type='password'> "
            f"<button class='btn'>Upload</button></p></form>")


@app.post("/admin/erb")
async def admin_erb(request: Request):
    """Replace the ERB text store (the hosted copy can't reach oregon.gov, so it gets the file a PC built)."""
    from contractcomps import erb
    _admin_on()
    form = await request.form()
    if not _admin_ok(form):
        return admin_page("Wrong admin password; nothing changed.")
    f = form.get("store")
    data = await f.read() if f is not None and getattr(f, "filename", "") else b""
    ERB_STORE.parent.mkdir(parents=True, exist_ok=True)
    tmp = ERB_STORE.with_suffix(".upload")
    tmp.write_bytes(data)
    try:
        recs = erb.read_store(str(tmp))
    except OSError:
        recs = []
    if not recs or not all(r.get("kind") in ("orders", "awards") and r.get("id") and isinstance(r.get("pages"), list)
                           and str(r.get("url", "")).startswith("https://www.oregon.gov/") for r in recs):
        tmp.unlink()
        return admin_page("That isn't an ERB text file from erb_index.py; nothing changed.")
    os.replace(tmp, ERB_STORE)
    _erb_cache.clear()   # a replaced file must be read from the start
    return admin_page(f"Loaded {len(erb.latest(recs)):,} ERB orders and awards.")


@app.post("/admin/users")
async def admin_users(request: Request):
    _admin_on()
    form = await request.form()
    if not _admin_ok(form):
        return admin_page("Wrong admin password; nothing changed.")
    name = str(form.get("name") or "").strip()
    if form.get("do") == "remove":
        users.remove(name)
        return admin_page(f"Removed {name}." if name else "Name the user to remove.")
    try:
        users.set_user(name, str(form.get("password") or ""), str(form.get("role") or ""))
    except ValueError as e:
        return admin_page(str(e) + " Nothing changed.")
    return admin_page(f"Saved {name}.")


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
    n_share = len(_shareable())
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
<button class='btn'>Submit to library</button></form>
<form class='panel' method='post' action='/library/share_reviews'><h3>Share review decisions</h3>
<p>{n_share} review decision{'' if n_share == 1 else 's'} in this copy {'is' if n_share == 1 else 'are'} marked
"{SHARE_LABEL}". Only those are sent. Everything else stays here: unmarked decisions, reviewer names, census, proposals,
costing, scenarios and settings.{"" if HOME else " No home college is set on this copy (CC_HOME), so nothing can be shared."}</p>
<p class='note'>{escape(SHARE_HELP)} Each send replaces what this copy sent before. Other colleges see the change after the
library publishes its next release and they check for updates.</p>
<p>Admin password <input type='password' name='admin'> <button class='btn'>Send marked decisions to the library</button></p></form>{queue}""")


def _reapply_library():
    """Containers start from the image's data, so the last pulled release is applied again at start."""
    p = instance.data_dir() / "release_applied.zip"
    if p.exists() and not os.environ.get("CC_HUB"):
        try:
            lib.apply_release(HERE, p.read_bytes())
        except (ValueError, KeyError):
            pass                     # the copy keeps its built-in data; Check for updates fixes it


def _hub_dir():
    return instance.data_dir() / "hub"


def _hub_keep(rel):
    """The hub's accepted files are written into the checkout; keep a copy in the data volume so an update keeps them."""
    if (HERE / rel).is_file():
        (_hub_dir() / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(HERE / rel, _hub_dir() / rel)


def _restore_hub():
    """Put the hub's kept files back after the checkout was replaced. These files are the hub's own (the image has no
    library register, rates, shared decisions or PDFs), except manifest rows, which are added back when missing."""
    d = _hub_dir()
    if not os.environ.get("CC_HUB") or not d.is_dir():
        return
    for p in d.rglob("*"):
        rel = p.relative_to(d).as_posix()
        if p.is_file() and rel != "manifest_added.csv" and lib.ALLOWED.match(rel):
            (HERE / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(p, HERE / rel)
    added = d / "manifest_added.csv"
    if added.exists():
        have = {tuple(r) for r in csv.reader(open(HERE / "manifest.csv", encoding="utf-8"))} if (HERE / "manifest.csv").exists() else set()
        with open(HERE / "manifest.csv", "a", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerows(r for r in csv.reader(open(added, encoding="utf-8")) if r and tuple(r) not in have)


_reapply_library()
_restore_hub()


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


def _shareable():
    return [r for r in rv.shareable(REVIEWS) if own_contract(r["file"])]


@app.post("/library/share_reviews")
async def library_share_reviews(request: Request):
    form = await request.form()
    if not _admin_ok(form):
        return library_page("Wrong admin password (or admin is off on this copy); nothing was sent.")
    url, token = os.environ.get("CC_LIBRARY_URL", "").rstrip("/"), os.environ.get("CC_LIBRARY_TOKEN", "")
    if not url:
        return library_page("No library address is set on this copy (CC_LIBRARY_URL), so nothing was sent.")
    rows = _shareable()
    try:
        r = httpx.post(url + "/library/reviews", headers={"x-library-token": token}, json={"rows": rows}, timeout=120)
        r.raise_for_status()
        kept = r.json().get("kept", 0)
    except (httpx.HTTPError, ValueError) as e:
        return library_page(f"Not sent: {type(e).__name__}. Try again later.")
    skipped = len(rows) - kept
    return library_page(f"Sent {len(rows)} decision{'' if len(rows) == 1 else 's'} marked OK to share; the library kept {kept}."
                        + (f" {skipped} were left out because the library does not hold that contract or the quote "
                           "did not match." if skipped else ""))


# ----- hub only -----

@app.post("/library/reviews")
async def library_reviews_intake(request: Request):
    """A college copy's decisions marked "public text only, OK to share". Replaces what that college sent before."""
    college = _college_for(request)
    try:
        rows = (await request.json()).get("rows", [])
    except ValueError:
        raise HTTPException(400, "Send JSON: {\"rows\": [...]}")
    if not isinstance(rows, list) or len(rows) > 20000:
        raise HTTPException(400, "rows must be a list of at most 20,000 decisions")
    rows = [r for r in rows if isinstance(r, dict) and contract_label(str(r.get("file") or ""))[0] == college]   # own contracts only
    kept = lib.add_shared_reviews(HERE, college, rows)
    _hub_keep(rv.SHARED_PATH)
    return {"kept": kept}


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
        row = [m["college"], m.get("unit") or m["kind"], m.get("public_source_url", "")]
        for f in (HERE / "manifest.csv", _hub_dir() / "manifest_added.csv"):
            f.parent.mkdir(parents=True, exist_ok=True)
            with open(f, "a", newline="", encoding="utf-8") as fh:
                csv.writer(fh).writerow(row)
    if rate_rows:
        lib.add_rates(HERE, m["college"], m.get("plan_year", ""), m.get("effective_date", ""), rate_rows)
    for rel in ("pdfs/" + stored, lib.REGISTER, lib.RATES):
        _hub_keep(rel)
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
    lib.write_central(HERE, [REVIEWS, HERE / "reviews.csv"])   # this hub's decisions travel as the central set
    data, v = lib.build_release(HERE)
    (instance.data_dir() / "release.zip").write_bytes(data)
    (instance.data_dir() / "release.json").write_text(json.dumps({"date": v["date"], "files": len(v["files"])}))
    return library_page(f"Published a release dated {v['date']} with {len(v['files'])} files.")


# ---------- saved peer groups ----------
from contractcomps import peers


def _safe_back(url):
    return url if url.startswith("/") and not url.startswith(("//", "/\\")) else "/peers"


def peer_links(link, comps):
    """Saved groups as one-click comparator sets, plus a form to save the current selection. link(colleges) -> URL."""
    groups = peers.load()
    links = " ".join(f'<a class="{"on" if sorted(cs) == sorted(comps) else ""}" href="{escape(link(cs))}">{escape(n)}</a>'
                     for n, cs in groups.items())
    save = ""
    if comps:
        keep = "".join(f'<input type="hidden" name="c" value="{escape(x)}">' for x in comps)
        save = (f'<form method="post" action="/peers" style="display:inline">{keep}<input type="hidden" name="back" '
                f'value="{escape(link(list(comps)))}"><input name="name" size="18" placeholder="Name this set"> '
                f'<button class="btn">Save as peer group</button></form>')
    return (f'<nav class="bar"><b>Peer groups:</b> {links or "<span class=note>none saved yet</span>"} {save} '
            f'<a href="/peers">Manage</a></nav>')


@app.get("/peers", response_class=HTMLResponse)
def peers_page(error: str = ""):
    colleges = sorted({r["college"] for r in load()})
    rows = "".join(
        f"<tr><td class='c'>{escape(n)}</td><td>{escape(', '.join(cs))}</td><td>"
        f"<a href='/?{urlencode({'c': cs}, doseq=True)}'>Comparisons</a> · <a href='/totalcomp?{urlencode({'c': cs}, doseq=True)}'>Total comp</a>"
        f"</td><td><form method='post' action='/peers/delete'><input type='hidden' name='name' value='{escape(n)}'>"
        f"<button class='btn'>Delete</button></form></td></tr>" for n, cs in peers.load().items())
    boxes = "".join(f'<label class="cb"><input type="checkbox" name="c" value="{escape(x)}"> {escape(x)}</label>' for x in colleges)
    err = f"<p style='color:#a11'>{escape(error)}</p>" if error else ""
    return page("Peer groups", f"""<p><a href="/">Back to comparisons</a></p><div class='panel'><h2>Saved peer groups</h2>
<p class='note'>Name a set of comparator colleges once, then pick it on any screen; the Word exports and briefs use it too.
Saved on this computer (peer_groups.csv in the app's data folder): college names only.</p>
<table><thead><tr><th>Group</th><th>Colleges</th><th>Open</th><th></th></tr></thead><tbody>{rows}</tbody></table></div>
<form class='panel' method='post' action='/peers'><h3>New group</h3>{err}<p><input name='name' size='30' placeholder='e.g. Valley faculty peers'></p>
<div class='grid'>{boxes}</div><button class='btn'>Save group</button></form>""")


@app.post("/peers")
async def peers_save(request: Request):
    form = await request.form()
    try:
        peers.save(form.get("name") or "", form.getlist("c"), {r["college"] for r in load()})
    except ValueError as e:
        return peers_page(error=str(e))
    return RedirectResponse(_safe_back(str(form.get("back") or "/peers")), status_code=303)


@app.post("/peers/delete")
async def peers_delete(request: Request):
    peers.delete(str((await request.form()).get("name") or ""))
    return RedirectResponse("/peers", status_code=303)


# ---------- negotiation brief (Word), one topic ----------

def _doc_table(doc, headers, rows):
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    for cell, h in zip(t.rows[0].cells, headers):
        cell.text = ""
        cell.paragraphs[0].add_run(str(h)).bold = True
    for r in rows:
        for cell, v in zip(t.add_row().cells, r):
            cell.text = str(v)
    return t


UNCHECKED_SKIP = ("not_found", "rejected", "claude_rejected")


@app.get("/brief.docx")
def brief(clause: str = Query("wage_increase"), payment_type: str = "", kind: str = "",
          c: list[str] = Query(default=[]), home: str = "", like: str = "1"):
    """One-topic negotiation brief: where the home college stands, the trend, the peer table with a page cite on
    every value, and (separately) records not yet checked. Figures use checked records only."""
    if clause not in CLAUSES:
        raise HTTPException(404, "Unknown clause")
    if payment_type and payment_type not in PAYMENT_TYPE_NOTES:
        raise HTTPException(404, "Unknown payment type")
    import datetime
    from docx import Document
    rows, colleges, comps = scope(kind, c)
    if home and home != "-" and home not in colleges:
        raise HTTPException(404, "Unknown college")
    mine = "" if home == "-" else (home or HOME)
    shown, missing = comparison(rows, clause, payment_type, kind, comps)
    ranked = shown if not comps or not mine or mine in comps else comparison(rows, clause, payment_type, kind, comps + (mine,))[0]
    group = next((n for n, cs in peers.load().items() if comps and sorted(cs) == sorted(comps)), "")
    label = BY_KEY[clause].label + (f": {nice(payment_type)}" if payment_type else "")
    cite = lambda r: f"{r['college']} {r['unit']}: {source_text(r)}"

    doc = Document()
    doc.add_heading(f"Negotiation brief: {label}", 0)
    doc.add_paragraph(f"Prepared {datetime.date.today():%B %d, %Y} with ContractComps. {library_note()}.")
    doc.add_paragraph(f"Employee type: {KINDS[kind]}. Peers: "
                      + (f"{group} ({', '.join(comps)})" if group else ", ".join(comps) or "all colleges in the library")
                      + f". Home college: {mine or 'none chosen'}. Like-for-like ranking "
                      + ("on: faculty, academic professionals and classified, full- or part-time, are ranked only within their own class."
                         if like != "0" else "off: all classes pooled."))
    doc.add_paragraph("Every figure below comes from checked records only (machine-checked, accepted on review, "
                      "Claude-reviewed where that label is on, or a published source), and each value carries its PDF page and "
                      "printed page. Records not yet checked are listed separately at the end and are not used in any figure.")
    word_disclaimer(doc)

    doc.add_heading(f"Where {mine or 'the home college'} stands", 1)
    stand, series = [], []
    for name, vals in metrics(ranked, clause):   # like-for-like: each peer class ranked on its own, as on screen
        by = {}
        for r, n in vals:
            by.setdefault(peer_class(r["file"], r["group"]) if like != "0" else "", []).append((r, n))
        series += [(f"{name} · {cls}" if cls else name, v) for cls, v in sorted(by.items()) if len(v) >= 2]
    for name, vals in series:
        nums = sorted((n for _, n in vals), reverse=True)
        med, avg = statistics.median(nums), sum(nums) / len(nums)
        rank = lambda n: 1 + sum(x > n for x in nums)
        mine_vals = [(r, n) for r, n in vals if r["college"] == mine]
        for r, n in mine_vals or [(None, None)]:
            stand.append([name, "–" if r is None else f"{n:g} ({r['unit']}, {r['group']}; {source_text(r)})",
                          "–" if r is None else f"{rank(n)} of {len(nums)}", f"{med:g}", f"{avg:.2f}",
                          f"{nums[-1]:g} to {nums[0]:g}", "–" if r is None else f"{n - med:+g}",
                          f"{len(nums)} ({check_mix(x for x, _ in vals)})"])
    if stand:
        _doc_table(doc, ["Figure", f"{mine or 'Home'} value and cite", "Rank (1 = highest)", "Peer median", "Peer average",
                         "Range", "Gap vs median", "Records"], stand)
        doc.add_paragraph("Median, average, range and rank are computed from the records in the peer table below; each record's "
                          "page is cited there. Only single plain numbers in the field's own unit are counted.")
    else:
        doc.add_paragraph("No figure on this topic is a single plain number in two or more checked records, so nothing is "
                          "ranked; compare the language in the peer table.")

    if clause in SECTIONS["Wages"]:
        doc.add_heading("Trend: peer wage increases by fiscal year", 1)
        a = averages(rows, kind, comps)
        if a["wages"]:
            _doc_table(doc, ["Fiscal year", "Peer average", "Range", "Records"],
                       [[fy(y), f"{v['avg']:.2f}%", f"{v['min']:g}% to {v['max']:g}%", v["n"]] for y, v in a["wages"].items()])
        mine_w = [(r, pct_by_year(r["fields"])) for r in rows if r["college"] == mine and r["clause"] == "wage_increase"
                  and r["final"] in SHOWN and in_scope(r, kind)]
        for r, by in mine_w:
            if by:
                doc.add_paragraph(f"{mine} {r['unit']} ({r['group']}): " + ", ".join(f"{fy(y)} {p:g}%" for y, p in sorted(by.items()))
                                  + f". Source: {source_text(r)}.", style="List Bullet")
        if a["wages_skipped"]:
            doc.add_paragraph("Not averaged (CPI-linked, formula, flat-dollar or undated terms): " + "; ".join(
                f"{r['college']} {r['unit']} ({r['group']}): {left_out(r)} [{source_text(r)}]"
                for r in a["wages_skipped"]))
        doc.add_paragraph("Averages are of each checked record's plain fixed raise per fiscal year (July to June); the "
                          "records and their pages are on the Wage increase screen and in the table below.")

    doc.add_heading("Peer table", 1)
    keys = field_keys(clause)
    _doc_table(doc, ["College", "Unit / group"] + ([("Payment type")] if clause == "one_time_payment" else [])
               + [nice(k) for k in keys] + ["Source (PDF page, printed page)", "Status"],
               [[r["college"], f"{r['unit']} ({r['group']})"] + ([nice(r["payment_type"] or "other")] if clause == "one_time_payment" else [])
                + [show(r["fields"].get(k)) for k in keys] + [source_text(r), status_text(r)] for r in ranked])
    for r in ranked:
        p = doc.add_paragraph(style="Intense Quote")
        p.add_run(f"{cite(r)}. ").bold = True
        p.add_run(r["quote"])

    pending = [r for r in rows if r["clause"] == clause and in_scope(r, kind, comps) and r["final"] not in SHOWN
               and r["final"] not in UNCHECKED_SKIP and (not payment_type or r["payment_type"] == payment_type)]
    doc.add_heading("Not yet checked (not used in any figure)", 1)
    if pending:
        doc.add_paragraph("These readings have not passed the checks or a review. Do not rely on them at the table "
                          "until they are checked against the page.")
        _doc_table(doc, ["College", "Unit / group"] + [nice(k) for k in keys] + ["Page as read", "Why not checked"],
                   [[r["college"], f"{r['unit']} ({r['group']})"] + [show(r["fields"].get(k)) for k in keys]
                    + [f"PDF page {r['pdf_page'] or r.get('model_page') or '?'}", r.get("problems") or r["final"]] for r in pending])
    else:
        doc.add_paragraph("None.")
    if missing:
        doc.add_heading("No checked record on this topic", 1)
        for f in missing:
            doc.add_paragraph(" · ".join(contract_label(f)), style="List Bullet")
    buf = io.BytesIO(); doc.save(buf)
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition": f'attachment; filename="Brief_{clause}{"_" + payment_type if payment_type else ""}.docx"'})


# ---------- settlement tracker and per-contract status ----------
from contractcomps import tracker
from collect import slug as contract_file


def _manifest():
    return list(csv.DictReader(open(HERE / "manifest.csv", encoding="utf-8"))) if (HERE / "manifest.csv").exists() else []


def _seen_path():
    return instance.data_dir() / "alerts_seen.txt"


def _seen():
    return _seen_path().read_text().strip() if _seen_path().exists() else ""


def _peer_colleges():
    groups = peers.load()
    return set().union(*groups.values()) if groups else None


def alert_banner():
    new = tracker.alerts(tracker.load_state(), _seen(), _peer_colleges())
    if not new:
        return ""
    who = ", ".join(sorted({a["college"] for a in new}))
    return (f"<p class='panel' style='border-color:#c88a00'><b>New or changed contract posted:</b> {escape(who)}. "
            f"Not yet extracted or checked. <a href='/contracts'>See the tracker</a></p>")


def contract_status(m, rows, state, today=None):
    """One tracker line for a manifest contract."""
    f = contract_file(m["college"], m["unit"]) + ".pdf"
    mine = [r for r in rows if r["file"] == f]
    t = tracker.term(m["unit"]) or tracker.term(f.replace("_", " "))
    counts = {}
    for r in mine:
        k = "checked" if r["final"] in SHOWN else ("not found" if r["final"] == "not_found" else
                                                   "rejected" if r["final"] in ("rejected", "claude_rejected") else "needs review")
        counts[k] = counts.get(k, 0) + 1
    pdf_here = (HERE / "pdfs" / f).is_file()
    if mine:
        stage = "Extracted: " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items()))
    else:
        stage = "Collected, not yet extracted" if pdf_here else "Listed, not collected on this computer"
    w = state.get(m["url"])
    if w and w["last_changed"] > w["first_seen"]:
        stage = f"New version posted {w['last_changed']}: re-collect, re-extract and re-check. Before that: " + stage
    raises = {}
    for r in mine:
        if r["clause"] == "wage_increase" and r["final"] in SHOWN:
            for y, p in (pct_by_year(r["fields"]) or {}).items():
                raises.setdefault(y, set()).add(f"{p:g}%")
    shown = lambda cl: [r for r in mine if r["clause"] == cl and r["final"] in SHOWN]
    return {"file": f, "college": m["college"], "unit": m["unit"], "url": m["url"], "term": t,
            "expiry": tracker.expiry(t[1], today) if t else "", "stage": stage, "counts": counts,
            "raises": {y: sorted(v) for y, v in sorted(raises.items())}, "lumps": len(shown("one_time_payment")),
            "reopener": bool(shown("reopener")), "watch": w}


@app.get("/contracts", response_class=HTMLResponse)
def contracts_page(kind: str = ""):
    if kind not in KINDS:
        raise HTTPException(404, "Unknown employee type")
    rows, state = load(), tracker.load_state()
    peer_set = _peer_colleges()
    lines = [contract_status(m, rows, state) for m in _manifest()]
    lines = [x for x in lines if not kind or unit_type(x["file"]) == kind]
    new = tracker.alerts(state, _seen(), peer_set)
    alerts = "".join(f"<li><b>{escape(a['college'])}</b> {escape(a['unit'] or '(found on the college page)')}: "
                     f"{'new' if a['first_seen'] == a['last_changed'] else 'changed'} {escape(a['last_changed'])} · "
                     f"<a href='{escape(a['url'])}' target='_blank'>open</a></li>" for a in new)
    alert_html = (f"<div class='panel'><h2>Alerts</h2><p class='note'>New or changed PDFs since you last cleared alerts"
                  f"{' (colleges in your peer groups)' if peer_set else ''}. Found only: nothing from them is shown as a figure "
                  f"until it is extracted and checked.</p><ul>{alerts}</ul><form method='post' action='/contracts/seen'>"
                  f"<button class='btn'>Clear alerts</button></form></div>" if new else "")
    extra = [s for s in state.values() if s["source"] == "page" and s["url"] not in {m["url"] for m in _manifest()}]
    extra_html = ("<h3>PDFs found on college contract pages, not in the library</h3><ul>" + "".join(
        f"<li>{escape(s['college'])}: <a href='{escape(s['url'])}' target='_blank'>{escape(s['url'].rsplit('/', 1)[-1])}</a> "
        f"(first seen {escape(s['first_seen'])}). Add it to manifest.csv if it is a contract.</li>" for s in extra) + "</ul>"
        if extra else "")
    body = []
    for x in sorted(lines, key=lambda x: (x["term"][1] if x["term"] else 9999, x["college"])):
        term = f"{x['term'][0]}-{x['term'][1]}" if x["term"] else "–"
        exp = {"expired": "<span class='tag'>expired</span>", "soon": "<span class='tag'>ends within 12 months</span>"}.get(x["expiry"], "")
        raises = "; ".join(f"{fy(y)} {', '.join(v)}" for y, v in x["raises"].items()) or "<span class='note'>no checked plain % raise</span>"
        watch = (f"checked {escape(x['watch']['last_checked'])}" + (f", unreachable ({escape(x['watch']['error'])})" if x["watch"]["error"] else "")
                 if x["watch"] else "<span class='note'>not watched yet</span>")
        body.append(f"<tr{' class=home' if x['college'] == HOME else ''}><td class='c'>{escape(x['college'])}</td><td>{escape(x['unit'])}</td>"
                    f"<td>{term} {exp}</td><td>{escape(x['stage'])}</td><td>{raises}</td><td>{x['lumps'] or '–'}</td>"
                    f"<td>{'yes' if x['reopener'] else '–'}</td><td>{watch} · <a href='{escape(x['url'])}' target='_blank'>source</a></td></tr>")
    toggle = "".join(f'<a class="{"on" if k == kind else ""}" href="/contracts?kind={k}">{v}</a>' for k, v in KINDS.items())
    return page("Contracts", f"""<p><a href="/">Back to comparisons</a></p><nav class='toggle'>{toggle}</nav>{alert_html}
<div class='panel'><h2>Contracts: settlements and status</h2><p class='note'>One line per contract in the library. Term is read from the
contract's name (July to June years); "–" means the name gives none. Raises, one-time payments and reopeners count checked records only.
Status: where the contract is in collect, extract and check. The watch column is updated by <code>python watch_contracts.py</code>
on a computer that can reach the college websites.</p><table><thead><tr><th>College</th><th>Contract</th><th>Term</th><th>Status</th>
<th>Checked raises</th><th>One-time payments</th><th>Reopener</th><th>Watch</th></tr></thead><tbody>{''.join(body)}</tbody></table>
{extra_html}</div>""")


@app.post("/contracts/seen")
def contracts_seen():
    import datetime
    _seen_path().write_text(datetime.date.today().isoformat())
    return RedirectResponse("/contracts", status_code=303)


# ---------- full-text search and page-cited questions ----------
from contractcomps import search as fts


ERB_STORE = (instance.data_dir() if os.environ.get("CC_DATA") else HERE) / "erb_text" / "erb.jsonl.gz"   # hosted: copied to the data volume
_erb_cache = {}


def _erb_records():
    """ERB order and award texts (erb_index.py fetch). The store only grows (one gzip member per record), so while
    a download is adding to it, only the new bytes are read; a shrunk or replaced store is read again in full."""
    from contractcomps import erb
    size = ERB_STORE.stat().st_size if ERB_STORE.is_file() else 0
    if size < _erb_cache.get("size", 0) or "recs" not in _erb_cache:
        _erb_cache.update(size=0, recs={})
    if size > _erb_cache["size"]:
        with open(ERB_STORE, "rb") as f:
            f.seek(_erb_cache["size"])
            new, done = [], True
            try:
                with gzip.GzipFile(fileobj=f) as z:
                    for line in z:
                        try:
                            new.append(json.loads(line))
                        except ValueError:
                            pass
            except (EOFError, OSError):
                done = False   # a record half-written by the download: read these bytes again next time
        _erb_cache["recs"].update({erb.key(r): r for r in new})   # keyed, so a re-read never duplicates
        if done:
            _erb_cache["size"] = size
    return _erb_cache["recs"]


def _all_pages():
    pages = {f: contract_pages(f) for f in contracts_here(load())}
    pages.update({k: r["pages"] for k, r in _erb_records().items()})
    return pages


def _src_label(f):
    """(source, title) for a contract file or an ERB record key."""
    from contractcomps import erb
    rec = _erb_records().get(f) if f.startswith("erb:") else None
    return erb.label(rec) if rec else contract_label(f)


def _src_href(f, n):
    rec = _erb_records().get(f) if f.startswith("erb:") else None
    return f"{rec['url']}#page={n}" if rec else f"/pdf/{f}#page={n}"


def _search_form(q):
    return (f"<form class='bar' method='get' action='/search'><input name='q' size='60' value='{escape(q)}' "
            f"placeholder='e.g. \"stop loss\" or bumping seniority'><button class='btn'>Search</button></form>"
            f"<form class='bar' method='post' action='/search/ask'><input type='hidden' name='q' value='{escape(q)}'>"
            f"<button class='btn'{' disabled' if not q else ''}>Ask a question about these pages</button>"
            f"<span class='note'>Uses this copy's AI model (a paid call, counted against the monthly cap).</span></form>")


def _hits_html(hits, q):
    pat = re.compile("|".join(re.escape(escape(t)) for t in fts.terms(q)), re.I) if fts.terms(q) else None
    mark = lambda s: pat.sub(lambda m: f"<ins>{m.group(0)}</ins>", escape(s)) if pat else escape(s)
    return "".join(f"<tr><td class='c'>{escape(_src_label(h['file'])[0])}</td><td>{escape(_src_label(h['file'])[1])}</td>"
                   f"<td><a href='{escape(_src_href(h['file'], h['pdf_page']))}' target='_blank'>PDF page {h['pdf_page']}</a>, printed page "
                   f"{escape(str(h['printed_page'] or 'none'))}</td><td class='note'>…{mark(h['snippet'])}…</td></tr>" for h in hits)


@app.get("/search", response_class=HTMLResponse)
def search_page(q: str = ""):
    pages = _all_pages() if q else {}
    note = "" if q and pages else ("<p class='note'>No contract PDFs (pdfs/ folder) or ERB texts on this computer: run collect.py or erb_index.py first.</p>"
                                   if q else "<p class='note'>Every word must be on the page; put a phrase in quotes.</p>")
    hits = fts.search(pages, q) if pages else []
    table = (f"<p>{len(hits)} pages{' (first 50)' if len(hits) == 50 else ''}.</p><table><thead><tr><th>Source</th><th>Document</th>"
             f"<th>Page</th><th>Text</th></tr></thead><tbody>{_hits_html(hits, q)}</tbody></table>" if q and pages else "")
    return page("Search", f"<p><a href='/'>Back to comparisons</a></p><div class='panel'><h2>Search the contracts and ERB rulings</h2>"
                          f"{_search_form(q)}{note}</div>{table}")


@app.post("/search/ask", response_class=HTMLResponse)
async def search_ask(request: Request):
    q = str((await request.form()).get("q") or "").strip()[:500]
    if not q:
        return RedirectResponse("/search", status_code=303)
    pages = _all_pages()
    try:
        res = fts.ask(q, pages, instance.get_llm("search_qa", stub=LLM))
    except instance.CapReached as e:
        return page("Search", f"<p><a href='/search?{urlencode({'q': q})}'>Back</a></p><p class='panel'>{escape(str(e))}</p>")
    label = ("<p class='ok'><b>Quotes checked:</b> every quote below was found on its cited page, and every number in the answer "
             "is in one of them. The answer's wording is the model's: read the quotes.</p>" if res["checked"] else
             "<p style='color:#a11'><b>Unverified answer:</b> "
             + ("no quote backs it" if not res["cites"] else "a quote was not found on its cited page"
                if not all(x["found"] for x in res["cites"]) else
                f"these numbers are not in any checked quote: {', '.join(res['unquoted_numbers'])}")
             + ". Do not rely on it without reading the pages.</p>")
    cites = "".join(
        f"<li><b>{escape(' · '.join(_src_label(x['file'])))}</b>, <a href='{escape(_src_href(x['file'], x['pdf_page']))}' target='_blank'>"
        f"PDF page {x['pdf_page']}</a>, printed page {escape(str(x['printed_page'] or 'none'))}: "
        f"<span class='{'ok' if x['found'] else 'acc'}'>{'quote found on this page' if x['found'] else 'NOT found on this page'}</span>"
        f"<blockquote>{escape(x['quote'])}</blockquote></li>" for x in res["cites"])
    return page("Search", f"""<p><a href='/search?{urlencode({'q': q})}'>Back to the search results</a></p><div class='panel'>
<h2>{escape(q)}</h2>{label}<p>{escape(res['answer'])}</p><h3>Cited pages</h3><ul>{cites or '<li>none</li>'}</ul>
<p class='note'>Answered from the {res['pages_sent']} best-matching pages only.</p></div>""")


# ---------- costing scenarios side by side ----------

def _levers(g):
    """(years, levers) from scenario form fields; g(name) -> str. Raises ValueError on bad input."""
    num = lambda k: float(g(k).replace(",", "").replace("$", "").replace("%", "")) if g(k) else None
    years = int(g("years") or 1)
    if not 1 <= years <= 6:
        raise ValueError("Years must be 1 to 6")
    month = int(g("month") or 7)
    raises = []
    for y in range(1, years + 1):
        m = month if y == int(g("raise_from") or 1) else 7
        own = {grp: num(f"raise{y}_{grp}") for grp in RAISE_GROUPS}
        rest = [grp for grp, v in own.items() if v is None]
        if num(f"raise{y}") and len(rest) == len(RAISE_GROUPS):
            raises.append({"year": y, "pct": num(f"raise{y}"), "month": m})
        elif num(f"raise{y}") and rest:
            raises.append({"year": y, "pct": num(f"raise{y}"), "month": m, "groups": rest})
        raises += [{"year": y, "pct": v, "month": m, "groups": [grp]} for grp, v in own.items() if v]
    lumps = [{"year": int(g("lump_year") or 1), "amount": num("lump"), "min_fte": num("lump_min_fte") or 0,
              "top_only": bool(g("lump_top")), "pers": g("lump_pers") != "no"}] if num("lump") else []
    cap = {t: num(f"cap_{t}") for t in ("ee_only", "ee_spouse", "ee_children", "family") if num(f"cap_{t}") is not None}
    only = lambda k: {"groups": [g(k)]} if g(k) in RAISE_GROUPS else {}
    new_top = [{"year": int(g("top_year") or 1), "pct": num("top_pct"), **only("top_group")}] if num("top_pct") else []
    floor = {"amount": num("floor"), "year": int(g("floor_year") or 1), **only("floor_group")} if num("floor") else None
    other = []
    for i in OTHER_COSTS:
        v = num(f"other{i}_value")
        if not v:
            if g(f"other{i}_name"):
                raise ValueError(f"Other employer cost: give an amount for {g(f'other{i}_name')}")
            continue
        basis = g(f"other{i}_basis") or "pct"
        if v < 0 or (basis == "pct" and v > 100):
            raise ValueError("Other employer cost must be above 0, and a percent of pay at most 100")
        line = {"pct": v / 100} if basis == "pct" else {"per_fte": v * (12 if basis == "per_month" else 1)}
        name = g(f"other{i}_name")[:60] or f"other employer cost {i}"
        if any(x["name"] == name for x in other):
            raise ValueError("Give each other employer cost its own name")
        other.append({"name": name, "line": line, "year": int(g(f"other{i}_year") or 1), **only(f"other{i}_group")})
    return years, {"raises": raises, "lumps": lumps, "freeze": [int(x) for x in re.findall(r"\d", g("freeze"))],
                   "health_cap": cap or None, "opt_out_monthly": num("opt_out"), "new_top": new_top, "floor": floor,
                   "other_costs": other}


RAISE_GROUPS = {"ft_faculty": "FT faculty", "pt_faculty": "PT faculty", "classified": "Classified"}   # census group names
OTHER_COSTS = (1, 2)     # rows of "other employer cost" on the scenario form
LEVER_FIELDS = (["years"] + [f"raise{y}{sfx}" for y in range(1, 7) for sfx in ["", *(f"_{g}" for g in RAISE_GROUPS)]]
                + ["raise_from", "month", "lump", "lump_year", "lump_min_fte", "lump_top", "lump_pers", "freeze", "cap_ee_only",
                   "cap_ee_spouse", "cap_ee_children", "cap_family", "opt_out", "top_pct", "top_year", "top_group", "floor",
                   "floor_year", "floor_group"]
                + [f"other{i}_{k}" for i in OTHER_COSTS for k in ("name", "value", "basis", "year", "group")])
META_FIELDS = ["side", "round", "date"]     # bargaining labels, not levers
MAX_VERSIONS = 20   # earlier versions kept per scenario
SIDES = {"union": "Union", "college": "College", "other": "Other"}
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]   # dataviz palette, fixed order


TIPS = {
    "name": "A short label you will recognise in the list and on the chart, e.g. 'Union proposal 1, Jan 13' or 'College counter 2'.",
    "years": "How many fiscal years (July to June) to cost, 1 to 6. Year 1 is the fiscal year of the loaded census.",
    "raise": "Across-the-board percentage raise to the salary schedule in that year, e.g. 3 for 3%. Raises compound: "
             "3 in year 1 and 3 in year 2 is 6.09% by year 2. Leave blank for no raise.",
    "raise_group": "Raise % for this group only in that year. When filled, it replaces the All groups raise for this group; "
                   "blank means the group gets the All groups raise. For PT faculty this is the per-credit (per-unit) rate change.",
    "raise_from": "The year the first raise takes effect. Usually 1. That year's raise can start mid-year (next box); "
                  "later raises start July 1.",
    "month": "Month the first raise takes effect. A January start costs about half a year of the raise in that year.",
    "lump": "One-time payment per employee in dollars (e.g. a ratification bonus). Prorated by FTE; not added to the salary "
            "schedule, so it does not carry into later years.",
    "lump_year": "Which year of the scenario the lump sum is paid.",
    "lump_min_fte": "Only employees at or above this FTE get the lump sum, e.g. 0.5. Blank = everyone. Budgeted vacancies never get it.",
    "lump_top": "Tick to pay the lump sum only to employees at the top step of their schedule (a top-step payment).",
    "lump_pers": "Whether PERS contributions are owed on the lump sum. Confirm with payroll; yes is the cautious default.",
    "freeze": "Years with no step movement, e.g. 2, or 2 3 for two years. Raises still apply.",
    "cap": "Most the college pays per month toward medical premiums for each coverage tier. The employee pays any premium "
           "above it. Blank = current contract terms.",
    "opt_out": "Monthly cash paid to an employee who waives college medical coverage. Blank = current contract amount.",
    "top_pct": "Adds one step above the current top step, this many percent higher, from the chosen year. People already at the "
               "top move onto it at their next step movement. Blank = no new step.",
    "floor": "Minimum annual pay for a full-time (1.0 FTE) employee; part-time pay is the floor times FTE. Anyone below is "
             "raised to it from the chosen year. Blank = no floor.",
    "side": "Who made this offer: Union or College. Shown in the list and used to read the chart as the bargaining history.",
    "round": "Which round of the offer, e.g. 1 for the first proposal, 2 for the next counter.",
    "date": "Date the proposal was made, YYYY-MM-DD. Scenarios are listed and charted in date order.",
    "top_year": "The scenario year the new top step starts.",
    "floor_year": "The scenario year the pay floor starts.",
    "top_group": "Which group gets the new top step.",
    "floor_group": "Which group the pay floor covers.",
    "other": "A new cost the college takes on, on top of the Rates tab, e.g. paying the employees' 0.6% share of Paid Leave "
             "Oregon, or a VEBA contribution. A percent is of all pay, with no wage cap. Dollars are per 1.0 FTE, prorated for part-time.",
    "envelope": "The bargaining parameters the board approved, as one total for the whole term: all new cost, step movement "
                "and raises together, above today's cost with no steps and no raise. Each scenario's card shows the room left, or "
                "goes red with the amount over. Blank = none.",
    "census": "Which loaded employee census to cost against. Load or check one on the Employee census screen.",
    "passphrase": "The costing passphrase set for this copy (CC_COSTING_PASSWORD). Ask whoever installed ContractComps.",
    "workbook": "The filled-in Census_Template_blank.xlsx. Use this instead of pasting the tabs below; its tabs are read in memory only.",
    "snapshot_date": "The date the payroll report behind the census was run, as YYYY-MM-DD, e.g. 2026-10-01.",
    "fiscal_year": "The July-to-June fiscal year the census describes, e.g. 2026-27. Year 1 of every cost is this year.",
    "source_report": "Where the rows came from, e.g. 'HR position report, Oct 1 2026'. Printed on every cost so others can trace it.",
    "census_tab": "Paste the Census tab with its header row: one row per employee or budgeted vacancy. Needed columns: row_code "
                  "(any made-up code, not an employee ID), unit, group (ft_faculty, pt_faculty or classified), pay_basis, fte, "
                  "annual_base_salary, benefit_eligible, coverage_tier, pers_tier. No names, IDs or other columns.",
    "rates": "Paste the Rates tab: one employer cost per row. Columns: line, basis (pct, per_fte or per_month), value, and "
             "optionally wage_cap, applies_to_units and fiscal_year: a later year, e.g. 2027-28, starts that rate in that year; "
             "blank means the census year. Percents as written: 1.45 means 1.45%. PERS lines are "
             "pers_employer_tier1_2, pers_employer_opsrp and pers_pickup.",
    "rules": "Paste the Unit rules tab: one row per unit and group in the census. Columns: unit, group, payroll_steps_per_year, "
             "steps_land (july_1 or step_date), top_payroll_step, health_prorated_by_fte (Y/N), opt_out_monthly.",
}


def tip(key):
    """A '?' that shows TIPS[key] on hover, keyboard focus or tap (phones have no hover)."""
    return f"<span class='tip' tabindex='0' role='note' aria-label='{escape(TIPS[key])}' data-tip='{escape(TIPS[key])}'>?</span>"


def with_tips(html):
    """Also put each field's tip in its title, so hovering the box itself explains it."""
    for name in set(re.findall(r"name='([a-z0-9_]+)'", html)):
        key = ("raise_group" if "_" in name else "raise") if name.startswith("raise") and name != "raise_from" else \
              "cap" if name.startswith("cap_") else "other" if name.startswith("other") else name
        if key in TIPS:
            html = html.replace(f"name='{name}'", f"title='{escape(TIPS[key])}' name='{name}'")
    return html


def employer_cost_table(costs):
    """Payroll taxes and paid leave: the rate, who pays, and whether a community college owes it, each with its source."""
    owes = {"Y": "Yes", "N": "No", "Check": "Ask payroll"}
    amt = lambda r: f"{r['value']}%" if r["basis"] == "pct" else f"${r['value']} per FTE"
    rows = "".join(f"<tr><td class='c'>{escape(r['name'])}</td><td>{escape(r['fiscal_year'])}</td><td>{escape(amt(r))}"
                   f"{' up to $' + format(int(r['wage_cap']), ',') if r['wage_cap'] else ''}</td><td>{escape(r['paid_by'])}</td>"
                   f"<td>{escape(owes[r['college_pays']])}</td><td class='note'>{escape(r['note'])}. <a href='{escape(r['source'])}' target='_blank' "
                   f"rel='noopener'>Source</a>, checked {escape(r['checked'])}</td></tr>" for r in costs)
    return (f"<details><summary>Payroll taxes and paid leave: rates and who pays</summary><table><thead><tr><th>Cost</th><th>Fiscal year</th>"
            f"<th>Rate</th><th>Who pays</th><th>Does a community college owe it?</th><th>Notes</th></tr></thead><tbody>{rows}</tbody></table>"
            f"</details>") if rows else ""


def _group_select(name):
    return (f"<select name='{name}'><option value=''>all groups</option>"
            + "".join(f"<option value='{k}'>{v}</option>" for k, v in RAISE_GROUPS.items()) + "</select>")


def college_levers():
    """Form row: a new top step and a pay floor (the PT per-credit rate is the PT faculty raise row)."""
    return (f"<p>Add a step above the top{tip('top_pct')} <input name='top_pct' size='4'>% above the current top, from year "
            f"<input name='top_year' size='2' value='1'> for {_group_select('top_group')}</p>"
            f"<p>Pay floor{tip('floor')} $<input name='floor' size='7'> per year at 1.0 FTE, from year <input name='floor_year' size='2' value='1'>"
            f" for {_group_select('floor_group')}</p>"
            + "".join(f"<p>Other employer cost {i}{tip('other')} <input name='other{i}_name' size='34' list='other_names' "
                      f"placeholder='e.g. employees&#x27; Paid Leave share'> <input name='other{i}_value' size='6' aria-label='Amount'> "
                      f"<select name='other{i}_basis' aria-label='Basis'><option value='pct'>% of pay</option>"
                      f"<option value='per_fte'>$ per FTE per year</option><option value='per_month'>$ per FTE per month</option></select>, "
                      f"from year <input name='other{i}_year' size='2' value='1'> for {_group_select(f'other{i}_group')}</p>"
                      for i in OTHER_COSTS)
            + "<datalist id='other_names'><option>Employees' share of Paid Leave Oregon</option><option>VEBA contribution</option>"
              "<option>Local payroll tax</option></datalist>")


def meta_inputs(name_value="", side="", date=""):
    opts = "".join(f"<option value='{k}'{' selected' if k == side else ''}>{v}</option>" for k, v in SIDES.items())
    return (f"<p>Side{tip('side')} <select name='side'><option value=''>none</option>{opts}</select> round{tip('round')} "
            f"<input name='round' size='3' placeholder='1'> date{tip('date')} <input name='date' size='11' placeholder='YYYY-MM-DD' value='{escape(date)}'></p>")


def breakdown(res):
    """Change over the term by group and by job class (classes under 5 people combined), per scenario."""
    out = ""
    for n, r in res.items():
        rows = "".join(f"<tr><td>{escape(k)}</td><td>{v['employees']}</td><td>{v['change']:+,.0f}</td></tr>"
                       for k, v in sorted(r.get("groups", {}).items()))
        classes = cs.combine_small(r.get("classes", {}))
        crow = "".join(f"<tr><td>{escape(k)}</td><td>{v.get('employees', 0):g}</td><td>{v.get('change', 0):+,.0f}</td></tr>"
                       for k, v in sorted(classes.items(), key=lambda kv: -abs(kv[1].get("change", 0))))
        if rows or crow:
            out += (f"<details><summary>{escape(n)}: change over the term by group and job class</summary><table><thead><tr><th>Group"
                    f"</th><th>Employees</th><th>Change</th></tr></thead><tbody>{rows}</tbody></table><table><thead><tr><th>Unit, group, "
                    f"job class</th><th>Employees</th><th>Change</th></tr></thead><tbody>{crow}</tbody></table><p class='note'>Job classes "
                    f"with fewer than {cs.SMALL} people are combined.</p></details>")
    return out


def _money(v):
    return f"${v / 1e6:,.2f}M" if abs(v) >= 1e6 else f"${v / 1e3:,.0f}K" if abs(v) >= 1e3 else f"${v:,.0f}"


def cost_chart(base, res):
    """SVG line chart: annual total cost per year, baseline (gray, dashed) and one line per scenario."""
    years = sorted(base)
    lines = [("Baseline", "#666666", {y: base[y] for y in years})] + [
        (n, SERIES[i % len(SERIES)], {x["year"]: x["scenario"] for x in r["years"]}) for i, (n, r) in enumerate(res.items())]
    vals = [v for _, _, pts in lines for v in pts.values()]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.1 or hi * 0.02 or 1
    lo, hi = lo - pad, hi + pad
    W, H, L, R, T, B = 720, 300, 70, 20, 12, 30
    x = lambda y: L + (W - L - R) * ((years.index(y) + 0.5) / len(years))
    yv = lambda v: T + (H - T - B) * (1 - (v - lo) / (hi - lo))
    grid = "".join(f"<line x1='{L}' x2='{W - R}' y1='{yv(lo + (hi - lo) * k / 4):.1f}' y2='{yv(lo + (hi - lo) * k / 4):.1f}' stroke='#e1e4e8'/>"
                   f"<text x='{L - 6}' y='{yv(lo + (hi - lo) * k / 4) + 4:.1f}' text-anchor='end' font-size='11' fill='#666'>"
                   f"{_money(lo + (hi - lo) * k / 4)}</text>" for k in range(5))
    axis = "".join(f"<text x='{x(y):.1f}' y='{H - 8}' text-anchor='middle' font-size='12' fill='#666'>Year {y}</text>" for y in years)
    marks = ""
    for n, col, pts in lines:
        xy = [(x(y), yv(v), y, v) for y, v in sorted(pts.items())]
        dash = " stroke-dasharray='6 4'" if n == "Baseline" else ""
        marks += (f"<polyline fill='none' stroke='{col}' stroke-width='2'{dash} points='"
                  + " ".join(f"{a:.1f},{b:.1f}" for a, b, _, _ in xy) + "'/>")
        marks += "".join(f"<circle cx='{a:.1f}' cy='{b:.1f}' r='4' fill='{col}' stroke='#fff' stroke-width='2'>"
                         f"<title>{escape(n)}, year {y}: ${v:,.0f}</title></circle>" for a, b, y, v in xy)
    legend = " ".join(f"<span class='lg'><i style='background:{col}'></i>{escape(n)}</span>" for n, col, _ in lines)
    return (f"<p class='legend'>{legend}</p><svg viewBox='0 0 {W} {H}' role='img' aria-label='Annual total cost by year, baseline and "
            f"each scenario; the table below has the numbers' style='width:100%;max-width:{W}px'>{grid}{axis}{marks}</svg>")


def envelope_card(ch, envelope):
    """New cost (steps and raises) against the approved bargaining parameters: room left, or red with the overage.
    Never hides an overspend."""
    if not envelope:
        return ""
    used = ch / envelope * 100
    if ch > envelope:
        return (f"<div class='env over'><b>Over the parameters by {_money(ch - envelope)}</b> ({used:.0f}% of {_money(envelope)})"
                f"<div class='meter'><i style='width:100%'></i></div></div>")
    return (f"<div class='env'>{_money(envelope - ch)} left of {_money(envelope)} ({used:.0f}% used)"
            f"<div class='meter'><i style='width:{max(used, 0):.0f}%'></i></div></div>")


def impact_cards(base, res, envelope=0.0):
    """Headline per scenario: fiscal impact over the term (change vs baseline), total cost over the term, and, when an
    approved settlement envelope is given, the room left or the overage."""
    n = len(base)
    cards = [f"<div class='card'><div class='note'>Baseline, {n} year(s)</div><div class='big'>{_money(sum(base.values()))}</div>"
             f"<div class='note'>total cost, steps as usual</div></div>"]
    for i, (name, r) in enumerate(res.items()):
        ch, tot = sum(x["change"] for x in r["years"]), sum(x["scenario"] for x in r["years"])
        new = sum(x["scenario"] - x["status_quo"] for x in r["years"]) if all("status_quo" in x for x in r["years"]) else None
        per = [(x["year"], x["scenario"] - x["status_quo"]) for x in r["years"]] if new is not None else []
        against = ("<div class='note'>New cost incl. steps: " + " · ".join(f"Y{y} {'+' if v >= 0 else '-'}{_money(abs(v))}" for y, v in per)
                   + "</div>" if per else "")
        cards.append(f"<div class='card' style='border-top:4px solid {SERIES[i % len(SERIES)]}'><div class='note'>{escape(name)}</div>"
                     f"<div class='big'>{'+' if ch >= 0 else '-'}{_money(abs(ch))}</div><div class='note'>fiscal impact · "
                     f"{_money(tot)} total over {len(r['years'])} year(s)</div>{against}{envelope_card(ch if new is None else new, envelope)}</div>")
    return f"<div class='cards'>{''.join(cards)}</div>"


def _vs(v, ref):
    """'+4.2% higher' / '-1.0% lower' against the reference value, green when cheaper for the employer, red when dearer."""
    if not ref or abs(v - ref) < 0.5:
        return ""
    pct = (v - ref) / abs(ref) * 100
    return f"<span class='{'up' if pct > 0 else 'down'}'>{pct:+.1f}% {'higher' if pct > 0 else 'lower'}</span> "


def head_to_head(res, ref_name=None):
    """Scenarios as columns, the same rows down the side, each compared with the reference scenario (first column):
    the college's latest offer by default, so the union's ask reads as the cost above it.
    Bottom row: the difference over the whole term. Totals only."""
    if len(res) < 2:
        return ""
    ref_name = ref_name if ref_name in res else list(res)[0]
    names = [ref_name] + [n for n in res if n != ref_name]
    res = {n: res[n] for n in names}
    ref = res[ref_name]
    years = max(len(r["years"]) for r in res.values())
    sq = all("status_quo" in x for r in res.values() for x in r["years"])
    new = (lambda x: x["scenario"] - x["status_quo"]) if sq else (lambda x: x["change"])   # each year's new cost
    val = lambda r, y: next((new(x) for x in r["years"] if x["year"] == y), None)
    tot = lambda r, k: sum(x[k] for x in r["years"])
    rows = [(f"Year {y} new cost", lambda r, y=y: val(r, y), lambda y=y: val(ref, y)) for y in range(1, years + 1)]
    rows += [("New cost over the term", lambda r: sum(new(x) for x in r["years"]), lambda: sum(new(x) for x in ref["years"])),
             ("One-time payments", lambda r: tot(r, "one_time"), None),
             ("Ongoing cost added in the last year", lambda r: r["years"][-1]["ongoing"], None)]
    head = "".join(f"<th class='num'>{escape(n)}</th>" for n in names)
    body = ""
    for label, get, refget in rows:
        cells = ""
        for i, r in enumerate(res.values()):
            v = get(r)
            note = _vs(v, refget()) if refget and i and v is not None and refget() is not None else ""
            cells += f"<td class='num{' ref' if i == 0 else ''}'>{note}{'–' if v is None else f'${v:,.0f}'}</td>"
        body += f"<tr><td>{label}</td>{cells}</tr>"
    signed = lambda d: f"{'+' if d >= 0 else '-'}${abs(d):,.0f}"
    run = {n: 0.0 for n in names}
    for y in range(1, years + 1):   # per-year difference and running total against the reference
        per, cum = "<td class='num ref'></td>", "<td class='num ref'></td>"
        for n in names[1:]:
            v, rv = val(res[n], y), val(ref, y)
            if v is None or rv is None:
                per, cum = per + "<td class='num'>–</td>", cum + "<td class='num'>–</td>"
                continue
            run[n] += v - rv
            per += f"<td class='num'><span class='{'up' if v > rv else 'down'}'>{signed(v - rv)}</span></td>"
            last = y == years
            cum += (f"<td class='num'><span class='gap {'up' if run[n] > 0 else 'down'}'>{signed(run[n])}</span></td>" if last else
                    f"<td class='num'><b>{signed(run[n])}</b></td>")
        body += (f"<tr{' class=bottom' if y == 1 else ''}><td>Difference, year {y}</td>{per}</tr>"
                 f"<tr><td>{'<b>Cumulative difference over the term</b>' if y == years else f'Cumulative difference through year {y}'}"
                 f" vs. {escape(names[0])}</td>{cum}</tr>")
    return (f"<h3>Head to head</h3><p class='note'>Each scenario against <b>{escape(names[0])}</b> (the college's latest offer "
            f"when one is picked, else the latest dated). "
            f"Red = costs the college more, green = costs less. New cost = "
            + ("cost above today's, with no step movement and no raise (steps and raises together)." if sq else
               "cost above steps as usual (step cost not counted).") + "</p>"
            f"<table class='h2h'><thead><tr><th></th>{head}</tr></thead><tbody>{body}</tbody></table>")


def reference(res, saved):
    """The head-to-head reference: the latest-dated College scenario picked, else the latest picked (res is in date order)."""
    names = list(res)
    college = [n for n in names if saved.get(n, {}).get("side") == "college"]
    return (college or names)[-1] if names else None


def _scen_path():
    return instance.data_dir() / "scenarios.json"


def saved_scenarios():
    return json.loads(_scen_path().read_text(encoding="utf-8")) if _scen_path().exists() else {}


def versions(name, v):
    """Earlier saved versions of a scenario, newest first, each with a Restore button."""
    hist = v.get("_history") or []
    if not hist:
        return ""
    rows = "".join(f"<li>{escape(h.get('_saved', ''))}: {escape(analyzer.describe(_levers(lambda k: str(h.get(k, '')).strip())[1], int(h.get('years') or 1)))}"
                   f" <form method='post' action='/scenarios/restore' style='display:inline'><input type='hidden' name='name' value='{escape(name)}'>"
                   f"<input type='hidden' name='version' value='{i}'><button class='btn'>Restore</button></form></li>" for i, h in enumerate(hist))
    return f"<details><summary class='note'>{len(hist)} earlier version(s)</summary><ul class='note'>{rows}</ul></details>"


def side_by_side(p, picked):
    """{name: census_cost result} for each picked saved scenario."""
    out = {}
    for name, inputs in picked.items():
        years, levers = _levers(lambda k: str(inputs.get(k, "")).strip())
        out[name] = analyzer.census_cost(p, years, levers)
    return out


@app.get("/scenarios", response_class=HTMLResponse)
def scenarios_page(request: Request, census: str = "", s: list[str] = Query(default=[]), error: str = "", envelope: str = "",
                   start: str = ""):
    if not _unlocked(request):
        return page("Scenarios", "<p><a href='/'>Back</a></p><p class='panel'>Costing is locked. <a href='/census'>Unlock it on the "
                                 "Employee census screen</a>.</p>")
    saved = saved_scenarios()
    ready = {cid: p for cid, p in CENSUS.items() if not p["errors"]}
    err = f"<p class='panel' style='color:#a11'>{escape(error)}</p>" if error else ""
    result = ""
    try:
        env = max(float(envelope.replace("$", "").replace(",", "")), 0.0) if envelope.strip() else 0.0
    except ValueError:
        env, err = 0.0, err + "<p class='panel' style='color:#a11'>Bargaining parameters must be a dollar amount, e.g. 2,500,000</p>"
    if census and s:
        try:
            p = _profile(census)
            res = side_by_side(p, {n: saved[n] for n in sorted((n for n in s if n in saved),
                                                                 key=lambda n: (saved[n].get("date") or "9999", n))})
        except (ValueError, HTTPException) as e:
            res, err = {}, err + f"<p class='panel' style='color:#a11'>{escape(getattr(e, 'detail', None) or str(e))}</p>"
        if res:
            years = max(len(r["years"]) for r in res.values())
            base = {y["year"]: y["baseline"] for r in res.values() for y in r["years"]}
            head = "".join(f"<th>{escape(n)}: cost</th><th>change</th>" for n in res)
            cell = lambda r, y: next((f"<td>${x['scenario']:,.0f}</td><td>{x['change']:+,.0f}</td>" for x in r["years"]
                                      if x["year"] == y), "<td>–</td><td>–</td>")
            body = "".join(f"<tr><td>Year {y}</td><td>${base[y]:,.0f}</td>{''.join(cell(r, y) for r in res.values())}</tr>"
                           for y in range(1, years + 1))
            tot = lambda r, k: sum(x[k] for x in r["years"])
            body += ("<tr><td><b>All years</b></td><td></td>" + "".join(
                f"<td colspan=2><b>{tot(r, 'change'):+,.0f}</b> (one-time {tot(r, 'one_time'):+,.0f}; ongoing in last year "
                f"{r['years'][-1]['ongoing']:+,.0f})</td>" for r in res.values()) + "</tr>")
            notes = "".join(f"<li><b>{escape(n)}</b>: {escape(r['cite'])}" + (f". Not costed (inputs missing): "
                            f"{escape(', '.join(f'{k} x{v}' for k, v in r['missing'].items()))}" if r["missing"] else "") + "</li>"
                            for n, r in res.items())
            result = (f"<div class='panel'><h2>Side by side</h2>{impact_cards(base, res, env)}{cost_chart(base, res)}"
                      f"<p class='note'>Totals only; nothing per employee. Baseline = steps "
                      f"as usual under current terms. Change and fiscal impact = scenario minus baseline, including one-time payments.</p>"
                      f"{head_to_head(res, reference(res, saved))}<h3>By year</h3>"
                      f"<table><thead><tr><th>Year</th><th>Baseline</th>{head}</tr></thead><tbody>{body}</tbody></table>"
                      f"<ul class='note'>{notes}</ul>{breakdown(res)}</div>")
    copts = "".join(f"<option value='{cid}'{' selected' if cid == census else ''}>As of {escape(p['date'])} ({escape(p['fy'])}), "
                    f"{len(p['rows'])} rows</option>" for cid, p in ready.items())
    boxes = "".join(f"<label class='cb'><input type='checkbox' name='s' value='{escape(n)}'{' checked' if n in s else ''}> {escape(n)}</label>"
                    for n in sorted(saved, key=lambda n: (saved[n].get("date") or "9999", n)))
    order = sorted(saved, key=lambda n: (saved[n].get("date") or "9999", n))
    label = lambda v: " ".join(x for x in (SIDES.get(v.get("side"), ""), f"round {v['round']}" if v.get("round") else "",
                                            v.get("date", "")) if x)
    listing = "".join(f"<tr><td class='c'>{escape(n)}</td><td>{escape(label(v))}</td><td class='note'>{escape(analyzer.describe(_levers(lambda k: str(v.get(k, '')).strip())[1], int(v.get('years') or 1)))}</td>"
                      f"<td><a class='btn' href='/scenarios?{urlencode({'start': n})}#new' title='Open a new scenario filled in from this one, as the next round'>Next round</a> "
                      f"<form method='post' action='/scenarios/delete' style='display:inline'><input type='hidden' name='name' value='{escape(n)}'>"
                      f"<button class='btn'>Delete</button></form>{versions(n, v)}</td></tr>" for n, v in ((n, saved[n]) for n in order))
    run = (f"<form class='panel' method='get' action='/scenarios'><h2>Compare</h2><p>Census{tip('census')} <select name='census' title='{escape(TIPS["census"])}'>{copts}</select></p>"
           f"<div class='grid'>{boxes}</div><p>Bargaining parameters{tip('envelope')} $<input name='envelope' size='11' placeholder='optional' "
           f"value='{escape(envelope)}' title='{escape(TIPS["envelope"])}'> total over the term, steps and raises together</p><button class='btn'>Cost side by side</button></form>" if ready and saved else
           "<p class='panel'>" + ("No employee census is loaded: <a href='/census'>load one</a>. " if not ready else "")
           + ("Save a scenario below to compare." if not saved else "") + "</p>")
    prefill_note, prefill_js = "", ""
    if start in saved:   # "Next round": the form starts from that scenario's inputs, one round on
        vals = {k: v for k, v in saved[start].items() if not k.startswith("_")}
        vals["round"] = str(int(vals["round"]) + 1) if str(vals.get("round", "")).isdigit() else ""
        vals["date"], vals["name"] = "", f"{start} (next round)"[:60]
        prefill_note = f"<p class='note'>Filled in from <b>{escape(start)}</b>. Change what moved, give the date, and save.</p>"
        prefill_js = ("<script>(function(v){for(var k in v){var e=document.querySelector('#new [name=\"'+k+'\"]');if(!e)continue;"
                      "if(e.type==='checkbox')e.checked=!!v[k];else e.value=v[k];}})(" + json.dumps(vals).replace("<", "\\u003c") + ");</script>")
    month_opts = "".join(f"<option value='{(k + 6) % 12 + 1}'>{m}</option>" for k, m in enumerate(FY_MONTHS))
    raise_inputs = ("<table class='raises'><thead><tr><th>Raise %</th>" + "".join(f"<th>Year {y}</th>" for y in range(1, 7))
                    + "</tr></thead><tbody>" + "".join(
                        f"<tr><td>{label}{tip('raise' if not sfx else 'raise_group')}</td>" + "".join(f"<td><input name='raise{y}{sfx}' size='4'></td>" for y in range(1, 7)) + "</tr>"
                        for sfx, label in [("", "All groups"), *((f"_{g}", l) for g, l in RAISE_GROUPS.items())])
                    + "</tbody></table><p class='note'>A group's own row replaces the All groups raise for that group in that year.</p>")
    return page("Scenarios", f"""<p><a href="/">Back to comparisons</a> · <a href="/census">Employee census</a></p>{err}{run}{result}
<div class='panel'><h2>Saved scenarios</h2><p class='note'>A scenario is a set of inputs (raises, a lump sum, step freeze, health caps, other employer costs),
not employee data. Saved on this computer only (scenarios.json in the app's data folder), never in the repository.</p>
<table><thead><tr><th>Name</th><th>Bargaining round</th><th>Inputs</th><th></th></tr></thead><tbody>{listing}</tbody></table></div>
{with_tips(f"""<form class='panel' id='new' method='post' action='/scenarios'><h3>New scenario</h3>{prefill_note}
<p>Name{tip('name')} <input name='name' size='30' placeholder='e.g. 3% / 3% with $1,000 ratification'> years{tip('years')} <input name='years' size='2' value='3'></p>
{meta_inputs()}
{raise_inputs}<p>First raise starts in year{tip('raise_from')} <input name='raise_from' size='2' value='1'> month{tip('month')} <select name='month'>{month_opts}</select></p>
<p>Lump sum ${tip('lump')}<input name='lump' size='7'> in year{tip('lump_year')} <input name='lump_year' size='2' value='1'> minimum FTE{tip('lump_min_fte')} <input name='lump_min_fte' size='4'>
<label><input type='checkbox' name='lump_top' value='1'> top step only</label>{tip('lump_top')} PERS-subject{tip('lump_pers')} <select name='lump_pers'><option value='yes'>yes</option>
<option value='no'>no</option></select></p>
<p>No step movement in year(s){tip('freeze')} <input name='freeze' size='6' placeholder='e.g. 2'> · employer health cap $/month{tip('cap')}: employee
<input name='cap_ee_only' size='5'> +spouse <input name='cap_ee_spouse' size='5'> +children <input name='cap_ee_children' size='5'>
family <input name='cap_family' size='5'> · opt-out $/month{tip('opt_out')} <input name='opt_out' size='5'></p>
{college_levers()}<button class='btn'>Save scenario</button></form>""")}{prefill_js}""")


@app.post("/scenarios")
async def scenarios_save(request: Request):
    if not _unlocked(request):
        raise HTTPException(403, "Unlock costing first")
    form = await request.form()
    g = lambda k: str(form.get(k) or "").strip()
    name = " ".join(g("name").split())[:60]
    try:
        if not name:
            raise ValueError("Give the scenario a name")
        _levers(g)
    except ValueError as e:
        return scenarios_page(request, s=[], error=str(e))
    saved = saved_scenarios()
    if g("date") and not re.match(r"^\d{4}-\d{2}-\d{2}$", g("date")):
        return scenarios_page(request, s=[], error="Date must be YYYY-MM-DD")
    entry = {k: g(k) for k in LEVER_FIELDS + META_FIELDS if g(k)}
    prev = saved.get(name)
    if prev:   # saving over a name keeps the old inputs as an earlier version that can be restored
        hist = prev.pop("_history", [])
        if prev != entry:
            hist = [{**prev, "_saved": time.strftime("%Y-%m-%d %H:%M")}] + hist
        entry["_history"] = hist[:MAX_VERSIONS]
    saved[name] = entry
    _scen_path().write_text(json.dumps(saved, indent=1), encoding="utf-8")
    return RedirectResponse("/scenarios", status_code=303)


@app.post("/scenarios/restore")
async def scenarios_restore(request: Request):
    """Put an earlier version back as the current inputs; the current inputs become an earlier version."""
    if not _unlocked(request):
        raise HTTPException(403, "Unlock costing first")
    form = await request.form()
    saved, name = saved_scenarios(), str(form.get("name") or "")
    try:
        cur, i = saved[name], int(str(form.get("version") or ""))
        hist = cur.pop("_history", [])
        old = {k: v for k, v in hist.pop(i).items() if k != "_saved"}
    except (KeyError, ValueError, IndexError):
        raise HTTPException(404, "No such version")
    old["_history"] = ([{**cur, "_saved": time.strftime("%Y-%m-%d %H:%M")}] + hist)[:MAX_VERSIONS]
    saved[name] = old
    _scen_path().write_text(json.dumps(saved, indent=1), encoding="utf-8")
    return RedirectResponse("/scenarios", status_code=303)


@app.post("/scenarios/delete")
async def scenarios_delete(request: Request):
    if not _unlocked(request):
        raise HTTPException(403, "Unlock costing first")
    saved = saved_scenarios()
    saved.pop(str((await request.form()).get("name") or ""), None)
    _scen_path().write_text(json.dumps(saved, indent=1), encoding="utf-8")
    return RedirectResponse("/scenarios", status_code=303)
