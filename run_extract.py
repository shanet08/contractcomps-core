"""Live extraction. For each PDF in pdfs/, ask the model for each clause twice,
verify the quote against the PDF, and write extractions.csv and extractions.md.

Usage (PowerShell, from this folder):
    $env:ANTHROPIC_API_KEY = "paste-your-key"
    python run_extract.py --dry-run          # shows how many calls, spends nothing
    python run_extract.py --limit 1          # one contract first
    python run_extract.py                    # all contracts, 4 core clauses (Batch API: half price,
                                             # results usually within an hour; --no-batch to watch live)
    python run_extract.py --all-clauses      # all 14 clause types
    python run_extract.py --retry            # re-run what is not verified/accepted, plus rejected records
    python run_extract.py --files Rogue_CC_Faculty,Oregon_Coast --clauses wage_increase --force-pairs
                                             # re-run only those contracts and clauses, even if cached
    python run_extract.py --report           # rebuild the reports after editing reviews.csv (no model calls)
Results are cached in extractions.json, so a re-run only pays for new work.
Each record is keyed file|clause|group: a contract with separate provisions for several
employee groups (e.g. faculty and professional staff) gets one record per group. A
contract and clause (a "pair") is always re-run as a whole and all its records replaced."""
import argparse, csv, glob, json, os, sys, time

try:
    import truststore; truststore.inject_into_ssl()
except Exception:
    pass

from contractcomps.pdftext import read_pages
from contractcomps.taxonomy import BY_KEY, PAYMENT_TYPE_NOTES
from contractcomps.extract import run_pair, extract_clause
from contractcomps.llm import StubLLM, cost
from contractcomps import reviews as rv

CORE = ["wage_increase", "step_schedule", "one_time_payment", "reopener"]
CACHE = "extractions.json"


def load_cache(path=CACHE):
    """Load extractions.json. Older 'file|clause' keys become 'file|clause|all' (data kept)."""
    if not os.path.exists(path):
        return {}
    raw = json.load(open(path, encoding="utf-8"))
    out = {}
    for k, r in raw.items():
        if k.count("|") == 1:
            k = f"{k}|all"
            r = dict(r, group=r.get("group") or "all")
        out[k] = r
    return out


def pair_records(cache, name, clause):
    pre = f"{name}|{clause}|"
    return {k: r for k, r in cache.items() if k.startswith(pre)}


def needs_retry(records, reviews):
    """Re-run a pair if any of its records is not ok/accepted, or a person rejected one."""
    if not records:
        return True
    return any(rv.final_status(k, r, reviews) not in ("ok", "accepted", "claude_accepted") for k, r in records.items())


class Retry:
    """Wrap a model so a brief network or rate-limit error is retried."""
    def __init__(self, llm): self.llm = llm
    @property
    def last_stop(self): return getattr(self.llm, "last_stop", None)

    def complete(self, system, user):
        for wait in (2, 8, 30, 0):
            try:
                return self.llm.complete(system, user)
            except Exception as e:
                if not wait: raise
                print(f"   retrying after {type(e).__name__}", flush=True); time.sleep(wait)


class _Recorder:
    """Captures the prompt run_pair would send, without sending it."""
    def __init__(self): self.prompt = None
    def complete(self, system, user):
        self.prompt = (system, user)
        return "{}"


