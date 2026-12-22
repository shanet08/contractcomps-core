"""Employee census for costing (client setup step 4).

The census is the employer's private data. This module only reads it from memory (pasted text or uploaded bytes) and
never writes anything. Messages name row codes and columns, never values, so nothing from a row can
reach a log or a screen. Outputs elsewhere are totals only.

Tabs (the template Census_Template_blank.xlsx, or the same tables pasted):
  Census      one row per employee or budgeted vacancy, the FIELDS below and no others
  Snapshot    snapshot_date, fiscal_year, source_report, ...
  Rates       line, basis (pct / per_fte / per_month), value, wage_cap, applies_to_units, fiscal_year, source
  Unit rules  unit, group, payroll_steps_per_year, steps_land, top_payroll_step, health_prorated_by_fte, opt_out_monthly
"""
import csv
import datetime
import hashlib
import io
import re

FIELDS = ["row_code", "unit", "group", "classification", "level", "payroll_step", "off_schedule", "pay_basis", "fte",
          "annual_base_salary", "next_step_date", "hire_month", "recurring_extra_pay", "pt_annual_units", "pt_rate",
          "benefit_eligible", "medical_plan", "dental_plan", "vision_plan", "coverage_tier", "pers_tier", "status"]
REQUIRED = ["row_code", "unit", "group", "pay_basis", "fte", "annual_base_salary", "benefit_eligible", "coverage_tier", "pers_tier"]
CHOICES = {"group": {"ft_faculty", "pt_faculty", "classified"}, "off_schedule": {"Y", "N"},
           "pay_basis": {"12_month", "10_month", "hourly"}, "benefit_eligible": {"Y", "N"},
           "coverage_tier": {"ee_only", "ee_spouse", "ee_children", "family", "waived"},
           "pers_tier": {"tier1_2", "opsrp", "not_member"},
           "status": {"active", "leave_without_pay", "sabbatical", "vacant_budgeted"}}
MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
RULE_FIELDS = ["unit", "group", "payroll_steps_per_year", "steps_land", "top_payroll_step", "health_prorated_by_fte",
               "opt_out_monthly"]
# Group and tier names as the published rate sheet file spells them (format of data/lane_insurance_rates_2026-27.csv)
RATE_GROUP = {"ft_faculty": "faculty", "pt_faculty": "ptfaculty", "classified": "classified"}
RATE_TIER = {"EE Only": "ee_only", "EE + Sp/Partner": "ee_spouse", "EE + Child(ren)": "ee_children", "Full Family": "family"}
SMALL = 5     # groups under this size are combined as "other" in exports (privacy)


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, (datetime.date, datetime.datetime)):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _rows(table):
    """[[cells]] with a header row -> (headers, [dict]) skipping blank rows. Headers lower-case."""
    table = [[_cell(c) for c in r] for r in table]
    while table and not any(table[0]):
        table.pop(0)
    if not table:
        return [], []
    hdr = [h.strip().lower() for h in table[0]]
    return hdr, [dict(zip(hdr, r)) for r in table[1:] if any(r)]


def read_text(text):
    """A pasted table (tab-separated from a spreadsheet, or CSV) -> (headers, rows)."""
    text = (text or "").strip("\n")
    first = text.split("\n", 1)[0]
    return _rows(list(csv.reader(io.StringIO(text), delimiter="\t" if "\t" in first else ",")))


def read_xlsx(data):
    """{tab name: (headers, rows)} from workbook bytes, read in memory."""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    return {ws.title.strip().lower(): _rows(list(ws.iter_rows(values_only=True))) for ws in wb}


def _num(v):
    try:
        return float(str(v).replace(",", "").replace("$", "").replace("%", ""))
    except ValueError:
        return None


def fingerprint(*parts):
    h = hashlib.sha256()
    for p in parts:
        h.update(p if isinstance(p, bytes) else (p or "").encode())
    return h.hexdigest()


def load_schedules(path):
    """{(unit, group): {(level, payroll_step): annual}} and their fiscal years, from a public schedule file."""
    out, years = {}, set()
    for r in csv.DictReader(open(path, encoding="utf-8-sig")):
        out.setdefault((r["unit"], r["group"]), {})[(str(int(r["level"])), int(r["payroll_step"]))] = float(r["annual"])
        years.add(r["fiscal_year"])
    return out, years


