"""Reference-employee inputs read from shown contract records (Shane, Dec 9: median step, family tier).

Each reader returns (value, how) or (None, reason). Text it can't read safely is left out, never guessed."""
import re
import statistics

MONEY = r"\$?\s?(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
FAMILY = r"(?:full[\s-]*family|family|ff\b|spouse\s*&\s*child(?:ren)?)"


def family_monthly(fields):
    """Employer $ per month for family coverage. Reads a monthly_cap like '... Family $1,953',
    'FF $2,820.68' or 'Emp & Spouse & Children: 2,300.00, 2,370.00' (several years listed: the last one,
    the latest, is used), or a published rate row (tier 'full family', 'College pays $X of ...')."""
    if re.search(FAMILY, str(fields.get("tier") or ""), re.I):
        m = re.search(r"college pays \$([\d,]+(?:\.\d+)?)", str(fields.get("cost_sharing_rule") or ""), re.I)
        if m:
            v = float(m.group(1).replace(",", ""))
            return v, f"family tier employer contribution ${v:,.2f}/month (published rate)"
    cap = str(fields.get("monthly_cap") or "")
    for seg in re.split(r";", cap):
        if not re.search(FAMILY, seg, re.I):
            continue
        vals = [float(x.replace(",", "")) for x in re.findall(MONEY, seg)]
        vals = [v for v in vals if v >= 100 and not (1990 <= v <= 2100 and v.is_integer())]   # skip years
        if vals:
            return vals[-1], f"family tier employer contribution ${vals[-1]:,.2f}/month"
    return None, "no family-tier dollar amount in the contract's employer contribution"


def family_share(fields):
    """Employer share of the family premium ('90% (full family)', or a single '90%'), or None."""
    pct = str(fields.get("employer_share_pct") or "")
    m = re.search(rf"(\d+(?:\.\d+)?)\s*%\s*\(?\s*{FAMILY}", pct, re.I)
    if m:
        return float(m.group(1)) / 100
    nums = re.findall(r"(\d+(?:\.\d+)?)\s*%", pct)
    return float(nums[0]) / 100 if len(nums) == 1 and pct.strip().endswith("%") else None


def pickup(fields):
    """Share of pay the college pays as the employee's PERS contribution: 0.06, 0.0, or None if unclear."""
    pct = str(fields.get("pers_pickup_pct") or "")
    who = str(fields.get("who_pays") or "").lower()
    if "no longer pay" in who or "employee pays" in who or re.search(r"\b(?:employees?|members?|faculty)\b[^.]*\bcontribute", who):
        return 0.0, "employee pays the 6% (no pickup)"
    m = re.search(r"(\d+(?:\.\d+)?)\s*%", pct)
    if m and re.search(r"college|occc|employer", who):
        return float(m.group(1)) / 100, f"college picks up {m.group(1)}%"
    if re.search(r"picks? up|pays? the (?:required )?employee(?:'s)? contribution|pays the employee's pers", who):
        return 0.06, "college picks up the employee's 6%"
    return None, "pickup not stated"


def annual(values):
    """Step amounts of one schedule line as annual dollars, or None for hourly/daily lines."""
    v = [float(str(x).replace("$", "").replace(",", "")) for x in values if str(x).strip()]
    if not v:
        return None
    if min(v) >= 15000:
        return v
    if 1500 <= min(v) and max(v) < 15000:      # monthly schedule
        return [x * 12 for x in v]
    return None                                  # hourly or per-credit: not a full-time salary


TARGET_FY = 2026   # compare on 2026-27 or the latest earlier year a contract has (Lane's published year)


def line_year(name):
    """Fiscal start year a schedule line is for ('| 2025-2026', '2026-27 LEVEL 1', '| 23-24', '2023/4'), or None."""
    tail = name.split("|")[-1]
    m = re.search(r"\b(20\d\d|\d\d)\s*[-/]\s*(?:20)?\d{1,2}\b", tail)
    if not m:
        return None
    y = int(m.group(1))
    return y + 2000 if y < 100 else y


def latest_year(text, amount=None):
    """Year a health figure is dated: the last year named before the amount in the quote (later plan
    years listed after it, with no amounts, don't count); without an amount, the latest year. None if no year."""
    text = text or ""
    if amount is not None:
        for form in (f"{amount:,.2f}", f"{amount:.2f}", f"{amount:,.0f}", f"{amount:.0f}"):
            i = text.find(form)
            if i >= 0:
                text = text[:i]
                ys = [int(y) for y in re.findall(r"\b(20\d\d)\b", text)]
                return ys[-1] if ys else None
    ys = [int(y) for y in re.findall(r"\b(20\d\d)\b", text)]
    return max(ys) if ys else None


def schedule_points(lines, step=None):
    """Entry, chosen step, median step and top salary of the contract's schedule in its latest year (<= TARGET_FY):
    each point is taken per unflagged annual line, then the median across lines (the middle level of a grid).
    Returns ({'year', 'entry', 'step', 'median', 'top', 'lines'}, how) or (None, why)."""
    usable = [(int(l["year"]) if l.get("year") else line_year(l.get("schedule", "")), a, ranged(l)) for l in lines
              if (not l.get("flags") or ranged(l)) and (a := annual(l["values"].split(";")))]
    if not usable:
        return None, "no annual schedule"
    year = max((y for y, _, _ in usable if y and y <= TARGET_FY), default=None)
    if year is None and any(y for y, _, _ in usable):
        return None, f"no schedule for {TARGET_FY}-{(TARGET_FY + 1) % 100:02d} or earlier"
    rows = [(a, r) for y, a, r in usable if y == year or (year is None and y is None)]   # undated lines only when none is dated
    grid = [a for a, _ in rows]
    stepped = [a for a, r in rows if not r]   # range-only lines (entry and maximum) have no middle or numbered step
    mid = lambda xs: round(statistics.median(xs), 2)
    at = [a[step - 1] for a in stepped if step and len(a) >= step]
    full = [a for a in grid if len(a) > 1] or [[None]]   # one-value lines (a single printed step) have no entry or top
    pts = {"year": year, "entry": mid([a[0] for a in full]) if full[0][0] is not None else None,
           "median": mid([statistics.median(a) for a in stepped]) if stepped else None, "top": mid([a[-1] for a in full]) if full[0][0] is not None else None,
           "step": mid(at) if at else None, "lines": len(grid)}
    return pts, f"{fy_label(year)}, median of {len(grid)} schedule line(s)"


def ranged(line):
    """A published pay range (entry and maximum only, no steps between), flagged 'range only' in the data."""
    return str(line.get("flags") or "").startswith("range only")


def fy_label(year):
    return f"{year}-{(year + 1) % 100:02d}" if year else "year not stated"


def median_step_salary(lines):
    """Median-step salary of the contract's main schedule in its latest year: for each unflagged annual
    line of that year take its middle step, then the median across lines (the middle level of a grid)."""
    pts, how = schedule_points(lines)
    if pts and pts["median"] is None:
        return None, f"{how}: entry and maximum only, no steps, so no median step"
    return (pts["median"], f"median step, {how}") if pts else (None, how)
