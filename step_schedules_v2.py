"""Step percentages calculated from the salary schedules printed in each contract. No model calls.

    python step_schedules_v2.py         # writes step_schedules_v2.csv, prints a per-contract summary

v2 (2026-12-06): copy of step_schedules.py (left unchanged) with per-contract parsers added for
COCC Faculty 2023-26 p48, Columbia Gorge faculty chart p60-65, Clackamas full-time p24 and
Rogue full-time p111; right-aligned ragged rows for Oregon Coast; column names written out
where the header did not parse; CSV columns limited to the eleven asked for.

How it works
* Pages: contractcomps.pdftext.read_pages (PDF page and printed page kept separate). A page is a
  schedule candidate when it carries many money amounts and schedule words (step, range, grade...).
* Tables: lines are split into a text label plus a trailing run of amounts. Consecutive such lines
  form a block. Orientation is chosen per block so we walk along steps:
    - rows are steps when the row labels run 1,2,3... (or down 15,14,...): walk each column;
    - otherwise each row is one schedule line (a range/grade/level/year) and its columns are steps.
* Checks: every amount used must appear in that page's text as printed. Lines need >= 3 steps and
  amounts that rise step to step. A step % below 0 or above 15 is flagged, not dropped.
* PER_FILE holds the per-contract choices (pages to use or skip, notes), after reading each contract.
"""
import csv, re, statistics, sys
from pathlib import Path

from contractcomps.pdftext import read_pages

HERE = Path(__file__).parent
PDFS = HERE / "pdfs"
OUT = HERE / "step_schedules_v2.csv"

AMT = re.compile(r"^\$?(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)$")
KW = re.compile(r"salary|schedule|step|range|grade|level|placement|hourly|wage|rate", re.I)
MIN_AMOUNTS = 20