def load_premiums(path):
    """{census group: {(plan, tier): employer $ per month}} from the published rate sheet."""
    out = {}
    for r in csv.DictReader(open(path, encoding="utf-8-sig")):
        for g, rg in RATE_GROUP.items():
            if r["group"] == rg and r["tier"] in RATE_TIER:
                out.setdefault(g, {})[(r["plan"], RATE_TIER[r["tier"]])] = float(r["employer"])
    return out


def check(hdr, rows, schedules=None, premiums=None):
    """(clean rows, errors, warnings). Errors block costing; messages never contain cell values."""
    errors, warnings = [], []
    extra = [h for h in hdr if h and h not in FIELDS]
    if extra:
        errors.append("Remove these columns (not on the census template; the census must not hold names, IDs or "
                      "other personal fields): " + ", ".join(extra))
    missing = [f for f in REQUIRED + ["level", "payroll_step"] if f not in hdr]
    if missing:
        errors.append("Missing columns: " + ", ".join(missing))
    if errors:
        return [], errors, warnings
    schedules, premiums = schedules or {}, premiums or {}
    seen, clean = set(), []
    for i, r in enumerate(rows, 2):
        code, n_errors = r.get("row_code") or f"(sheet row {i})", len(errors)
        bad = lambda col, why: errors.append(f"row {code}: {col} {why}")
        if code in seen:
            bad("row_code", "is a duplicate")
        seen.add(code)
        for f in REQUIRED:
            if not r.get(f):
                bad(f, "is blank")
        for f, ok in CHOICES.items():
            if r.get(f) and r[f] not in ok:
                bad(f, "is not one of: " + ", ".join(sorted(ok)))
        for f in ("next_step_date", "hire_month"):
            if r.get(f) and not MONTH.match(r[f][:7] if len(r[f]) == 10 else r[f]):
                bad(f, "is not YYYY-MM")
        fte, sal = _num(r.get("fte")), _num(r.get("annual_base_salary"))
        if fte is None or not 0 < fte <= 1:
            bad("fte", "must be a number above 0 and at most 1")
        if sal is None or sal <= 0:
            bad("annual_base_salary", "must be a positive number")
        nums = {f: _num(r.get(f)) if r.get(f) else 0.0 for f in ("recurring_extra_pay", "pt_annual_units", "pt_rate")}
        for f, v in nums.items():
            if v is None or v < 0:
                bad(f, "must be a number of 0 or more")
        group = r.get("group")
        if group == "pt_faculty" and not (nums["pt_annual_units"] and nums["pt_rate"]):
            warnings.append(f"row {code}: PT faculty without pt_annual_units and pt_rate; costed from annual_base_salary")
        sched = schedules.get((r.get("unit"), group), {})
        level = str(int(_num(r["level"]))) if _num(r.get("level")) is not None else (r.get("level") or "")
        step = int(_num(r["payroll_step"])) if _num(r.get("payroll_step")) is not None else None
        off = r.get("off_schedule") == "Y"
        if sched and not off:
            if (level, step) not in sched:
                bad("level/payroll_step", "is not on the unit's salary schedule (mark off_schedule Y if paid off schedule)")
            elif fte and sal and abs(sal / (sched[(level, step)] * fte) - 1) > 0.01:
                warnings.append(f"row {code}: annual_base_salary differs from the schedule x FTE by more than 1%")
        plan = ", ".join(r[f] for f in ("medical_plan", "dental_plan", "vision_plan") if r.get(f))
        tier = r.get("coverage_tier")
        if r.get("benefit_eligible") == "Y" and tier not in (None, "", "waived"):
            if not plan:
                bad("medical_plan", "is blank for a covered employee")
            elif premiums.get(group) is not None and (plan, tier) not in premiums[group]:
                warnings.append(f"row {code}: plan and coverage_tier are not on the premium sheet; health not costed")
        if r.get("benefit_eligible") == "N" and tier not in (None, "", "waived"):
            warnings.append(f"row {code}: benefit_eligible is N but a coverage tier is given; health not costed")
        nsd = r.get("next_step_date", "")
        if len(errors) == n_errors:
            pt = group == "pt_faculty" and nums["pt_annual_units"] and nums["pt_rate"]
            clean.append({
                "row_code": code, "unit": r["unit"], "group": group, "classification": r.get("classification") or "", "level": level, "payroll_step": step,
                "off_schedule": off or not sched, "fte": fte, "extra_pay": nums["recurring_extra_pay"],
                "salary": nums["pt_annual_units"] * nums["pt_rate"] if pt else sal,
                "step_month": int(nsd[5:7]) if nsd and MONTH.match(nsd[:7]) else None, "next_step": nsd[:7],
                "status": r.get("status") or "active",
                "plan": plan if r.get("benefit_eligible") == "Y" else None,
                "health_tier": None if r.get("benefit_eligible") != "Y" else ("waive" if tier == "waived" else tier),
                "pers_tier": None if r["pers_tier"] == "not_member" else r["pers_tier"]})
    return clean, errors, warnings