def run_batched(jobs, llm, batch_id=None, on_created=print):
    """jobs: list of (pages, clause, exclude, groups). Sends both runs of every pair in one
    batch, then replays run_pair on the replies, so checking and the two-run rule are unchanged."""
    prompts = {}
    for i, (pages, clause, exclude, groups) in enumerate(jobs):
        rec = _Recorder()
        extract_clause(pages, clause, rec, exclude, groups)
        if rec.prompt:                            # no candidate pages -> no call needed
            prompts[f"p{i}a"] = prompts[f"p{i}b"] = rec.prompt
    replies = llm.batch(prompts, batch_id=batch_id, on_created=on_created) if prompts else {}
    return [run_pair(pages, clause, StubLLM([replies.get(f"p{i}a", ""), replies.get(f"p{i}b", "")]),
                     exclude, groups) for i, (pages, clause, exclude, groups) in enumerate(jobs)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="only the first N contracts")
    ap.add_argument("--all-clauses", action="store_true")
    ap.add_argument("--clauses", default="", help="comma list of clause keys")
    ap.add_argument("--files", default="",
                    help="comma list of substrings; only PDFs whose filename contains one of them")
    ap.add_argument("--groups", default="",
                    help="comma list of employee groups to tell the model about, e.g. "
                         "\"faculty,professional employees\" (verification is unchanged)")
    ap.add_argument("--redo", action="store_true",
                    help="re-run the selected contracts and clauses even if cached (same as --force-pairs)")
    ap.add_argument("--force-pairs", action="store_true",
                    help="re-run the selected contracts and clauses even if cached ok/accepted; "
                         "other cached records and reviews.csv are left alone")
    ap.add_argument("--retry", action="store_true",
                    help="re-run contract/clause pairs with any record that is not verified-and-agreed "
                         "or accepted by a person, or that a person rejected")
    ap.add_argument("--no-batch", action="store_true",
                    help="send calls one at a time (full price, results as you watch) instead of "
                         "the Batch API (half price, results usually within an hour)")
    ap.add_argument("--batch-id", default="", help="collect a batch already sent (printed when it was sent)")
    a = ap.parse_args()

    keys = [k for k in a.clauses.split(",") if k] or (list(BY_KEY) if a.all_clauses else CORE)
    bad = [k for k in keys if k not in BY_KEY]
    if bad: sys.exit(f"Unknown clause keys: {bad}. Valid: {list(BY_KEY)}")
    files = sorted(glob.glob("pdfs/*.pdf"))
    subs = [s for s in a.files.split(",") if s]
    if subs:
        files = [f for f in files if any(s.lower() in os.path.basename(f).lower() for s in subs)]
        missing = [s for s in subs if not any(s.lower() in os.path.basename(f).lower() for f in files)]
        if missing: sys.exit(f"No PDF matches: {missing}")
    if a.limit: files = files[:a.limit]
    if not files: sys.exit("No PDFs in pdfs/. Run python collect.py first.")

    groups = [g.strip() for g in a.groups.split(",") if g.strip()]
    cache = load_cache()
    reviews = rv.load()
    force = a.force_pairs or a.redo
    todo = []
    for f in files:
        for k in keys:
            recs = pair_records(cache, os.path.basename(f), k)
            if force or not recs or (a.retry and needs_retry(recs, reviews)):
                todo.append((f, k))
    print(f"{len(files)} contracts x {len(keys)} clauses; {len(todo)} to run (up to {2*len(todo)} model calls)")
    if a.dry_run:
        for f, k in todo: print(f"   {os.path.basename(f)} :: {k}")
        print("Dry run: nothing sent. Rough cost is about $0.02 per clause with the Batch API, $0.04 with --no-batch."); return
    if not os.environ.get("ANTHROPIC_API_KEY"):
        sys.exit('No key found. In PowerShell run:  $env:ANTHROPIC_API_KEY = "your-key"')

    from contractcomps.llm import AnthropicLLM
    base = AnthropicLLM()
    llm = Retry(base)
    pages_cache = {}
    if not a.no_batch:
        for f, _ in todo:
            if f not in pages_cache: pages_cache[f] = read_pages(f)
        jobs = [(pages_cache[f], BY_KEY[k], rv.rejected(f"{os.path.basename(f)}|{k}", reviews, groups), groups)
                for f, k in todo]
        def saved(bid):
            open(CACHE + ".batch.txt", "w").write(bid + "\n")
            print(f"Batch sent: {bid}. Waiting for results (usually under an hour). If this window closes, "
                  f"run the same command with --batch-id {bid}", flush=True)
        for (f, k), new in zip(todo, run_batched(jobs, base, a.batch_id or None, saved)):
            name = os.path.basename(f)
            for old in pair_records(cache, name, k): del cache[old]
            for r in new: cache[f"{name}|{k}|{r['group']}"] = r
        json.dump(cache, open(CACHE, "w", encoding="utf-8"), indent=1)
        print(f"Batch done: about ${cost(base.model, *base.last_usage) / 2:.2f} (half the list price)")
        todo = []
    for i, (f, k) in enumerate(todo, 1):
        name = os.path.basename(f)
        if f not in pages_cache: pages_cache[f] = read_pages(f)
        pages = pages_cache[f]
        print(f"[{i}/{len(todo)}] {name} :: {k}", flush=True)
        try:
            new = run_pair(pages, BY_KEY[k], llm, rv.rejected(f"{name}|{k}", reviews, groups), groups)
        except Exception as e:
            new = [{"clause": k, "group": "all", "status": "error", "review": "needs_review",
                    "problems": [f"{type(e).__name__}: {e}"]}]
        for old in pair_records(cache, name, k):          # the pair's records are replaced as a whole
            del cache[old]
        for r in new:
            cache[f"{name}|{k}|{r['group']}"] = r
        json.dump(cache, open(CACHE, "w", encoding="utf-8"), indent=1)   # save after every clause

    write(cache)


