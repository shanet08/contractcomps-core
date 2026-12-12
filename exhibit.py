"""Phase 7: export a comparison or a cost-out as a board/bargaining exhibit (.docx and .xlsx).

    python exhibit.py comparison CLAUSE OUTSTEM [faculty|classified] [College ...]
        CLAUSE: wage_increase, step_schedule, one_time_payment or reopener (public layer, extractions.csv)
    python exhibit.py costs LINE_ITEMS.csv OUTSTEM
        LINE_ITEMS.csv columns: Article,item,type,cost,fte,ref,previous,notes,update (a cost-out; keep it and
        the exhibit with the employer's files, never in the repo)
"""
import csv
import sys

from contractcomps.exhibit import write_both


def comparison(clause, stem, kind="", *colleges):
    import app
    from contractcomps.taxonomy import BY_KEY
    rows = app.load()
    shown, missing = app.comparison(rows, clause, "", kind, colleges)
    keys = app.field_keys(clause)
    table = [[r["college"], r["unit"], r["group"]] + [app.show(r["fields"].get(k)) for k in keys] for r in shown]
    cites = [f"{r['file']}, {app.source_text(r)}. {app.status_text(r)}. Quote: “{r['quote']}”" for r in shown]
    intro = (f"{app.KINDS[kind]} · comparators: {', '.join(colleges) or 'all colleges'}. "
             "Each row's footnote gives the contract, its PDF and printed page, and the quote.")
    if missing:
        intro += " No verified record: " + "; ".join(" ".join(app.contract_label(f)) for f in missing) + "."
    return write_both(stem, BY_KEY[clause].label, intro,
                      ["College", "Unit", "Group"] + [app.nice(k) for k in keys], table, cites)


def costs(line_items, stem):
    items = list(csv.DictReader(open(line_items, encoding="utf-8-sig")))
    num = lambda v: f"{float(v):,.0f}" if v not in (None, "") else ""
    table = [[i["Article"], i["item"], i["type"], num(i["cost"]), i["fte"], num(i["previous"])] for i in items]
    cites = ["Cost-out, sheet " + i["Article"] + (f", ref {i['ref']}" if i["ref"] else "")
             + (f". Notes: {i['notes']}" if i["notes"] else "") + (f". Updated: {i['update']}" if i["update"] else "")
             for i in items]
    return write_both(stem, "Cost-out by article", "Totals as costed in the employer's cost-out.",
                      ["Article", "Item", "Type", "Cost", "FTE", "Previous"], table, cites)


if __name__ == "__main__":
    cmd, *args = sys.argv[1:] or [""]
    if cmd == "comparison" and len(args) >= 2:
        print(*comparison(*args))
    elif cmd == "costs" and len(args) == 2:
        print(*costs(*args))
    else:
        sys.exit(__doc__)