# Per-contract choices made after reading the pages. pages: only these; skip: never these.
PER_FILE = {
    # p20-21 full-time schedule one step per line (probationary tracks A/B/C, then tenured);
    # p22-23 summer per-LU rates are % of base by year, not steps; p23-24 adjunct per-LU schedule.
    "Central_Oregon_CC_Faculty_Forum_2026_2029_new.pdf": {
        "pages": [20, 23], "single_column": True, "merge": {20: 21, 23: 24}, "after": {23: "10.4 Adjunct"},
        "groups": {20: "full-time faculty", 23: "adjunct faculty"}},
    # Full-time pages print each step as four rows (Annual, Monthly 12, Monthly 9, Daily) under year
    # columns; step numbers sit outside the text order, so steps are taken as the Annual rows in order.
    # Part-time pages print plain whole numbers or rates under year columns, one row per step.
    # p11 is a workload table, not pay.
    "Oregon_Coast_CC_Faculty_AFT_6020.pdf": [
        {"pages": list(range(41, 57)), "keep": r"Annual", "plain_ints": True, "unit_group": "full-time faculty"},
        {"pages": list(range(57, 72)), "plain_ints": True, "first_token_label": True, "unit_group": "part-time faculty"},
    ],
    # p113 full-time schedule, step 0 is the top; p61/63 extra and summer teaching rates are left out.
    "Mt_Hood_CC_Full_time_faculty_FTFA_2022_2026.pdf": {"pages": [113], "unit_group": "full-time faculty"},
    # levels by accumulated work hours ("1 0 – 1000 $36.48"); some tables have one rate column.
    "Mt_Hood_CC_Part_time_Faculty_and_Tutor.pdf": {
        "pages": [62, 63, 64, 66], "min_tokens": 1, "strip": r"\b\d[\d,]*\s*[–-]\s*\d[\d,]*\b|\b\d[\d,]* or more\b",
        "unit_group": "part-time faculty and tutors"},
    # --- added in v2, after reading each page ---
    # p48: one table per rank; rows are years (2023/4 ...), columns are steps, so walk across.
    # p49: per-LU rates, steps down rows (generic parser is right there).
    "Central_Oregon_CC_Faculty_Forum_2023_2026_prior.pdf": [
        {"pages": [48], "custom": "rank_tables", "unit_group": "full-time faculty"},
        {"pages": [49], "unit_group": "faculty (per-LU rates)"},
    ],
    # p59 academic professional chart: rows are steps, 9 columns = 3 years x levels A/B/C.
    # p60-65 faculty chart: each step prints 9 pay rows (Annual, Monthly, ...) under 3 year columns.
    "Columbia_Gorge_CC_Academic_professionals_and_faculty.pdf": [
        {"pages": [59], "unit_group": "academic professionals",
         "cols": {59: [f"{y} Level {l}" for y in ("25/26", "26/27", "27/28") for l in "ABC"]}},
        {"pages": [60, 61, 62, 63, 64, 65], "custom": "step_groups", "unit_group": "faculty"},
    ],
    # p24: four steps on one line, step 0 is the top.
    # Steps are years apart (Shane, Dec 8): about 15 years from entry to step 0, so a step % is not a yearly raise.
    "Clackamas_CC_Full_time_faculty.pdf": {"pages": [24], "custom": "step_header_row", "unit_group": "full-time faculty",
                                           "flag": "steps are years apart, not annual: about 15 years from entry to top"},
    # p111 full-time schedule (step, index, annual, daily; 17 at top); p112 adjunct rates by
    # terms worked (1-6, 7-12, 13+): three seniority tiers, used as steps; p114 is entry/top
    # ranges by grade, not steps, so it is left out.
    "Rogue_CC_Faculty_RCCEA_2024_2027.pdf": [
        {"pages": [111], "custom": "index_rows", "unit_group": "full-time faculty"},
        {"pages": [112], "unit_group": "adjunct faculty (tiers: terms 1-6, 7-12, 13+)",
         "flag": "tiers by terms worked, not annual steps"},
    ],
    "Central_Oregon_CC_Adult_Basic_Skills_OSEA_700_2025_2028.pdf": {
        "cols": {p: ["A (BA/BS)", "B (BA/BS+24)", "C (MA/MS+24)", "D (MA/MS ABE)"] for p in (42, 43, 44)}},
    "Southwestern_Oregon_CC_Faculty.pdf": {"cols": {59: ["23-24", "24-25", "25-26", "26-27", "27-28"]},
                                           "unit_group": "full-time faculty"},
    "Blue_Mountain_CC_Faculty_2024_2027.pdf": {
        "cols": {19: ["Summer 2024", "Fall 2024", "2025-2026", "2026-2027"]},
        "groups": {18: "full-time faculty", 19: "part-time faculty and overload (per IU)"}},
}
# Oregon Coast: later steps on a page start one year column later (no 2022-23 value), so ragged
# rows line up on the right.
for _r in PER_FILE["Oregon_Coast_CC_Faculty_AFT_6020.pdf"]:
    _r["align_right"] = True


# --- per-contract parsers (v2). Each yields (label, [(token, pdf_page)], how) ---
NUM = r"\$?\s?(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)"


def rank_tables(pages):
    """COCC 2023-26 p48: 'Assistant Professor 1' / step header '1 2 3 ...' / '2023/4 58450 ...'."""
    for p in pages:
        rank, steps = "", []
        for line in p["text"].splitlines():
            s = line.strip()
            if re.fullmatch(r"(Assistant Professor \d|Associate Professor|Professor)", s):
                rank = s
            elif re.fullmatch(r"(\d{1,2}\*?\s+){2,}\d{1,2}\*?", s):
                steps = [t.rstrip("*") for t in s.split()]
            else:
                m = re.fullmatch(r"(20\d\d/\d)\s+((?:\d{4,6}\s*)+)", s)
                if m and steps:
                    toks = m.group(2).split()[:len(steps)]
                    yield (f"{rank} {m.group(1)} (steps {steps[0]}-{steps[len(toks) - 1]})",
                           [(t, p["pdf_page"]) for t in toks], "steps across columns")