def read_rates(hdr, rows, units, fy=""):
    """({unit: engine rates}, {unit: PERS pickup share}, errors, warnings). Values in pct are percents: 1.45 = 1.45%.
    A row whose fiscal_year is later than the census year `fy` changes that line from that year on: it goes into
    rates[unit]["by_year"][scenario year] (a full rates dict), e.g. the 2027-29 PERS employer rate.
    A row for a year already over is used only where the census year has no row of its own, with a warning."""
    rates, pickup, errors = {u: {"pers_employer": {}, "lines": {}} for u in units}, {}, []
    now, past, later, blank, warnings = [], [], {}, [], []      # later: {scenario year: [row]}
    base_year = int(fy[:4]) if re.match(r"^\d{4}-\d{2}$", fy or "") else None

    def units_of(r):
        return [u.strip() for u in (r.get("applies_to_units") or "").split(",") if u.strip()] or list(units)

    def apply_row(target, r, name, basis, v):
        for u in units_of(r):
            if u not in target:
                continue
            if name.startswith("pers_employer_"):
                target[u]["pers_employer"][name[len("pers_employer_"):]] = v / 100
            elif name == "pers_pickup":
                if target is rates:
                    pickup[u] = v / 100
                else:
                    target[u]["pers_pickup_pct"] = v / 100
            else:
                line = {"pct": v / 100} if basis == "pct" else {"per_fte": v * (12 if basis == "per_month" else 1)}
                if _num(r.get("wage_cap")):
                    line["cap"] = _num(r["wage_cap"])
                target[u]["lines"][name] = line

    for r in rows:
        name, basis, v = (r.get("line") or "").strip(), (r.get("basis (pct / per_fte / per_month)") or r.get("basis") or "").strip(), _num(r.get("value"))
        if not name:
            continue
        if r.get("value") in (None, ""):
            blank.append(name)
            continue
        if v is None or basis not in ("pct", "per_fte", "per_month") or (basis == "pct" and not 0 <= v <= 100):
            errors.append(f"Rates line {name}: basis must be pct, per_fte or per_month, and a pct value is a percent from 0 to 100")
            continue
        ry = (r.get("fiscal_year") or "").strip()
        start, end = (int(ry[:4]), int(ry[:2] + ry[5:])) if re.match(r"^\d{4}-\d{2}$", ry) else (0, 0)
        if ry and end <= start:
            errors.append(f"Rates line {name}: fiscal_year must look like 2027-28, or be blank for the census year")
        elif base_year and start > base_year:
            later.setdefault(start - base_year + 1, []).append((r, name, basis, v))
        elif base_year and ry and end <= base_year:     # 2025-27 still covers a 2026-27 census
            past.append((ry, r, name, basis, v))
        else:
            now.append((r, name, basis, v))
    have = {(u, name) for r, name, _, _ in now for u in units_of(r)}
    for ry, r, name, basis, v in sorted(past, key=lambda x: x[0]):
        apply_row(rates, r, name, basis, v)
        if any((u, name) not in have for u in units_of(r)):
            warnings.append(f"Rates line {name}: no {fy} row, so the latest earlier rate is used ({ry} on file)")
    for row in now:
        apply_row(rates, *row)
    filled = {row[1] for rs in later.values() for row in rs}
    known = {n for _, n in have} | {x[2] for x in past}
    warnings += [f"Rates line {n}: no value, so it is not costed" for n in dict.fromkeys(blank) if n not in known | filled]
    warnings += [f"Rates line {n}: no rate for {fy or 'the census year'}, so it is costed only from its first later year"
                 for n in sorted(filled - known)]
    current = rates
    for y in sorted(later):
        current = {u: {**x, "pers_employer": dict(x["pers_employer"]), "lines": {k: dict(l) for k, l in x["lines"].items()}}
                   for u, x in current.items()}
        for r, name, basis, v in later[y]:
            apply_row(current, r, name, basis, v)
        for u in units:
            rates[u].setdefault("by_year", {})[y] = current[u]
    return rates, pickup, errors, warnings


