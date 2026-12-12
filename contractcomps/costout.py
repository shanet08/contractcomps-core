"""Cost-out of one proposal from a plain line-item sheet (written Dec 12 2026 from the public-only spec).

The sheet (one per article, .xlsx or pasted rows) has a header row with these columns, in any order:
  Item, Type (Ongoing or One-time), Cost, FTE, Reference, Notes, Previous cost
Only Item and Cost are required. Rows without an item are skipped. Numbers may carry $ and commas."""
import re

COLUMNS = {"item": "item", "type": "type", "cost": "cost", "fte": "fte", "reference": "ref", "notes": "notes",
           "previous cost": "previous", "previous": "previous"}


def _num(v):
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[$,\s]", "", str(v))
    try:
        return float(s)
    except ValueError:
        return None


def read_rows(rows):
    """rows: lists of cell values, header row anywhere above the items. Returns [item dict]."""
    rows = [list(r) for r in rows]
    for i, r in enumerate(rows):
        names = [str(c or "").strip().lower() for c in r]
        if "item" in names and "cost" in names:
            cols = {COLUMNS[n]: k for k, n in enumerate(names) if n in COLUMNS}
            break
    else:
        raise ValueError("No header row with Item and Cost columns")
    get = lambda r, k: r[cols[k]] if k in cols and cols[k] < len(r) else None
    items = []
    for r in rows[i + 1:]:
        name = str(get(r, "item") or "").strip()
        if not name or name.lower().startswith("total"):
            continue
        kind = str(get(r, "type") or "").strip()
        items.append({"item": name, "type": "One-time" if re.match(r"one", kind, re.I) else (kind or "Ongoing"),
                      "cost": _num(get(r, "cost")), "fte": _num(get(r, "fte")), "ref": str(get(r, "ref") or "").strip(),
                      "notes": str(get(r, "notes") or "").strip(), "previous": _num(get(r, "previous"))})
    return items


def totals(items):
    cost = sum(i["cost"] or 0 for i in items)
    one = sum(i["cost"] or 0 for i in items if i["type"] == "One-time")
    t = {"cost": cost, "ongoing": cost - one, "one_time": one, "fte": sum(i["fte"] or 0 for i in items)}
    if any(i["previous"] is not None for i in items):
        t.update(previous=sum(i["previous"] or 0 for i in items), previous_label="Previous cost")
        t["change"] = cost - t["previous"]
    return t


def changes(items):
    """(item, previous, now) where the cost moved."""
    return [(i["item"], i["previous"], i["cost"] or 0) for i in items
            if i["previous"] is not None and (i["cost"] or 0) != i["previous"]]
