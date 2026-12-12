"""Article history from a proposal series' file names (written Dec 12 2026 from the public-only spec).

A name counts when it starts with a date (2026.01.13, 2026-01-13 or 2026_01_13). The rest of the name gives
the title, the party (employer or union) and the kind of document. Party words default to common public-sector
terms; a deployment adds its own (unit or employer names) with CC_PARTY_WORDS, e.g. "OEA=Union;County=Employer"."""
import os
import re

DATE = re.compile(r"^\s*(\d{4})[._\- ](\d{1,2})[._\- ](\d{1,2})")
PARTIES = {"employer": "Employer", "district": "Employer", "college": "Employer", "management": "Employer",
           "board": "Employer", "union": "Union", "association": "Union", "federation": "Union", "local": "Union"}
# first match wins; TA before proposal so "TA of proposal" reads as a TA
KINDS = [("withdraw", "Withdrawn proposal"), (r"tentative|\bta\b", "Tentative agreement"), ("counter", "Counter"),
         ("proposal", "Proposal"), (r"final|signed|executed", "Final")]
DROP = re.compile(r"\b(clean|word|redline|draft|v\d+|\d{3,4}(am|pm))\b", re.I)


def party_words():
    words = dict(PARTIES)
    for pair in os.environ.get("CC_PARTY_WORDS", "").split(";"):
        if "=" in pair:
            k, v = pair.split("=", 1)
            words[k.strip().lower()] = v.strip()
    return words


def parse_name(name, words=None):
    """{date, title, party, kind} or None when the name does not start with a date."""
    base = re.sub(r"\.(docx?|pdf|txt)$", "", os.path.basename(name or ""), flags=re.I).replace("_", " ")
    m = DATE.match(base)
    if not m:
        return None
    y, mo, d = (int(x) for x in m.groups())
    parts = [p.strip() for p in re.split(r"\s+-\s+", base[m.end():].strip(" -_")) if p.strip()]
    words = words or party_words()
    low = " ".join(parts).lower()
    party = next((v for k, v in words.items() if re.search(rf"\b{re.escape(k)}\b", low)), "")
    kind = next((v for pat, v in KINDS if re.search(pat, low)), "Document")
    amended = any(p.lower() == "amended" for p in parts)
    title = next((p for p in parts if not re.search(r"proposal|counter|final|withdraw|tentative|\bta\b|amended", p, re.I)
                  and not DROP.fullmatch(p.lower())), "")
    return {"date": f"{y:04d}-{mo:02d}-{d:02d}", "title": re.sub(r"\s+", " ", title) + (" (amended)" if amended else ""),
            "party": party, "kind": kind}


def history_rows(names):
    """One row per (date, party, kind, title), newest first. Copies of one document (clean, Word, PDF) collapse."""
    seen, rows = set(), []
    for n in names:
        p = parse_name(n)
        if not p:
            continue
        key = (p["date"], p["party"], p["kind"], p["title"])
        if key not in seen:
            seen.add(key)
            rows.append({"Date": p["date"], "Status": " ".join(x for x in (p["party"], p["kind"].lower() if p["party"] else p["kind"]) if x),
                         "Title": p["title"]})
    return sorted(rows, key=lambda r: r["Date"], reverse=True)
