"""Phase 6: wage raises as numbers, and CPI-linked raises resolved to a percentage.

amount_numbers() pulls the percents and dollar amounts out of a raise description, leaving out
years, dates and worked examples ("e.g. 0.5% if ..."), so a contract's raise clause and a
comparison table can be checked against each other. resolve() turns a CPI-linked raise
(named index, floor, cap, add-on, multiplier) into the actual percent once the CPI is published."""
import re

_DROP = [r"\(?\d+(?:\.\d+)?%\)?\s+step\b", r"\(e\.g\.[^)]*\)", r"\be\.g\.,?[^;)]*", r"\b(?:19|20)\d\d(?:\s*[-/]\s*(?:19|20)?\d\d)?\b", r"\bFY\s*\d\d(?:\s*-\s*\d\d)?\b",
         r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}\b"]
_NUM = re.compile(r"\$\s?([\d,]+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s?%")


def amount_numbers(text):
    """{floats} of every '$n' and 'n%' in text, after dropping years, dates and examples."""
    t = str(text or "")
    for rx in _DROP:
        t = re.sub(rx, " ", t, flags=re.I)
    found = {float((d or p).replace(",", "")) for d, p in _NUM.findall(t)}
    # a multiplier such as "CPI-U x 1.015" is a 1.5% add-on
    return found | {round(float(m) * 100 - 100, 4) for m in re.findall(r"[x×*]\s*(1\.\d+)\b", t)}


def resolve(cpi, floor=None, cap=None, plus=0.0, times=1.0, total_cap=None):
    """Percent raise from a published CPI change (in percent): clamp to [floor, cap], add any
    fixed add-on, then apply a multiplier, then cap the total
    (Rogue professionals p.88: CPI-U plus 1.5%, total not to exceed 3.5%)."""
    p = cpi
    if floor is not None:
        p = max(p, floor)
    if cap is not None:
        p = min(p, cap)
    total = round(((1 + (p + plus) / 100) * times - 1) * 100, 4)
    return total if total_cap is None else min(total, total_cap)


MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
ACADEMIC = ("faculty", "instructor", "adult basic skills")   # 9-month, academic-year groups


def year_cell(cell, academic):
    """Rows of the raises-by-fiscal-year table from one year cell such as 'Jul 2025: 3.0%',
    '2025-26: 4.75%' or 'Sep 2026, 2027: 3%'. First-paid for academic-year staff (Shane, Dec 8):
    unless the contract says, the first regular payday after fall term starts (end of September)."""
    head, _, amount = str(cell or "").partition(":")
    if not amount or not amount.strip():
        return []
    out = []
    m = re.match(r"\s*([A-Za-z]{3})[a-z]*\s+(\d{4})((?:\s*,\s*\d{4})*)\s*$", head)
    f = re.match(r"\s*(?:FY\s*)?(\d{2,4})(?:\s*-\s*(\d{2,4}))?\s*$", head)
    if m and m.group(1).lower() in MONTHS:
        month = MONTHS[m.group(1).lower()]
        years = [int(m.group(2))] + [int(y) for y in re.findall(r"\d{4}", m.group(3))]
        dates = [(y, month, False) for y in years]
    elif f:
        start = int(f.group(1)) if f.group(2) else int(f.group(1)) - 1   # "FY24" = 2023-24
        start = start + 2000 if start < 100 else start
        dates = [(start, 7, True)]                                      # fiscal-year label: Jul 1 assumed
    else:
        return [{"fiscal_year": "", "effective": head.strip(), "effective_assumed": False, "first_paid": "",
                 "first_paid_assumed": False, "amount": amount.strip(), "kind": kind(amount)}]
    for y, month, assumed in dates:
        fy = y if month >= 7 else y - 1
        paid = f"{y}-09-30" if academic and month in (7, 8, 9) else ""
        out.append({"fiscal_year": f"{fy}-{str(fy + 1)[2:]}", "effective": f"{y}-{month:02d}-01",
                    "effective_assumed": assumed, "first_paid": paid, "first_paid_assumed": bool(paid),
                    "amount": amount.strip(), "kind": kind(amount)})
    return out


def kind(amount):
    a = amount.lower()
    if "formula" in a:
        return "formula"
    if "cpi" in a or "inflation" in a or "cola minus" in a:
        return "cpi"
    if "$" in a:
        return "flat"
    return "percent" if "%" in a else "none"


def rogue_faculty_base(rcc_max, comparator_now, comparator_before, cpi):
    """Rogue RCCEA full-time faculty top step for the next year (contract Appendix A), approximated:
    Rogue's current top x (1 + Dec-Dec CPI-U) x the comparators' average top-salary growth.
    Approximate (Shane closed Phase 6 on this, Dec 8): from 3 of 12 comparators it gives FY26-27 within 0.35%.
    shortcut: ignores the retirement-share adjustment and missing comparators; replace with Rogue's worksheet if obtained."""
    growth = (sum(comparator_now) / len(comparator_now)) / (sum(comparator_before) / len(comparator_before))
    return round(rcc_max * (1 + cpi / 100) * growth, 2)
