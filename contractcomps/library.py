"""The shared public contract library (deployment plan section 3a, approved Dec 12 2026).

One central copy (the hub, CC_HUB=1) holds public documents only: contracts, benefit rate sheets, salary
schedules, PERS rates. Colleges submit what they have; a submission becomes library data only after a person
matches it against a public copy (college or union website, board packet, records-request copy, or an
OEBB/PEBB/PERS publication), and the public copy is what gets stored and cited. Each college copy pulls dated
releases. Nothing from a college's private data (census, proposals, costing) is ever part of this module.
"""
import csv, datetime, difflib, hashlib, io, json, re, zipfile
from pathlib import Path

from .verify import normalize, numbers

KINDS = {"contract": "Contract", "side_letter": "Side letter or MOA", "rate_sheet": "Benefit rate sheet",
         "salary_schedule": "Salary schedule", "pers_rates": "PERS rates", "other": "Other public document"}
SOURCES = {"website": "College or union website", "board_packet": "Board packet (e.g. BoardDocs)",
           "records_request": "Public-records response (file kept)", "statewide": "OEBB, PEBB or PERS publication"}
REGISTER = "library.csv"          # one row per accepted document, older plan years kept
REGISTER_FIELDS = ["file", "college", "unit", "kind", "effective_date", "plan_year", "source_type", "source_url",
                   "accepted_on", "status"]
RATES = "data/library_rates.csv"  # census Rates-tab rows by college and plan year, numbers checked on the public copy
RATE_FIELDS = ["college", "plan_year", "effective_date", "line", "basis", "value", "wage_cap", "applies_to_units",
               "fiscal_year", "source"]
# What a release may carry: public-layer files only. Anything else in a release zip is refused.
ALLOWED = re.compile(r"^(extractions\.csv|manifest\.csv|phase3_results\.csv|library\.csv|data/[\w.-]+\.csv|pdfs/[\w.()&' -]+\.pdf)$")
MATCH = 0.98                      # share of words that must line up between the submission and the public copy


def words(pages):
    return normalize(" ".join(p["text"] for p in pages)).split()


def compare(kind, submitted, public):
    """Do the submission and the public copy say the same thing? Compares words, not files (PDFs of the
    same text rarely match byte for byte). Rate sheets and schedules are tables, so every number in the
    submission must also be in the public copy. Returns {match, ratio, missing_numbers, diffs}."""
    a, b = words(submitted), words(public)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    ratio = sm.ratio()
    diffs = [(" ".join(a[i1:i2]), " ".join(b[j1:j2])) for op, i1, i2, j1, j2 in sm.get_opcodes() if op != "equal"][:20]
    missing = sorted(numbers(" ".join(a)) - numbers(" ".join(b)), key=lambda x: float(x))
    ok = not missing if kind in ("rate_sheet", "salary_schedule", "pers_rates") else ratio >= MATCH and not missing
    return {"match": ok, "ratio": round(ratio, 4), "missing_numbers": missing[:30], "diffs": diffs}


def review_flags(name, data):
    """Warnings for a file about to leave a college's copy: tracked changes or comments can carry bargaining notes."""
    out, low = [], (name or "").lower()
    try:
        if low.endswith(".docx"):
            z = zipfile.ZipFile(io.BytesIO(data))
            body = z.read("word/document.xml").decode("utf-8", "replace")
            if "<w:ins " in body or "<w:del " in body:
                out.append("it has tracked changes")
            if any(n.startswith("word/comments") for n in z.namelist()):
                out.append("it has comments")
        elif low.endswith(".pdf"):
            from pypdf import PdfReader
            if any(a.get_object().get("/Subtype") in ("/Text", "/FreeText", "/Highlight", "/Ink")
                   for p in PdfReader(io.BytesIO(data)).pages for a in (p.get("/Annots") or [])):
                out.append("it has comments or highlights")
    except Exception:
        out.append("it could not be checked for tracked changes or comments")
    return out


# ---------- releases ----------

