"""Phase 6 known-answer check (workplan: "It matches the CC wage increases tab for the verified rows.")

    python phase6.py

For every verified or accepted row of the CC wage increases tab (data/cc_wage_increases_2026-12-05.csv,
copied from the Oregon Public Sector Bargaining Units sheet), the percents and dollar amounts in the
row's year cells must equal those in the engine's checked wage records (extractions.csv) for that
contract and group. Rows taken from board items, not contracts, are listed and not counted.
Makes no model calls."""
import csv
import json
import os
import re
from contractcomps.raises import amount_numbers, year_cell, ACADEMIC

HERE = os.path.dirname(os.path.abspath(__file__))
# tab (college, group) -> (contract file, record groups); one tab row can rest on several records
MAP = {
    ("Blue Mountain", "Full-time and part-time"): ("Blue_Mountain_CC_Faculty_2024_2027.pdf", None),
    ("Central Oregon", "Adult Basic Skills"): ("Central_Oregon_CC_Adult_Basic_Skills_OSEA_700_2025_2028.pdf", None),
    ("Central Oregon", "Classified"): ("Central_Oregon_CC_Classified_CACOCC_2025_2028.pdf", None),
    ("Central Oregon", "Faculty Forum 2023"): ("Central_Oregon_CC_Faculty_Forum_2023_2026_prior.pdf", None),
    ("Central Oregon", "Faculty Forum 2026"): ("Central_Oregon_CC_Faculty_Forum_2026_2029_new.pdf", None),
    ("Chemeketa", "Classified"): ("Chemeketa_CC_Classified_CCA.pdf", None),
    ("Clackamas", "Associate"): ("Clackamas_CC_Associate_part_time_faculty.pdf", None),
    ("Clackamas", "Classified"): ("Clackamas_CC_Classified.pdf", None),
    ("Clackamas", "Full-time"): ("Clackamas_CC_Full_time_faculty.pdf", None),
    ("Columbia Gorge", "APs"): ("Columbia_Gorge_CC_Academic_professionals_and_faculty.pdf", ["aps"]),
    ("Columbia Gorge", "Faculty"): ("Columbia_Gorge_CC_Academic_professionals_and_faculty.pdf", ["faculty"]),
    ("Columbia Gorge", "Classified"): ("Columbia_Gorge_CC_Classified_AFT_4754.pdf", None),
    ("Klamath", "Faculty"): ("Klamath_CC_Faculty_KCCFA_2022_2026.pdf", None),
    ("Lane", "Classified"): ("Lane_CC_Classified_LCCEF_2023_2029.pdf", None),
    ("Lane", "Faculty"): ("Lane_CC_Faculty_LCCEA_2025_2029.pdf", None),
    ("Linn-Benton", "Classified"): ("Linn_Benton_CC_Classified_IACE.pdf", None),
    ("Mt Hood", "Child Development"): ("Mt_Hood_CC_Child_Development_and_Family_Support_OSEA_2026.pdf", None),
    ("Mt Hood", "Classified"): ("Mt_Hood_CC_Classified.pdf", None),
    ("Mt Hood", "Full-time faculty"): ("Mt_Hood_CC_Full_time_faculty_FTFA_2022_2026.pdf", ["all"]),
    ("Mt Hood", "Part-time"): ("Mt_Hood_CC_Part_time_Faculty_and_Tutor.pdf", None),
    ("Oregon Coast", "Full-time"): ("Oregon_Coast_CC_Faculty_AFT_6020.pdf", ["full-time faculty"]),
    ("Oregon Coast", "Part-time"): ("Oregon_Coast_CC_Faculty_AFT_6020.pdf", ["part-time"]),
    ("Oregon Coast", "Nursing"): ("Oregon_Coast_CC_Faculty_AFT_6020.pdf", ["nursing"]),
    ("Rogue", "Classified"): ("Rogue_CC_Classified_OSEA_152_2022_2027.pdf", None),
    ("Rogue", "Faculty"): ("Rogue_CC_Faculty_RCCEA_2024_2027.pdf", ["faculty"]),
    ("Rogue", "Professionals"): ("Rogue_CC_Faculty_RCCEA_2024_2027.pdf", ["professional"]),
    ("Southwestern Oregon", "Classified"): ("Southwestern_Oregon_CC_Classified_AFT_3972.pdf", None),
    ("Southwestern Oregon", "Faculty"): ("Southwestern_Oregon_CC_Faculty.pdf", None),
    ("Umpqua", "Part-time"): ("Umpqua_CC_Part_time_faculty_UCCPTFA_2022_2025.pdf", None),
}


def find_map(row):
    mine = [(key, v) for (college, key), v in MAP.items() if row["College"] == college]
    hits = [v for key, v in mine if key in row["Group"]] or [v for key, v in mine if key in row["Contract"]]
    return hits[0] if len(hits) == 1 else None


def record_numbers(r):
    """Numbers of a record's amount, plus the percents of its conditions when they carry the CPI band
    (only percents: conditions also hold things like hourly wage floors)."""
    f = json.loads(r["fields"] or "{}")
    cond = f.get("conditions") or ""
    return amount_numbers(f.get("amount")) | ({float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s?%", cond)} if "cpi" in cond.lower() else set())


def main():
    recs = [r for r in csv.DictReader(open(os.path.join(HERE, "extractions.csv"), encoding="utf-8-sig"))
            if r["clause"] == "wage_increase" and r["final"] in ("ok", "accepted")]
    tab = list(csv.DictReader(open(os.path.join(HERE, "data", "cc_wage_increases_2026-12-05.csv"), encoding="utf-8")))
    ok = n = 0
    for row in tab:
        label = f"{row['College']} {row['Contract']} / {row['Group']}"
        if "board item" in row["Status"].lower():
            print(f"skip  {label}: figures from a board item, not the contract")
            continue
        m = find_map(row)
        if not m:
            print(f"NO MAP {label}")
            n += 1
            continue
        file, groups = m
        mine = [r for r in recs if r["file"] == file and (groups is None or any(r["group"].startswith(g) for g in groups))]
        want = set().union(*(amount_numbers(row[c]) for c in ("Year 1", "Year 2", "Year 3", "Year 4+")))
        got = set().union(*(record_numbers(r) for r in mine)) if mine else set()
        n += 1
        ok += want == got
        print(f"{'ok   ' if want == got else 'DIFF '} {label}" + ("" if want == got else f": tab {sorted(want)} records {sorted(got)}"))
    print(f"{ok} of {n} verified rows match")
    write_fy_table(tab)
    return ok == n


def write_fy_table(tab, path=os.path.join(HERE, "raises_by_fy.csv")):
    """One row per raise per fiscal year, with effective and first-paid dates."""
    rows = []
    for row in tab:
        academic = any(w in (row["Contract"] + " " + row["Group"]).lower() for w in ACADEMIC)
        prev = ""
        for c in ("Year 1", "Year 2", "Year 3", "Year 4+"):
            cell = row[c] or ""
            if cell.strip().lower().endswith(": same"):     # "Jul 2023: same" repeats the year before
                cell = cell.rsplit(":", 1)[0] + ": " + prev
            prev = cell.partition(":")[2].strip() or prev
            rows += [{"college": row["College"], "contract": row["Contract"], "group": row["Group"],
                      "status": row["Status"], **r} for r in year_cell(cell, academic)]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"Wrote {len(rows)} rows to {os.path.basename(path)}")


if __name__ == "__main__":
    main()
