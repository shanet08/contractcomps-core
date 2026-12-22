"""Human review decisions. A person's accept or reject is stored in reviews.csv and
tied to the exact quote it was made on (by a fingerprint of its letters and digits).
If a later run produces a different quote, the old decision no longer applies and the
new record goes back to the review queue. Decisions never change extractions.json.

Records are keyed file|clause|group (one per employee group). A decision is looked up by
file|clause and the quote fingerprint, whatever the group, so decisions made before groups
existed keep applying. The 'group' column records which group a person looked at; blank
means any group."""
import csv
import hashlib
import os

from .verify import loose

FIELDS = ["file", "clause", "decision", "quote_fp", "pdf_page", "reviewer", "date", "note", "quote", "group", "share",
          "central_seen"]
# central_seen: on a decision that overrides a central one, the central decision and date it replaced, so a later
# change to the central version can be flagged instead of silently replacing the override.
# share = "yes": the reviewer marked it "public text only, OK to share", so it may go to the shared library.
# Anything else stays in this copy. What a shared decision carries (never the reviewer's name):
SHARED_FIELDS = ["college", "file", "clause", "decision", "quote_fp", "pdf_page", "date", "note", "quote", "group"]
CENTRAL_PATH = "data/central_reviews.csv"   # the library's own review decisions, published with each release
SHARED_PATH = "data/shared_reviews.csv"   # other colleges' shared decisions, arrives with a library release
DECISIONS = ("accept", "reject")


def pair_key(key):
    """'file|clause|group' or 'file|clause' -> 'file|clause'."""
    return "|".join(key.split("|")[:2])


def _read(path):
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rd = csv.DictReader(fh)
        return list(rd.fieldnames or []), list(rd)


def _write(path, cols, rows):
    tmp = f"{path}.tmp"
    with open(tmp, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def ensure_group_column(path="reviews.csv"):
    """Add empty 'group' and 'share' columns to an older reviews.csv (blank share = private).
    Every other cell is kept as is."""
    if not os.path.exists(path):
        return False
    cols, rows = _read(path)
    add = [c for c in ("group", "share", "central_seen") if c not in cols]
    if not add:
        return False
    _write(path, cols + add, [dict(r, **{c: "" for c in add}) for r in rows])
    return True


def set_share(path, file, clause, group, quote_fp, share):
    """Mark a person's decision shareable (True) or private (False). Returns how many rows changed."""
    ensure_group_column(path)
    cols, rows = _read(path)
    n = 0
    for r in rows:
        if (r["file"], r["clause"], r.get("group") or "", r["quote_fp"]) == (file, clause, group, quote_fp) \
                and (r.get("reviewer") or "").strip().lower() != "claude":
            r["share"], n = "yes" if share else "", n + 1
    if n:
        _write(path, cols, rows)
    return n


def remove(path, file, clause, group, quote_fp):
    """Delete this copy's decisions on one record (going back to the central version). Returns how many."""
    if not os.path.exists(path):
        return 0
    cols, rows = _read(path)
    keep = [r for r in rows if (r["file"], r["clause"], r.get("group") or "", r["quote_fp"]) != (file, clause, group, quote_fp)]
    if len(keep) != len(rows):
        _write(path, cols, keep)
    return len(rows) - len(keep)


def shareable(path="reviews.csv"):
    """A person's decisions marked "public text only, OK to share", cut down to SHARED_FIELDS (no names)."""
    if not os.path.exists(path):
        return []
    return [{k: r.get(k) or "" for k in SHARED_FIELDS if k != "college"} for r in _read(path)[1]
            if (r.get("share") or "").strip().lower() == "yes" and (r.get("decision") or "").strip().lower() in DECISIONS
            and (r.get("reviewer") or "").strip().lower() != "claude"]


def fingerprint(quote):
    return hashlib.sha1(loose(quote or "").encode("utf-8")).hexdigest()[:12]


CLAUDE_PATH = "reviews_claude.csv"   # Claude's calls, kept apart from people's reviews.csv


def load(path="reviews.csv", claude_path=CLAUDE_PATH, shared_path=None, central_paths=()):
    """People's decisions in this copy first, then the library's central decisions, then decisions other colleges
    shared through the library, then Claude's, so a person's call on the same quote wins.
    Each row gets source: local, central, shared or claude. Central rows carry no reviewer name."""
    out = {}
    for p in (path, *central_paths, shared_path, claude_path):
        if not p or not os.path.exists(p):
            continue
        with open(p, newline="", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                d = (row.get("decision") or "").strip().lower()
                if d not in DECISIONS:
                    continue
                row["source"] = ("claude" if p == claude_path else "shared" if p == shared_path
                                 else "central" if p in central_paths else "local")
                if row["source"] == "central":
                    row["reviewer"] = "Centrally reviewed"
                elif p == claude_path:
                    row["reviewer"] = "Claude"
                elif p == shared_path:
                    row["reviewer"] = f"a reviewer at {row.get('college') or 'another college'} (shared library)"
                out.setdefault(f"{row['file']}|{row['clause']}", []).append(dict(row, decision=d))
    return out


def _slug(g):
    from .extract import group_slug          # late import: extract does not import reviews
    return group_slug(g)


def row_group(rv):
    """The group a decision is limited to, as a slug, or None (blank = every group)."""
    g = (rv.get("group") or "").strip()
    return _slug(g) if g else None


def record_group(key, record):
    parts = key.split("|")
    return record.get("group") or (parts[2] if len(parts) > 2 else "all")


def _applies(rv, group):
    g = row_group(rv)
    return g is None or g == group


def decision_for(key, record, reviews):
    """The decision that still applies to this record, or None. A person's decision is
    tied to the exact quote. A new quote that is part of (or contains) a passage a person
    already rejected for this contract and clause is treated as rejected too, so the same
    mistake cannot come back as 'verified' on a re-run.
    A decision with a group set applies only to records of that group; blank = all groups."""
    group = record_group(key, record)
    rows = [rv for rv in reviews.get(pair_key(key), []) if _applies(rv, group)]
    fp = fingerprint(record.get("quote"))
    for rv in rows:
        if rv.get("quote_fp") == fp:
            return rv
    q = loose(record.get("quote") or "")
    for rv in rows:
        old = loose(rv.get("quote") or "")
        if rv["decision"] == "reject" and q and old and (q in old or old in q):
            return dict(rv, note=f"same passage a reviewer rejected: {rv.get('note', '')}")
    return None


def rejected(key, reviews, groups=()):
    """Passages a person rejected for this contract and clause: (quote, reason, group).
    group is None for a rejection that applies to every group. When the groups being
    extracted are known (run_extract.py --groups), a rejection limited to some other
    group is left out."""
    want = {_slug(g) for g in groups}
    out = []
    for rv in reviews.get(pair_key(key), []):
        if rv["decision"] != "reject" or not rv.get("quote"):
            continue
        g = row_group(rv)
        if g is not None and want and g not in want:
            continue
        out.append((rv.get("quote", ""), rv.get("note", ""), g))
    return out


def final_status(key, record, reviews):
    """What the reports show: accepted / rejected (a person decided), claude_accepted /
    claude_rejected (Claude judged it; reviewer "Claude"), otherwise the machine result:
    ok / needs_review / not_found."""
    rv = decision_for(key, record, reviews)
    if rv:
        by_claude = (rv.get("reviewer") or "").strip().lower() == "claude"
        return ("claude_" if by_claude else "") + ("accepted" if rv["decision"] == "accept" else "rejected")
    return record.get("review", "")