def employer_costs(path):
    """Rows of the published payroll tax and paid leave file (data/employer_costs.csv)."""
    return list(csv.DictReader(open(path, encoding="utf-8-sig"))) if path else []


def add_statutory(text, costs):
    """Rates-tab text with the statutory lines a college pays added, except lines the text already has. Lines each
    employer has its own rate for (PERS, unemployment, workers' comp) are added blank, so a missing one is visible."""
    hdr, rows = read_text(text)
    hdr = hdr + [h for h in RATE_COLS if h not in hdr]
    have = {r.get("line") for r in rows}
    rows += [r for r in costs if r["line"] and r["college_pays"] == "Y" and r["line"] not in have]
    have |= {r.get("line") for r in rows}
    rows += [{"line": x, "basis": "pct"} for x in RATE_LINES if x not in have]
    out = io.StringIO()
    w = csv.DictWriter(out, hdr, delimiter="\t", lineterminator="\n", extrasaction="ignore", restval="")
    w.writeheader()
    w.writerows(rows)
    return out.getvalue()


def read_rules(rows, needed):
    """{(unit, group): rule} for every (unit, group) in the census, plus errors."""
    rules, errors = {}, []
    for r in rows:
        r = {k.split(" ")[0]: v for k, v in r.items()}     # "steps_land (july_1 / step_date)" reads as steps_land
        if r.get("unit") and r.get("group"):
            rules[(r["unit"], r["group"])] = r
    for key in sorted(needed):
        if key not in rules:
            errors.append(f"Unit rules: no row for {key[0]} {key[1]}")
    return rules, errors


def build(census, rates_tab, rules_tab, snapshot, schedules, premiums, raw=b""):
    """A costing profile: the snapshot plus everything project() needs. census/rates_tab/rules_tab are
    (headers, rows) pairs; snapshot {snapshot_date, fiscal_year, ...}; raw = the bytes or text loaded,
    for the fingerprint. Returns {"rows", "groups", "errors", "warnings", "fingerprint", "date", "fy", ...}."""
    sched_by, sched_years = schedules
    rows, errors, warnings = check(*census, sched_by, premiums)
    snap = {k.split(" ")[0]: v for k, v in snapshot.items()}
    date, fy = snap.get("snapshot_date", ""), snap.get("fiscal_year", "")
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date or ""):
        errors.append("Snapshot: snapshot_date must be YYYY-MM-DD")
    if not re.match(r"^\d{4}-\d{2}$", fy or ""):
        errors.append("Snapshot: fiscal_year must look like 2026-27")
    elif sched_years and fy not in sched_years:
        warnings.append(f"Snapshot: the salary schedules on file are for {', '.join(sorted(sched_years))}, not {fy}")
    units = sorted({r["unit"] for r in rows})
    rates, pickup, e2, w2 = read_rates(*rates_tab, units, fy)
    rules, e3 = read_rules(rules_tab[1], {(r["unit"], r["group"]) for r in rows})
    errors += e2 + e3
    warnings += w2
    groups = {}
    for (u, g), rule in rules.items():
        if u not in units:
            continue
        sched = sched_by.get((u, g), {})
        per_year, top = _num(rule.get("payroll_steps_per_year")), _num(rule.get("top_payroll_step"))
        if sched and (not per_year or not top):
            errors.append(f"Unit rules {u} {g}: payroll_steps_per_year and top_payroll_step are needed")
        if (rule.get("steps_land") or "july_1") not in ("july_1", "step_date"):
            errors.append(f"Unit rules {u} {g}: steps_land must be july_1 or step_date")
        terms = {"premiums": premiums.get(g, {}), "health_prorated": rule.get("health_prorated_by_fte") == "Y"}
        if u in pickup:
            terms["pers_pickup_pct"] = pickup[u]
        if _num(rule.get("opt_out_monthly")) is not None:
            terms["opt_out_monthly"] = _num(rule["opt_out_monthly"])
        groups[(u, g)] = {"terms": terms, "rates": rates.get(u, {}), "schedule": sched,
                          "steps_per_year": int(per_year or 0), "top": int(top or 0), "steps_land": rule.get("steps_land") or "july_1"}
    fy_end = f"20{fy[5:7]}-06" if re.match(r"^\d{4}-\d{2}$", fy or "") else ""
    for r in rows:
        r["step_in_year1"] = False      # year 1 is the census year: people are already placed
        if groups.get((r["unit"], r["group"]), {}).get("steps_land") != "step_date":
            r["step_month"] = None     # unit moves everyone in July
        elif r["step_month"] is None and r["payroll_step"] is not None:
            warnings.append(f"row {r['row_code']}: no next_step_date; the step is costed as landing in July")
        elif r["next_step"] <= date[:7]:
            warnings.append(f"row {r['row_code']}: next_step_date is not after the snapshot date")
        else:
            r["step_in_year1"] = r["next_step"] <= fy_end
    return {"rows": rows, "groups": groups, "errors": errors, "warnings": warnings, "date": date, "fy": fy,
            "source": snap.get("source_report", ""), "fingerprint": fingerprint(raw)}


