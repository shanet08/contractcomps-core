"""Re-check every saved quote in extractions.json against the PDFs, with no model calls.

Use after a change to the verifier (contractcomps/verify.py). Only the verification
fields are updated: status, pdf_page, printed_page, gaps, spans_to and the verifier's own
problem notes. Quotes, fields, groups and reviews.csv are never touched.

Review is only ever made stricter here:
  - an 'ok' record whose quote no longer verifies (or now has '...' gaps) -> needs_review
  - a needs_review record whose quote now verifies stays needs_review, because the second
    run's record is not saved, so agree() (same page, same numbers, same payment type)
    cannot be re-tested. A note is added; re-running the pair or accepting it in
    reviews.csv clears it.

    python reverify.py --dry-run     # show what would change, write nothing
    python reverify.py               # update extractions.json, then run: python run_extract.py --report
"""
import json, os, sys
from contractcomps.pdftext import read_pages
from contractcomps.verify import verify
from contractcomps.extract import value_text

CACHE = "extractions.json"
PDF_DIR = "pdfs"
NOTE = "quote now verifies after a verifier fix; second run not re-checked, so still needs review"
# problem notes written by verify(); every other note (pairing, payment type ...) is kept
VERIFY_NOTES = ("quote not found in document", "matched ignoring spacing", "quote leaves out text",
                "quote runs from pdf page", "quote is on pdf page", "numbers in value not in quote",
                "quote too short to verify", "a part of the quote between", NOTE)


def recheck(r, pages):
    # older records have no model_page: their cited page is the verified pdf_page
    cited = r.get("model_page") if r.get("model_page") is not None else r.get("pdf_page")
    v = verify(pages, cited,r.get("quote") or "", value_text(r.get("fields")))
    new = dict(r)
    new["status"] = "unverified" if v["status"] == "not_found" else v["status"]
    new["pdf_page"] = v["found_on"]
    new["printed_page"] = next((p["printed_page"] for p in pages if p["pdf_page"] == v["found_on"]), None)
    new["gaps"] = v.get("gaps", False)
    new["spans_to"] = v.get("spans_to")
    kept = [p for p in (r.get("problems") or []) if not p.startswith(VERIFY_NOTES)]
    new["problems"] = list(v["problems"]) + kept
    if r.get("review") == "ok" and (new["status"] != "verified" or new["gaps"]):
        new["review"] = "needs_review"
    if (r.get("review") == "needs_review" and r.get("status") != "verified"
            and new["status"] == "verified"):
        new["problems"].append(NOTE)
    return new


def main():
    dry = "--dry-run" in sys.argv
    cache = json.load(open(CACHE, encoding="utf-8"))
    pages_by_file, changes = {}, []
    for key, r in cache.items():
        if not r.get("quote") or r.get("status") in ("not_found", "error"):
            continue
        name = key.split("|")[0]
        if name not in pages_by_file:
            path = os.path.join(PDF_DIR, name)
            pages_by_file[name] = read_pages(path) if os.path.exists(path) else None
        if pages_by_file[name] is None:
            print(f"skipped (pdf missing): {key}"); continue
        new = recheck(r, pages_by_file[name])
        # a field that was absent and is now its empty default (older records) is no change
        if all(new.get(f) == r.get(f) or (f not in r and not new.get(f)) for f in set(new) | set(r)):
            continue
        if new != r:
            changes.append((key, r, new))
            cache[key] = new
    for key, old, new in changes:
        print(f"{key}: status {old.get('status')} -> {new['status']}, review {old.get('review')} -> "
              f"{new.get('review')}, page {old.get('pdf_page')} -> {new['pdf_page']}")
    print(f"{len(changes)} records changed" + (" (dry run, nothing written)" if dry else ""))
    if not dry and changes:
        json.dump(cache, open(CACHE, "w", encoding="utf-8"), indent=1)


if __name__ == "__main__":
    main()