def step_groups(pages):
    """Columbia Gorge faculty chart: '1 Annual a b c' then ' Monthly a b c' ... per step."""
    cols, data, step = [], {}, None
    for p in pages:
        for line in p["text"].splitlines():
            h = re.search(r"Effective\s+(\S+)\s+(\S+)\s+(\S+)", line)
            if h and not cols:
                cols = list(h.groups())
            m = re.fullmatch(r"\s*(?:(\d{1,2})\s+)?([A-Za-z][A-Za-z/ ]*?(?:\s*\([\d.]+\))?)\s+"
                             r"(\d+\.\d\d)\s+(\d+\.\d\d)\s+(\d+\.\d\d)\s*", line)
            if not m:
                continue
            if m.group(1):
                step = int(m.group(1))
            if step is None:
                continue
            for c in range(3):
                data.setdefault((m.group(2).strip(), c), []).append((step, m.group(3 + c), p["pdf_page"]))
    for (kind, c), vals in data.items():
        nums = [s for s, _, _ in vals]
        if nums != list(range(nums[0], nums[0] + len(nums))):
            continue  # steps not consecutive: do not guess
        col = cols[c] if len(cols) == 3 else f"column {c + 1}"
        yield (f"Faculty Wage Chart | {kind} | effective {col} (steps {nums[0]}-{nums[-1]})",
               [(v, pg) for _, v, pg in vals], "steps down rows (grouped by step)")


def step_header_row(pages):
    """Clackamas FT p24: 'Step 0 1 2 3' over 'Salary $110,044 ...'; step 0 is the top."""
    for p in pages:
        lines = [l.strip() for l in p["text"].splitlines()]
        for a, b in zip(lines, lines[1:]):
            m = re.fullmatch(r"Step\s+((?:\d+\s+)+\d+)", a)
            if m and b.startswith("Salary"):
                steps = [int(x) for x in m.group(1).split()]
                toks = re.findall(NUM, b)
                if len(toks) == len(steps):
                    order = sorted(zip(steps, toks), reverse=True)  # highest step number = entry
                    yield (f"Wage schedule eff. Sept 1 2023 (step {order[0][0]} entry to step {order[-1][0]} top)",
                           [(t, p["pdf_page"]) for _, t in order], "steps across columns, numbered from the top")


def index_rows(pages):
    """Rogue FT p111: 'STEP INDEX Annual Daily' rows, '17 1 108,389.82 622.93' ... '0 0.546 ...'."""
    for p in pages:
        rows = []
        for line in p["text"].splitlines():
            m = re.fullmatch(r"\s*(\d{1,2})\s+([01](?:\.\d+)?)\s+(\d{1,3},\d{3}\.\d\d)\s+(\d+(?:\.\d{1,2})?)\s*", line)
            if m:
                rows.append((int(m.group(1)), m.group(3), m.group(4)))
        rows.sort()
        if rows:
            span = f"steps {rows[0][0]}-{rows[-1][0]}"
            yield (f"Full-Time Faculty Salary Schedule FY 2024-25 | Annual ({span})", [(a, p["pdf_page"]) for _, a, _ in rows], "steps down rows")
            yield (f"Full-Time Faculty Salary Schedule FY 2024-25 | Daily Rate ({span})", [(d, p["pdf_page"]) for _, _, d in rows], "steps down rows")


CUSTOM = {"rank_tables": rank_tables, "step_groups": step_groups,
          "step_header_row": step_header_row, "index_rows": index_rows}


def unit_type(file):
    return "classified" if "Classified" in file or "Child_Development" in file else "faculty"


def to_num(tok):
    return float(tok.lstrip("$").replace(",", ""))


def core(tok):
    """Numeric part of a printed amount: '($31,308)' -> '31,308', '15.73$' -> '15.73'."""
    return tok.strip("()$*,;")


OPTS = {}  # per-contract parsing switches, set in analyse()


def money_tok(tok):
    """A pay amount: has $, a thousands comma or cents, or is a plain number of 1000 or more
    (any plain number of 8 or more where the contract prints pay that way)."""
    c = core(tok)
    if not AMT.match(c):
        return False
    v = to_num(c)
    return v >= 8 and ("$" in tok or "," in c or "." in c or v >= 1000 or OPTS.get("plain_ints"))


def split_line(line):
    """('label', [amount cores]) using the first run of money tokens on the line."""
    toks = re.sub(r"(?<![\d.])\$\s+(?=\d)", "$", line).split()
    start = 1 if OPTS.get("first_token_label") and toks and toks[0].isdigit() else 0
    i = next((k for k, t in enumerate(toks) if k >= start and money_tok(t)), len(toks))
    j = i
    while j < len(toks) and money_tok(toks[j]):
        j += 1
    return " ".join(toks[:i]), [core(t) for t in toks[i:j]]


