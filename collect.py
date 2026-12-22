"""Collector: download every contract in manifest.csv and report how well it reads.

Usage:  python collect.py            (downloads new files, re-reads all)
        python collect.py --force    (download everything again)
        python collect.py --ocr      (also read image-only pages by free local OCR: pip install pypdfium2 rapidocr_onnxruntime)
Outputs: pdfs/ (the files), report.csv, report.md, state.json (hashes for change detection).
Nothing is sent anywhere. Share report.md with Claude to see what needs fixing."""
import csv, hashlib, json, os, re, sys, urllib.request, urllib.error
try:                      # use the Windows/macOS certificate store (fixes "unable to get local issuer certificate")
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass
from contractcomps.pdftext import read_pages, needs_ocr, load_ocr, ocr_scanned
from contractcomps.taxonomy import COMMUNITY_COLLEGE
from contractcomps.extract import candidate_pages
from contractcomps.verify import looks_like_toc

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) ContractComps-collector/0.1"
FORCE = "--force" in sys.argv
OCR = "--ocr" in sys.argv


def slug(*parts):
    return re.sub(r"[^A-Za-z0-9]+", "_", "_".join(parts)).strip("_")[:90]


def download(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/pdf,*/*"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
            final = r.geturl()
    except urllib.error.HTTPError as e:
        return {"http": e.code, "error": f"HTTP {e.code}"}
    except Exception as e:
        return {"http": None, "error": f"{type(e).__name__}: {e}"}
    if not data.startswith(b"%PDF"):
        return {"http": 200, "error": "not a PDF (page or login wall returned)", "final_url": final}
    with open(dest, "wb") as f:
        f.write(data)
    return {"http": 200, "final_url": final, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}


def analyze(path):
    pages = read_pages(path)
    total = len(pages)
    chars = sum(len(p["text"]) for p in pages)
    out = {"pages": total, "text_chars": chars, "scan_suspected": needs_ocr(pages),
           "junk_glyphs": sum(p["text"].count("�") for p in pages),
           "toc_pages": [p["pdf_page"] for p in pages if looks_like_toc(p["text"], p["pdf_page"])],
           "printed_detected": sum(1 for p in pages if p["printed_page"] and not p.get("printed_page_inferred")),
           "printed_conflicts": sum(1 for p in pages if p.get("printed_page_conflict"))}
    clauses = {}
    toc = set(out["toc_pages"])
    for c in COMMUNITY_COLLEGE:
        cand = [p for p in candidate_pages(pages, c, limit=12) if p["pdf_page"] not in toc][:3]
        clauses[c.key] = [f"{p['pdf_page']}" + (f" (p.{p['printed_page']})" if p["printed_page"] else "") for p in cand]
    out["clauses"] = clauses
    return out


def main():
    os.makedirs("pdfs", exist_ok=True)
    state = json.load(open("state.json")) if os.path.exists("state.json") else {}
    rows = []
    for m in csv.DictReader(open("manifest.csv", encoding="utf-8")):
        name = slug(m["college"], m["unit"]) + ".pdf"
        dest = os.path.join("pdfs", name)
        row = dict(m, file=name, status="", note="")
        if FORCE or not os.path.exists(dest):
            d = download(m["url"], dest)
            if d.get("error"):
                row.update(status="DOWNLOAD FAILED", note=d["error"]); rows.append(row); print("x", name, d["error"]); continue
            prev = state.get(m["url"], {}).get("sha256")
            row["status"] = "NEW" if not prev else ("CHANGED" if prev != d["sha256"] else "unchanged")
            state[m["url"]] = {"sha256": d["sha256"], "bytes": d["bytes"]}
            if d.get("final_url") != m["url"]:
                row["note"] = f"redirected to {d['final_url']}"
        else:
            row["status"] = "cached"
        try:
            if OCR and not load_ocr(dest):
                from contractcomps.erb import ocr_pages
                if done := ocr_scanned(dest, ocr_pages):
                    row["note"] = f"{row['note']} OCR read PDF pages {done}".strip()
            row.update(analyze(dest))
        except Exception as e:
            row.update(status="READ FAILED", note=f"{type(e).__name__}: {e}")
        rows.append(row); print("ok", name, row.get("pages"), "pages")
    json.dump(state, open("state.json", "w"), indent=1)
    write_reports(rows)


def write_reports(rows):
    keys = ["college", "unit", "status", "pages", "text_chars", "scan_suspected", "junk_glyphs",
            "toc_pages", "printed_detected", "printed_conflicts", "note", "url"]
    with open("report.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore"); w.writeheader(); w.writerows(rows)
    L = ["# Collector report", "", f"{len(rows)} contracts. Problems first.", ""]
    bad = [r for r in rows if r["status"] in ("DOWNLOAD FAILED", "READ FAILED") or r.get("scan_suspected")]
    L.append("## Problems")
    for r in bad:
        L.append(f"- {r['college']} / {r['unit']}: {r['status']} {r.get('note','')} {'(looks like a scan, needs OCR)' if r.get('scan_suspected') else ''}")
    if not bad: L.append("- none")
    L += ["", "## Read quality", "", "| College | Unit | Pages | Junk glyphs | Contents pages | Footer found | Footer conflicts |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        if r.get("pages"):
            L.append(f"| {r['college']} | {r['unit']} | {r['pages']} | {r['junk_glyphs']} | {r['toc_pages']} | {r['printed_detected']}/{r['pages']} | {r['printed_conflicts']} |")
    L += ["", "## Where each clause is likely to be (PDF page, printed page), contents pages skipped", ""]
    for r in rows:
        if r.get("clauses"):
            L.append(f"### {r['college']} / {r['unit']}")
            for k, v in r["clauses"].items():
                L.append(f"- {k}: {', '.join(v) if v else 'no candidate pages'}")
            L.append("")
    open("report.md", "w", encoding="utf-8").write("\n".join(L))
    print("\nWrote report.md and report.csv")


if __name__ == "__main__":
    main()