def build_release(root):
    """Zip of the allowed public files under root plus version.json (date and a SHA-256 per file)."""
    root, files = Path(root), {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_file() and ALLOWED.match(rel):
            files[rel] = p.read_bytes()
    version = {"date": datetime.date.today().isoformat(), "files": {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for k, v in files.items():
            z.writestr(k, v)
        z.writestr("version.json", json.dumps(version))
    return buf.getvalue(), version


def apply_release(root, data):
    """Unpack a release into root after checking every name and hash; returns the release date.
    Raises ValueError (and writes nothing) if anything is off."""
    z = zipfile.ZipFile(io.BytesIO(data))
    version = json.loads(z.read("version.json"))
    names = [n for n in z.namelist() if n != "version.json"]
    if set(names) != set(version["files"]) or not all(ALLOWED.match(n) and ".." not in n for n in names):
        raise ValueError("The release lists files that are not public-library files; nothing was changed.")
    blobs = {n: z.read(n) for n in names}
    if any(hashlib.sha256(b).hexdigest() != version["files"][n] for n, b in blobs.items()):
        raise ValueError("The release failed its checksum; nothing was changed.")
    for n, b in blobs.items():
        p = Path(root) / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b)
    (Path(root) / "library_version.json").write_text(json.dumps({"date": version["date"]}))
    return version["date"]


def version(root):
    p = Path(root) / "library_version.json"
    return json.loads(p.read_text())["date"] if p.exists() else None


# ---------- register and rates (hub side) ----------

def register(root, row):
    p = Path(root) / REGISTER
    new = not p.exists()
    with open(p, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, REGISTER_FIELDS)
        if new:
            w.writeheader()
        w.writerow({k: row.get(k, "") for k in REGISTER_FIELDS})


def check_rates(rows, public_pages):
    """Rates rows a reviewer typed from a public rate sheet: every value and cap must be in the public copy.
    Returns the list of problems (empty = all found)."""
    have = {float(x.replace(",", "")) for x in numbers(" ".join(p["text"] for p in public_pages))}
    probs = []
    for i, r in enumerate(rows, 1):
        for f in ("value", "wage_cap"):
            v = (r.get(f) or "").replace(",", "").replace("$", "").strip()
            try:
                found = not v or float(v) in have
            except ValueError:
                found = False
            if not found:
                probs.append(f"row {i} ({r.get('line', '')}): {f} {v} is not in the public copy")
    return probs


def add_rates(root, college, plan_year, effective_date, rows):
    p = Path(root) / RATES
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists()
    with open(p, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, RATE_FIELDS)
        if new:
            w.writeheader()
        for r in rows:
            w.writerow({**{k: r.get(k, "") for k in RATE_FIELDS}, "college": college, "plan_year": plan_year,
                        "effective_date": effective_date})


def rates_for(root, college):
    """(plan_year, Rates-tab text) for the college's latest plan year in the library, or (None, '')."""
    p = Path(root) / RATES
    rows = [r for r in csv.DictReader(open(p, encoding="utf-8-sig"))] if p.exists() else []
    rows = [r for r in rows if r["college"] == college]
    if not rows:
        return None, ""
    year = max(r["plan_year"] for r in rows)
    cols = RATE_FIELDS[3:]
    out = io.StringIO()
    w = csv.writer(out, delimiter="\t", lineterminator="\n")
    w.writerow(cols)
    for r in rows:
        if r["plan_year"] == year:
            w.writerow([r[c] for c in cols])
    return year, out.getvalue()


# ---------- review decisions colleges chose to share (hub side) ----------

def add_shared_reviews(root, college, rows):
    """Replace everything `college` shared before with `rows` (so a decision set back to private is withdrawn).
    Only decisions on contracts the library holds, whose quote matches its fingerprint, are kept.
    Returns how many were kept. The file goes out with the next published release."""
    from .reviews import DECISIONS, SHARED_FIELDS, SHARED_PATH, fingerprint
    root = Path(root)
    known = set()
    for name in ("extractions.csv", REGISTER):
        if (root / name).exists():
            known |= {r["file"] for r in csv.DictReader(open(root / name, encoding="utf-8-sig"))}
    keep = [{**{k: str(r.get(k) or "")[:2000] for k in SHARED_FIELDS}, "college": college} for r in rows
            if isinstance(r, dict) and r.get("file") in known and r.get("decision") in DECISIONS and r.get("quote")
            and r.get("quote_fp") == fingerprint(r["quote"])]
    p = root / SHARED_PATH
    old = [r for r in csv.DictReader(open(p, encoding="utf-8-sig"))] if p.exists() else []
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, SHARED_FIELDS)
        w.writeheader()
        w.writerows([r for r in old if r["college"] != college] + keep)
    return len(keep)


def write_central(root, paths):
    """The hub's people's decisions (its own copy first, then the shipped baseline) as data/central_reviews.csv,
    so the next release carries them. Names and sharing marks are dropped. Returns how many rows."""
    from .reviews import CENTRAL_PATH, DECISIONS, FIELDS
    seen, out = set(), []
    for path in paths:
        if not Path(path).exists():
            continue
        for r in csv.DictReader(open(path, encoding="utf-8-sig")):
            k = (r["file"], r["clause"], r.get("group") or "", r.get("quote_fp"))
            if (r.get("decision") or "").strip().lower() in DECISIONS and (r.get("reviewer") or "").lower() != "claude" and k not in seen:
                seen.add(k)
                out.append({**{f: r.get(f) or "" for f in FIELDS}, "reviewer": "", "share": "", "central_seen": ""})
    p = Path(root) / CENTRAL_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        w.writerows(out)
    return len(out)