def header_steps_across(header):
    """Header names steps across the top: 'Step 1 Step 2 ...' or a run of consecutive numbers."""
    for h in header:
        if len(re.findall(r"step\s*\d+", h, re.I)) >= 3:
            return True
        nums = [int(t) for t in h.split() if t.isdigit() and len(t) <= 2]
        run = best = 1
        for a, b in zip(nums, nums[1:]):
            run = run + 1 if b == a + 1 else 1
            best = max(best, run)
        if best >= 3:
            return True
    return False


def is_money(tokens):
    """Amount runs that look like pay (not step numbers, years or counts)."""
    vals = [to_num(t) for t in tokens]
    if not vals or min(vals) < 8:
        return False
    if all(t.isdigit() and 1900 <= int(t) <= 2100 for t in tokens):
        return False
    return True


def blocks(text, min_tokens=2, strip=None):
    """Yield (header_lines, rows) where rows = [(label, tokens)] with >= min_tokens money tokens.
    strip: regex removed from each line first (e.g. hour ranges that sit between label and pay)."""
    lines = [l.strip() for l in text.splitlines()]
    cur, before = [], []
    for line in lines + [""]:
        label, toks = split_line(re.sub(strip, " ", line) if strip else line)
        if min_tokens == 1 and len(toks) == 1 and not re.fullmatch(r"(?:step\s*|level\s*)?\d{1,2}\*?", label, re.I):
            toks = []  # single-amount rows only count when labelled with a step number
        if len(toks) >= min_tokens and is_money(toks):
            cur.append((label, toks))
            continue
        if len(cur) >= 3 or (len(cur) >= 1 and len(cur[0][1]) >= 3):
            yield list(before), cur
        if cur:
            before = []
        cur = []
        if line:
            before = (before + [line])[-40:]


def step_labels(rows):
    """True when row labels are consecutive step numbers (either direction)."""
    nums = []
    for label, _ in rows:
        m = re.fullmatch(r"(?:step\s*|level\s*)?(\d{1,2})\*?", label, re.I)
        if not m:
            return False
        nums.append(int(m.group(1)))
    if len(nums) < 3:
        return False
    d = [b - a for a, b in zip(nums, nums[1:])]
    return all(x == 1 for x in d) or all(x == -1 for x in d)


def pcts(vals):
    return [(b / a - 1) * 100 for a, b in zip(vals, vals[1:])]


def lines_from_block(header, rows):
    """Schedule lines: (label, [tokens in step order])."""
    out = []
    ctx = next((h for h in reversed(header) if KW.search(h) or re.search(r"\d{4}", h)), header[-1] if header else "")
    ncols = min(len(t) for _, t in rows)
    labelled_steps = step_labels(rows) and not header_steps_across(header) and len(rows) >= ncols
    # unlabelled rows whose every column rises top to bottom (e.g. Columbia Gorge wage charts)
    cols_rise = len(rows) >= 3 and all(
        all(to_num(a[c]) < to_num(b[c]) for (_, a), (_, b) in zip(rows, rows[1:])) for c in range(ncols))
    # columns headed by years (2024-25, 2022-2023 ...): the rows are the steps
    years_head = any(len(re.findall(r"\b(?:19|20)\d{2}\s*[-/]\s*\d{1,4}\b", h)) >= 2 for h in header[-3:])
    if labelled_steps or (cols_rise and (all(not l for l, _ in rows) or years_head)):
        labelled_steps = labelled_steps and step_labels(rows)
        if not labelled_steps:
            rows = [(str(i + 1), t) for i, (_, t) in enumerate(rows)]
        ncol = min(len(t) for _, t in rows)
        if any(len(t) != ncol for _, t in rows):
            # ragged: keep the shared columns (left-aligned, or right-aligned where set per contract)
            rows = [(l, t[-ncol:] if OPTS.get("align_right") else t[:ncol]) for l, t in rows]
        order = rows if int(re.sub(r"\D", "", rows[0][0])) < int(re.sub(r"\D", "", rows[-1][0])) else rows[::-1]
        heads = header[-1].split() if header else []
        for c in range(ncol):
            names = OPTS.get("col_names")
            if names and len(names) == ncol:
                col = names[c]
            else:
                col = heads[-ncol + c] if len(heads) >= ncol else f"column {c + 1}"
            col_toks = [t[c] for _, t in order]
            how = "steps down rows"
            if to_num(col_toks[0]) > to_num(col_toks[-1]):  # step 0 = top of scale (e.g. Mt Hood faculty)
                col_toks, how = col_toks[::-1], "steps down rows, numbered from the top"
            out.append((f"{ctx} | {col}".strip(" |"), col_toks, how))
    else:
        for label, toks in rows:
            vals = [to_num(t) for t in toks]
            if vals == sorted(vals, reverse=True) and vals != sorted(vals):
                toks = toks[::-1]
            out.append((f"{ctx} | {label}".strip(" |"), toks, "steps across columns"))
    return out


