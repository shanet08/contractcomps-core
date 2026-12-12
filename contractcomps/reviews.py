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

FIELDS = ["file", "clause", "decision", "quote_fp", "pdf_page", "reviewer", "date", "note", "quote", "group"]
DECISIONS = ("accept", "reject")


def pair_key(key):
    """'file|clause|group' or 'file|clause' -> 'file|clause'."""
    return "|".join(key.split("|")[:2])


def ensure_group_column(path="reviews.csv"):
    """Add an empty 'group' column to an older reviews.csv. Every other cell is kept as is."""
    if not os.path.exists(path):
        return False
    with open(path, newline="", encoding="utf-8-sig") as fh:
        rd = csv.DictReader(fh)
        cols, rows = list(rd.fieldnames or []), list(rd)
    if "group" in cols:
        return False
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=cols + ["group"])
        w.writeheader()
        w.writerows(dict(r, group="") for r in rows)
    return True


def fingerprint(quote):
    return hashlib.sha1(loose(quote or "").encode("utf-8")).hexdigest()[:12]


CLAUDE_PATH = "reviews_claude.csv"   # Claude's calls, kept apart from people's reviews.csv


def load(path="reviews.csv", claude_path=CLAUDE_PATH):
    """People's decisions first, then Claude's, so a person's call on the same quote wins."""
    out = {}
    for p in (path, claude_path):
        if not p or not os.path.exists(p):
            continue
        with open(p, newline="", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                d = (row.get("decision") or "").strip().lower()
                if d not in DECISIONS:
                    continue
                if p == claude_path:
                    row["reviewer"] = "Claude"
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