def totals(profile):
    """Reconciliation: headcount, FTE and base payroll by unit and group (step 5 of client setup)."""
    out = {}
    for r in profile["rows"]:
        t = out.setdefault(f"{r['unit']} {r['group']}", {"employees": 0, "fte": 0.0, "base_payroll": 0.0, "vacant": 0})
        t["employees"] += 1
        t["vacant"] += r["status"] == "vacant_budgeted"
        t["fte"] = round(t["fte"] + r["fte"], 3)
        t["base_payroll"] = round(t["base_payroll"] + r["salary"] + r["extra_pay"], 2)
    return out


def combine_small(groups):
    """For exports: groups with fewer than SMALL employees are summed into one "other" row."""
    out, other = {}, {}
    for name, g in groups.items():
        if g.get("employees", 0) >= SMALL:
            out[name] = g
            continue
        for k, v in g.items():
            if isinstance(v, (int, float)):
                other[k] = round(other.get(k, 0) + v, 2)
    if other:
        out[f"other (groups under {SMALL})"] = other
    return out


GUIDE = {"row_code": "Any unique made-up code (a row number is fine). Never an employee ID.",
         "unit": "Bargaining unit name; must match the Unit rules tab and the pay schedule file",
         "group": "ft_faculty, pt_faculty or classified", "classification": "Optional. Job class or title code",
         "level": "Schedule level or range, as on the pay schedule", "payroll_step": "Step code, as on the pay schedule",
         "off_schedule": "Optional. Y if red-circled or off schedule", "pay_basis": "12_month, 10_month or hourly",
         "fte": "0 to 1.0", "annual_base_salary": "Annual base pay, FTE-adjusted, rounded to the dollar",
         "next_step_date": "Optional. YYYY-MM", "hire_month": "Optional. YYYY-MM",
         "recurring_extra_pay": "Optional. Annual $ of stipends, differentials, longevity",
         "pt_annual_units": "PT faculty: annual load units or contact hours", "pt_rate": "PT faculty: $ per unit or hour",
         "benefit_eligible": "Y or N", "medical_plan": "Plan name exactly as on the rate sheet", "dental_plan": "As on the rate sheet",
         "vision_plan": "As on the rate sheet", "coverage_tier": "ee_only, ee_spouse, ee_children, family or waived",
         "pers_tier": "tier1_2, opsrp or not_member", "status": "Optional. active, leave_without_pay, sabbatical or vacant_budgeted"}
RATE_GUIDE = {"line": "Cost line name. pers_employer_tier1_2, pers_employer_opsrp and pers_pickup feed PERS; any other name "
                      "(social_security, medicare, paid_leave_oregon, unemployment, ...) is an employer payroll cost.",
              "basis": "pct = percent of pay; per_fte = $ per 1.0 FTE per year; per_month = $ per 1.0 FTE per month.",
              "value": "The rate. For pct write the percent as shown: 1.45 means 1.45%, 20.5 means 20.5%.",
              "wage_cap": "Optional. Pay above this annual amount is not charged (e.g. the Social Security wage base).",
              "applies_to_units": "Optional. Units this line applies to, comma separated. Blank = every unit.",
              "fiscal_year": "Optional. Blank or the census year = current rate. A later year (e.g. 2027-28) changes the line "
                             "from that year on, e.g. the next biennium's PERS rate.",
              "source": "Optional. Where the rate comes from (e.g. PERS rate letter, payroll)."}