SINGLE = re.compile(r"^(?:Step\s*)?(\d{1,2})([A-C])?\+?\s+\$?\s?(\d{1,3}(?:,\d{3})+(?:\.\d{2})?|\d+\.\d{2})\b", re.I)


def single_column(text):
    """Schedules printed one step per line ('Step 1A $75,000 ...'). Tracks A/B/C kept apart;
    unlettered steps that follow continue every track. Yields (label, tokens)."""
    found = [(int(m.group(1)), (m.group(2) or "").upper(), m.group(3))
             for m in (SINGLE.match(l.strip()) for l in text.splitlines()) if m]
    letters = sorted({l for _, l, _ in found if l})
    plain = [(n, v) for n, l, v in found if not l]
    out = []
    for L in letters:
        track = sorted((n, v) for n, l, v in found if l == L)
        out.append((f"track {L} (steps {track[0][0]}{L}-{track[-1][0]}{L})", [v for _, v in track]))
    if plain:
        plain.sort()
        out.append((f"steps {plain[0][0]}-{plain[-1][0]}", [v for _, v in plain]))
    return out


def printed_on(tok, text):
    """The amount appears on the page as a whole number (not inside a longer number)."""
    return re.search(r"(?<![\d,.])" + re.escape(tok) + r"(?![\d,]|\.\d)", text) is not None


def analyse(file):
    rules = PER_FILE.get(file, {})
    pages = read_pages(PDFS / file)
    results = []
    for rule in rules if isinstance(rules, list) else [rules]:
        OPTS.clear()
        OPTS.update({k: rule[k] for k in ("plain_ints", "first_token_label", "align_right") if k in rule})
        results += analyse_custom(file, rule, pages) if rule.get("custom") else analyse_rule(file, rule, pages)
    OPTS.clear()
    return results


def analyse_rule(file, rule, pages):
    results = []
    by_no = {p["pdf_page"]: p for p in pages}
    for p in pages:
        text = p["text"]
        pdf_page, printed = p["pdf_page"], p["printed_page"] or ""
        if p["pdf_page"] in rule.get("after", {}):  # table starts part way down the page
            text = text[text.index(rule["after"][p["pdf_page"]]):]
        if p["pdf_page"] in rule.get("merge", {}):  # table continues on the next page
            nxt = by_no[rule["merge"][p["pdf_page"]]]
            text += "\n" + nxt["text"]
            pdf_page = f"{p['pdf_page']}-{nxt['pdf_page']}"
            printed = f"{printed}-{nxt['printed_page'] or ''}" if printed else ""
        n_amt = sum(1 for tok in re.sub(r"(?<![\d.])\$\s+(?=\d)", "$", text).split() if money_tok(tok))
        wanted = rule.get("pages")
        if wanted is not None and p["pdf_page"] not in wanted:
            continue
        if p["pdf_page"] in rule.get("skip", ()):
            continue
        if wanted is None and (n_amt < MIN_AMOUNTS or not KW.search(text)):
            continue
        OPTS["col_names"] = rule.get("cols", {}).get(p["pdf_page"])
        if rule.get("single_column"):
            cands = [(l, t, "one step per line") for l, t in single_column(text)]
        else:
            cands = []
            for header, rows in blocks(text, rule.get("min_tokens", 2), rule.get("strip")):
                if rule.get("keep"):  # e.g. only the Annual row of each step group
                    rows = [("", t) for l, t in rows if re.fullmatch(rule["keep"], l)]
                    if len(rows) < 3:
                        continue
                cands += lines_from_block(header, rows)
        group = rule.get("groups", {}).get(p["pdf_page"], rule.get("unit_group", unit_type(file)))
        names = rule.get("cols", {}).get(p["pdf_page"])
        for label, toks, how in cands:
            if names:  # column names written out per contract where the header did not parse
                label = re.sub(r"column (\d+)$", lambda m: names[int(m.group(1)) - 1]
                               if int(m.group(1)) <= len(names) else m.group(0), label)
            if not all(printed_on(t, text) for t in toks):
                continue  # every amount must be printed on this page
            row = make_row(file, group, label, toks, pdf_page, printed, how)
            if row:
                if rule.get("flag"):  # a per-contract reason these lines are not ordinary steps
                    row["flags"] = "; ".join(filter(None, [row["flags"], rule["flag"]]))
                results.append(row)
    return results


