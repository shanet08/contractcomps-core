"""ERB precedent library, text only (no model calls, no PDFs kept).

  python erb_index.py index               read the ERB orders and awards tables -> data/erb/orders.tsv, awards.tsv
  python erb_index.py index --from DIR    or take them from a browser export (erb_orders_index.tsv, erb_awards_index.tsv)
  python erb_index.py fetch [orders|awards] [--limit N]
                                          download each PDF into memory, keep its page text in erb_text/erb.jsonl.gz,
                                          drop the PDF. One request per second; re-running skips what is stored.
  python erb_index.py ocr [--limit N]     re-download the scanned ones (no text layer) and read them by local OCR
                                          (pip install pypdfium2 rapidocr_onnxruntime). Free; re-running skips done ones.

Search (/search in the app) then covers these texts, each linked to the state's PDF."""
import csv, os, sys, time
try:
    import truststore; truststore.inject_into_ssl()
except ImportError:
    pass
from contractcomps import erb
from contractcomps.pdftext import needs_ocr

OUT = os.path.join("data", "erb")
STORE = os.path.join("erb_text", "erb.jsonl.gz")
COLS = {"orders": erb.ORDER_COLS, "awards": erb.AWARD_COLS}


def write_tsv(path, rows, cols):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, cols, delimiter="\t", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def read_tsv(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def arg(name, default=None):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


def index():
    os.makedirs(OUT, exist_ok=True)
    src = arg("--from")
    for kind in ("orders", "awards"):
        rows = read_tsv(os.path.join(src, f"erb_{kind}_index.tsv")) if src else erb.view_rows(kind)
        write_tsv(os.path.join(OUT, f"{kind}.tsv"), rows, COLS[kind])
        print(f"{kind}: {len(rows)} rows -> {OUT}/{kind}.tsv")


def fetch():
    kinds = [k for k in ("orders", "awards") if k in sys.argv] or ["orders", "awards"]
    limit = int(arg("--limit", 0)) or None
    have = erb.store_ids(STORE)
    failed, scanned, done = [], 0, 0
    start = time.time()
    for kind in kinds:
        todo = [r for r in read_tsv(os.path.join(OUT, f"{kind}.tsv")) if (kind, r["id"]) not in have and r["path"]]
        for r in todo[:limit]:
            url = erb.pdf_url(r["path"])
            try:
                data = erb.fetch(url)
                if not data.startswith(b"%PDF"):
                    raise ValueError("not a PDF")
                pages = erb.pdf_pages(data)
            except Exception as e:
                failed.append(f"{kind} {r['id']} {url}: {type(e).__name__}: {e}")
                continue
            rec = erb.record(kind, r, pages)
            rec["scan_suspected"] = needs_ocr(pages)
            scanned += rec["scan_suspected"]
            erb.append_store(STORE, rec)
            done += 1
            if done % 50 == 0:
                print(f"{done} stored, {len(failed)} failed, {os.path.getsize(STORE) / 1e6:.1f} MB, "
                      f"{(time.time() - start) / 60:.0f} min")
    size = os.path.getsize(STORE) / 1e6 if os.path.exists(STORE) else 0
    report = [f"Stored this run: {done}", f"Look scanned (no text, need OCR): {scanned}", f"Failed: {len(failed)}",
              f"Store now: {len(have) + done} documents, {size:.1f} MB ({STORE})", ""] + failed
    os.makedirs(OUT, exist_ok=True)
    open(os.path.join(OUT, "fetch_report.md"), "w", encoding="utf-8").write("\n".join(report) + "\n")
    print("\n".join(report[:5] + failed[:20]))


def ocr():
    """OCR'd text is appended as a newer record for the same document; the app and search keep the latest."""
    from rapidocr_onnxruntime import RapidOCR
    engine = RapidOCR()
    todo = [r for r in erb.latest(erb.read_store(STORE)).values() if (r.get("scan_suspected") or r.get("ocr"))
            and r.get("ocr") != erb.OCR_VERSION]
    limit = int(arg("--limit", 0)) or None
    done, still, failed = 0, [], []
    for r in todo[:limit]:
        try:
            data = erb.fetch(r["url"])
            if not data.startswith(b"%PDF"):
                raise ValueError("not a PDF")
            pages = erb.ocr_pages(data, engine=engine)
        except Exception as e:
            failed.append(f"{r['kind']} {r['id']} {r['url']}: {type(e).__name__}: {e}")
            continue
        erb.append_store(STORE, dict(r, pages=pages, ocr=erb.OCR_VERSION, scan_suspected=needs_ocr(pages)))
        done += 1
        if needs_ocr(pages):
            still.append(f"{r['kind']} {r['id']} {r['url']}")
        print(f"{done}/{len(todo[:limit])} {r['kind']} {r['id']}: {sum(len(p['text']) for p in pages)} chars")
    report = [f"OCR'd this run: {done} of {len(todo)} scanned", f"Still little text after OCR: {len(still)}",
              f"Failed: {len(failed)}", ""] + still + failed
    open(os.path.join(OUT, "ocr_report.md"), "w", encoding="utf-8").write("\n".join(report) + "\n")
    print("\n".join(report[:3] + failed[:20]))


if __name__ == "__main__":
    {"index": index, "fetch": fetch, "ocr": ocr}[sys.argv[1] if len(sys.argv) > 1 else "index"]()