def write(cache):
    reviews = rv.load()
    rows = []
    for key, r in sorted(cache.items()):
        name, clause, group = (key.split("|") + ["all"])[:3]
        d = rv.decision_for(key, r, reviews)
        ptype = r.get("payment_type") or ""
        rows.append({"file": name, "clause": clause, "group": group,
                     "payment_type": ptype, "payment_type_note": PAYMENT_TYPE_NOTES.get(ptype, ""),
                     "final": rv.final_status(key, r, reviews),
                     "review": r.get("review", ""), "status": r.get("status", ""),
                     "pdf_page": r.get("pdf_page") or "", "model_page": r.get("model_page") or "",
                     "printed_page": r.get("printed_page") or "",
                     "quote": (r.get("quote") or "").replace("\n", " "),
                     "fields": json.dumps(r.get("fields"), ensure_ascii=False) if r.get("fields") else "",
                     "problems": "; ".join(r.get("problems") or []),
                     "reviewer_note": (d or {}).get("note", ""),
                     "reviewer": (d or {}).get("reviewer", ""), "review_date": (d or {}).get("date", "")})
    with open("extractions.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    n = lambda v: sum(r["final"] == v for r in rows)
    ok = n("ok") + n("accepted")
    lines = [f"# Extraction results\n", f"{len(rows)} records: {n('ok')} verified and agreed, "
             f"{n('accepted')} accepted by a person, {n('rejected')} rejected by a person, "
             f"{n('claude_accepted')} accepted and {n('claude_rejected')} rejected by Claude, "
             f"{n('needs_review')} need review, {n('not_found')} not found.\n"]
    if any(r["payment_type"] for r in rows):
        lines.append("Payment types (one-time payments):\n")
        lines += [f"- {t}: {note}" for t, note in PAYMENT_TYPE_NOTES.items()] + [""]
    for r in rows:
        lines.append(f"## {r['file']} :: {r['clause']} :: {r['group']} :: {r['final'].upper()}")
        lines.append(f"PDF page {r['pdf_page'] or r['model_page'] or ''} (printed {r['printed_page'] or 'n/a'}). Status: {r['status']}")
        if r["payment_type"]: lines.append(f"Payment type: {r['payment_type']}. {r['payment_type_note']}")
        if r["quote"]: lines.append(f"> {r['quote']}")
        if r["fields"]: lines.append(f"Fields: {r['fields']}")
        if r["problems"]: lines.append(f"Problems: {r['problems']}")
        if r["reviewer_note"]: lines.append(f"Reviewer: {r['reviewer_note']}")
        lines.append("")
    open("extractions.md", "w", encoding="utf-8").write("\n".join(lines))
    print(f"\nDone. {ok} of {len(rows)} verified and agreed or accepted. See extractions.md and extractions.csv")


if __name__ == "__main__":
    if sys.argv[1:] == ["--report"]:          # rebuild extractions.md/.csv after editing reviews.csv
        write(load_cache())
    else:
        main()
