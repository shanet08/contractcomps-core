"""ERB precedent library, free steps (no model calls).

  python erb_index.py index   -> data/erb/orders_lawlibrary.csv, orders_erb.csv, awards_erb.csv, index_report.md
  python erb_index.py pilot   -> erb_text/ (order texts, award PDFs; not committed), data/erb/pilot.csv, pilot_report.md

One request per second to each site. Re-running skips files already downloaded."""
import csv, os, sys
from collections import Counter
try:
    import truststore; truststore.inject_into_ssl()
except ImportError:
    pass
from contractcomps import erb
from contractcomps.pdftext import read_pages, needs_ocr

OUT, TEXT = os.path.join("data", "erb"), "erb_text"


def write_csv(path, rows, fields=None):
    fields = fields or sorted({k for r in rows for k in r})
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def read_csv(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def fill_rates(rows):
    n = len(rows) or 1
    return {k: sum(1 for r in rows if r.get(k)) / n for k in sorted({k for r in rows for k in r})}


def index():
    os.makedirs(OUT, exist_ok=True)
    report = ["# ERB index report", ""]
    lib = erb.cdm_index()
    write_csv(os.path.join(OUT, "orders_lawlibrary.csv"), lib,
              ["pointer", "case", "name", "date", "type", "filetype", "parent"])
    types = Counter(r["type"] for r in lib)
    report += [f"Law Library orders: {len(lib)}", "", "| type | count |", "|---|---|"]
    report += [f"| {t or '(blank)'} | {n} |" for t, n in types.most_common()]
    for name, view in [("orders_erb", erb.ORDERS_VIEW), ("awards_erb", erb.AWARDS_VIEW)]:
        try:
            rows = erb.sp_view_rows(view)
        except Exception as e:
            report += ["", f"{view}: FAILED {type(e).__name__}: {e}"]
            continue
        for r in rows:
            r["url"] = erb.file_url(r)
        write_csv(os.path.join(OUT, name + ".csv"), rows)
        report += ["", f"{view}: {len(rows)} rows", "", "| field | filled |", "|---|---|"]
        report += [f"| {k} | {v:.0%} |" for k, v in fill_rates(rows).items()]
    open(os.path.join(OUT, "index_report.md"), "w", encoding="utf-8").write("\n".join(report) + "\n")
    print("\n".join(report))


def employer_field(rows):
    return next((k for k in (rows[0] if rows else {}) if "employer" in k.lower()), "")


def pilot():
    lib = read_csv(os.path.join(OUT, "orders_lawlibrary.csv"))
    hits = set()
    for phrase in erb.SCOPE_PHRASES:
        found = erb.cdm_search(phrase)
        print(f"full-text '{phrase}': {len(found)} orders")
        hits |= found
    chosen = erb.pilot_orders(lib, hits)
    by_ptr = {int(r["pointer"]): r for r in lib}
    os.makedirs(os.path.join(TEXT, "orders"), exist_ok=True)
    out = []
    for i, (p, reason) in enumerate(sorted(chosen.items()), 1):
        path = os.path.join(TEXT, "orders", f"{p}.txt")
        if not os.path.exists(path):
            try:
                text = erb.parse_cdm_item(erb.fetch(erb.cdm_item_url(p)))
            except Exception as e:
                print(f"order {p}: {type(e).__name__}: {e}")
                continue
            open(path, "w", encoding="utf-8").write(text)
        chars = os.path.getsize(path)
        r = by_ptr.get(p, {})
        out.append({"kind": "order", "id": p, "case": r.get("case", ""), "name": r.get("name", ""),
                    "date": r.get("date", ""), "reason": reason, "chars": chars, "scan_suspected": "",
                    "file": path, "url": erb.cdm_pdf_url(p)})
        if i % 50 == 0:
            print(f"orders {i}/{len(chosen)}")
    awards_path = os.path.join(OUT, "awards_erb.csv")
    awards = read_csv(awards_path) if os.path.exists(awards_path) else []
    field = employer_field(awards)
    picked = erb.pilot_awards(awards, field) if field else []
    os.makedirs(os.path.join(TEXT, "awards"), exist_ok=True)
    for a in picked:
        url = a.get("url", "")
        name = os.path.basename(url.split("?")[0]) or a.get("ID", "award") + ".pdf"
        path = os.path.join(TEXT, "awards", name)
        if url and not os.path.exists(path):
            try:
                data = erb.fetch(url)
            except Exception as e:
                print(f"award {url}: {type(e).__name__}: {e}")
                continue
            if not data.startswith(b"%PDF"):
                print(f"award {url}: not a PDF")
                continue
            open(path, "wb").write(data)
        try:
            pages = read_pages(path)
            chars, scan = sum(len(p["text"]) for p in pages), needs_ocr(pages)
        except Exception as e:
            chars, scan = 0, f"unreadable: {type(e).__name__}"
        out.append({"kind": "award", "id": a.get("ID", ""), "case": name, "name": a.get(field, ""),
                    "date": a.get("Created", "") or a.get("Modified", ""), "reason": "college/school employer",
                    "chars": chars, "scan_suspected": scan, "file": path, "url": url})
    write_csv(os.path.join(OUT, "pilot.csv"), out,
              ["kind", "id", "case", "name", "date", "reason", "chars", "scan_suspected", "file", "url"])
    orders = [r for r in out if r["kind"] == "order"]
    aw = [r for r in out if r["kind"] == "award"]
    rep = ["# ERB pilot corpus", "",
           f"Orders: {len(orders)} " + str(dict(Counter(r['reason'] for r in orders))),
           f"Orders with no text: {sum(1 for r in orders if int(r['chars']) < 200)}",
           f"Order text, total characters: {sum(int(r['chars']) for r in orders):,}",
           f"Awards: {len(aw)} (employer field: {field or 'NOT FOUND'})",
           f"Awards that look scanned (need OCR): {sum(1 for r in aw if r['scan_suspected'] is True or r['scan_suspected'] == 'True')}",
           f"Award text, total characters: {sum(int(r['chars']) for r in aw):,}"]
    open(os.path.join(OUT, "pilot_report.md"), "w", encoding="utf-8").write("\n".join(rep) + "\n")
    print("\n".join(rep))


if __name__ == "__main__":
    {"index": index, "pilot": pilot}[sys.argv[1] if len(sys.argv) > 1 else "index"]()