RULE_GUIDE = {"unit": "Bargaining unit name, exactly as in the Census tab.", "group": "ft_faculty, pt_faculty or classified.",
              "payroll_steps_per_year": "How many payroll steps a person moves each year (1, or 2 when the schedule uses half steps).",
              "steps_land": "When people move up a step. july_1 = everyone on July 1 (start of the fiscal year). step_date = "
                            "each person on their own next_step_date (e.g. hire anniversary). Use what the contract's step "
                            "article says. Blank = july_1.",
              "top_payroll_step": "The highest payroll step on this group's schedule. Nobody moves past it.",
              "health_prorated_by_fte": "Y = the college's health contribution is scaled by FTE (0.5 FTE gets half). N = the "
                                        "full contribution for anyone eligible. Check the contract's insurance article.",
              "opt_out_monthly": "$ per month paid to an employee who waives college medical coverage. Blank if none."}
SNAP_GUIDE = {"field": "Leave these three names as they are.", "value": "Fill in the value for each field.",
              "help": "What each field means."}
RATE_LINES = ["pers_employer_tier1_2", "pers_employer_opsrp", "pers_pickup", "social_security", "medicare", "unemployment",
              "workers_comp"]
RATE_COLS = ["line", "basis", "value", "wage_cap", "applies_to_units", "fiscal_year", "source"]


def template_xlsx(costs=()):
    """Blank census workbook (README, Census, Snapshot, Rates, Unit rules) whose headers are exactly what build() reads.
    costs: employer_costs() rows, to fill in the statutory lines on the Rates tab."""
    import openpyxl
    from openpyxl.comments import Comment
    from openpyxl.styles import Font
    from openpyxl.worksheet.datavalidation import DataValidation
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "README"
    for line in ["ContractComps employee census template (blank). Employer data once filled in: keep it on the employer's systems.",
                 "No names, employee IDs, SSNs, birth dates, addresses or demographics. Do not add or rename columns: extra columns stop the load.",
                 "Fill Census (one row per employee or budgeted vacancy), Snapshot, Rates and Unit rules, then upload this file on the Employee census screen.",
                 "Rates: pct values are percents (1.45 means 1.45%). per_fte is $ per FTE per year; per_month is $ per FTE per month.",
                 "Unit rules: one row per unit and group in the census. steps_land is july_1 or step_date; health_prorated_by_fte is Y or N.",
                 "", "Census column guide:"]:
        ws.append([line])
    for f in FIELDS:
        ws.append([f, "required" if f in REQUIRED else "optional", GUIDE.get(f, "")])
    for title, guide in [("Rates", RATE_GUIDE), ("Unit rules", RULE_GUIDE)]:
        ws.append([""])
        ws.append([f"{title} column guide:"])
        for f, text in guide.items():
            ws.append([f, "", text])
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["C"].width = 70
    for title, rows in [("Census", [FIELDS]),
                        ("Snapshot", [["field", "value", "help"], ["snapshot_date", "", "YYYY-MM-DD, the date the payroll report was run"],
                                      ["fiscal_year", "", "e.g. 2026-27"], ["source_report", "", "Which report the rows came from"]]),
                        ("Rates", [RATE_COLS] + [[_num(r[h]) if h in ("value", "wage_cap") else r.get(h, "") for h in RATE_COLS]
                                                 for r in read_text(add_statutory("", costs))[1]]),
                        ("Unit rules", [RULE_FIELDS])]:
        s = wb.create_sheet(title)
        for r in rows:
            s.append(r)
        guide = {"Census": GUIDE, "Snapshot": SNAP_GUIDE, "Rates": RATE_GUIDE, "Unit rules": RULE_GUIDE}[title]
        for c in s[1]:
            c.font = Font(bold=True)
            if guide.get(c.value):      # hover note on each header
                c.comment = Comment(guide[c.value], "ContractComps", width=320, height=140)
            s.column_dimensions[c.column_letter].width = max(12, len(str(c.value)) + 2)
        s.freeze_panes = "A2"
        lists = {"Census": {f: sorted(CHOICES[f]) for f in CHOICES}, "Rates": {"basis": ["pct", "per_fte", "per_month"]},
                 "Unit rules": {"steps_land": ["july_1", "step_date"], "health_prorated_by_fte": ["Y", "N"]}}.get(title, {})
        for c in s[1]:
            if c.value in lists:        # dropdowns on coded columns
                dv = DataValidation(type="list", formula1='"' + ",".join(lists[c.value]) + '"', allow_blank=True)
                s.add_data_validation(dv)
                dv.add(f"{c.column_letter}2:{c.column_letter}2000")
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