def make_row(file, group, label, toks, pdf_page, printed, how):
    """CSV row, or None when the line is too short or is not a step progression."""
    if len(toks) < 3:
        return None
    vals = [to_num(t) for t in toks]
    ps = pcts(vals)
    if sum(1 for x in ps if x > 0) < len(ps) * 0.6:
        return None  # not a step progression (e.g. years side by side)
    flags = []
    if any(x < 0 for x in ps):
        flags.append("negative step: amount falls from one step to the next")
    if any(x > 15 for x in ps):
        flags.append("step over 15%: check the schedule")
    if any(x == 0 for x in ps):
        flags.append("zero step: two steps print the same amount")
    return {"file": file, "unit_group": group, "schedule": label[:160], "pdf_page": pdf_page,
            "printed_page": printed, "n_steps": len(vals), "values": ";".join(toks),
            "min_pct": f"{min(ps):.2f}", "median_pct": f"{statistics.median(ps):.2f}",
            "max_pct": f"{max(ps):.2f}", "flags": "; ".join(flags), "orientation": how}


def analyse_custom(file, rule, pages):
    """Run a per-contract parser over the listed pages; every amount is checked on its own page."""
    use = [p for p in pages if p["pdf_page"] in rule["pages"]]
    by_no = {p["pdf_page"]: p for p in use}
    group = rule.get("unit_group", unit_type(file))
    results = []
    for label, items, how in CUSTOM[rule["custom"]](use):
        if not all(printed_on(core(t), by_no[pg]["text"]) for t, pg in items):
            continue
        used = sorted({pg for _, pg in items})
        pdf_page = str(used[0]) if len(used) == 1 else f"{used[0]}-{used[-1]}"
        pr = [by_no[pg]["printed_page"] for pg in used]
        printed = "" if pr[0] is None else (str(pr[0]) if len(used) == 1 else f"{pr[0]}-{pr[-1] or ''}")
        row = make_row(file, group, label, [core(t) for t, _ in items], pdf_page, printed, how)
        if row:
            if rule.get("flag"):
                row["flags"] = "; ".join(filter(None, [row["flags"], rule["flag"]]))
            results.append(row)
    return results


def main(only=""):
    files = sorted(f.name for f in PDFS.glob("*.pdf") if only in f.name)
    allrows = []
    for f in files:
        rows = analyse(f)
        allrows += rows
        if rows:
            med = statistics.median(float(r["median_pct"]) for r in rows)
            lo = min(float(r["min_pct"]) for r in rows)
            hi = max(float(r["max_pct"]) for r in rows)
            pg = sorted({str(r["pdf_page"]) for r in rows}, key=lambda s: int(s.split("-")[0]))
            nf = sum(1 for r in rows if r["flags"])
            print(f"{f[:58]:58} lines={len(rows):3} median={med:5.2f}% range={lo:.2f}-{hi:.2f} pages={pg} flagged={nf}")
        else:
            print(f"{f[:58]:58} NO SCHEDULE LINES")
    if not only:
        cols = ["file", "unit_group", "schedule", "pdf_page", "printed_page", "n_steps", "values",
                "min_pct", "median_pct", "max_pct", "flags"]
        with open(OUT, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(allrows)
        print(f"wrote {OUT.name}: {len(allrows)} schedule lines")
    return allrows


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "")
