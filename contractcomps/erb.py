"""Oregon ERB precedent library, stored as text only.

Source: the ERB's own public SharePoint library /erb/Documents. The tables on oregon.gov/erb Orders.aspx
("FinalOrdersView", 2,696 board orders) and ArbAwards.aspx ("Public Arb Awards Search", 915 awards) are views
of it. They are read the way those pages read them: Views.asmx for the view ids, Lists.asmx GetListItems
(robots.txt allows /_vti_bin/Lists.asmx and Views.asmx). The State Law Library copy is behind a bot check and is
not used.

Each PDF is downloaded into memory, its page text kept, and the PDF dropped: the store holds text plus a link
to the state's copy. Parsing is kept apart from fetching so it can be tested offline."""
import gzip
import io
import json
import os
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from html import unescape

SP_WEB = "https://www.oregon.gov/erb"
SP_LIST = "Documents"
# View display name -> id, as read from Views.asmx on Dec 12 2026 (used if that call fails)
VIEWS = {"orders": ("FinalOrdersView", "{9BE9E84B-5A22-42CE-88C4-E969CBDBDF61}"),
         "awards": ("Public Arb Awards Search", "{F7B7981B-59A2-4B5A-BA3F-74A0229FFC83}")}
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) erb-index/0.2"
SOAP_NS = "http://schemas.microsoft.com/sharepoint/soap/"
ROW_NS = "#RowsetSchema"

# Index columns (the same as the browser export of the two tables)
ORDER_COLS = ["id", "case", "date", "complainant", "respondent", "case_type", "related_law", "oar", "keywords", "path"]
AWARD_COLS = ["id", "title", "date", "employer", "union", "topic", "prevailing", "arbitrator", "path"]

_last = [0.0]


def fetch(url, data=None, headers=None, delay=1.0, timeout=90):
    """GET/POST with at most one request per second."""
    wait = _last[0] + delay - time.time()
    if wait > 0:
        time.sleep(wait)
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    finally:
        _last[0] = time.time()


# ---------- reading the ERB tables ----------

def soap(service, method, body_xml, get=fetch):
    env = ('<?xml version="1.0" encoding="utf-8"?><soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
           f'<soap:Body><{method} xmlns="{SOAP_NS}">{body_xml}</{method}></soap:Body></soap:Envelope>')
    return get(f"{SP_WEB}/_vti_bin/{service}.asmx", data=env.encode("utf-8"),
               headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{SOAP_NS}{method}"'})


def parse_views(raw):
    """GetViewCollection response -> {display name: view id}."""
    return {v.get("DisplayName"): v.get("Name") for v in ET.fromstring(raw).iter(f"{{{SOAP_NS}}}View")}


def clean(v):
    """'12;#Employer', ';#A;#B;#' and 'string;#<a ...>' -> plain text."""
    v = unescape(v or "")
    if ";#" not in v:
        return " ".join(v.split())
    parts = [p for p in v.split(";#") if p and not p.isdigit() and p != "string"]
    return "; ".join(" ".join(p.split()) for p in parts)


def parse_rows(raw):
    """GetListItems response -> rows as {field: raw value} without the ows_ prefix."""
    return [{k[4:]: v for k, v in z.attrib.items() if k.startswith("ows_")}
            for z in ET.fromstring(raw).iter(f"{{{ROW_NS}}}row")]


def _keywords(r):
    keys = [k for k in r if k.startswith(("Key_x0020_Words", "Keywords_x0020_", "ORS_x0020_243"))]
    return "; ".join(x for x in (clean(r[k]) for k in sorted(keys)) if x)


def order_row(r):
    g = lambda k: clean(r.get(k))
    return {"id": g("ID"), "case": g("Title"), "date": g("Date_x0020_Issued")[:10],
            "complainant": g("Complainant_x002f_Petitioner_x002f_Appellant"), "respondent": g("Respondent_x0028_s_x0029_"),
            "case_type": g("Case_x0020_Type"), "related_law": g("Related_x0020_Law_x002f_Rule"),
            "oar": g("Related_x0020_Rules_x0020_OAR_x0020_Chapter_x0020_115"), "keywords": _keywords(r), "path": g("FileRef")}


def award_row(r):
    g = lambda k: clean(r.get(k))
    return {"id": g("ID"), "title": g("Title"), "date": g("Date_x0020_Issued")[:10], "employer": g("Employer"),
            "union": g("Labor_x0020_Organization"), "topic": g("Topic"), "prevailing": g("Prevailing_x0020_Party"),
            "arbitrator": g("Arbitrator").split(",")[-1].replace("*", "").strip(), "path": g("FileRef")}


def view_rows(kind, get=fetch):
    """Every row of the orders or awards table, as index rows."""
    name, known = VIEWS[kind]
    try:
        vid = parse_views(soap("Views", "GetViewCollection", f"<listName>{SP_LIST}</listName>", get)).get(name) or known
    except Exception:
        vid = known
    raw = soap("Lists", "GetListItems", f"<listName>{SP_LIST}</listName><viewName>{vid}</viewName>"
                                       f"<rowLimit>10000</rowLimit>", get)
    return [(order_row if kind == "orders" else award_row)(r) for r in parse_rows(raw)]


def pdf_url(path):
    """Index path 'erb/Documents/x.pdf' -> the state's URL for it."""
    return "https://www.oregon.gov/" + urllib.parse.quote(path.lstrip("/"))


# ---------- text store (no PDFs kept) ----------

def pdf_pages(data):
    """PDF bytes -> [{pdf_page, printed_page, text}] without writing the PDF anywhere."""
    from .pdftext import read_pages
    return read_pages(io.BytesIO(data))


OCR_VERSION = 2   # bump when OCR settings change, so `erb_index.py ocr` redoes earlier OCR'd records


def ocr_pages(data, scale=3, engine=None):
    """Scanned PDF bytes -> page text by local OCR (pip install pypdfium2 rapidocr_onnxruntime; free, no model calls).
    printed_page is left None: OCR'd footers are not trusted for citations."""
    import numpy, pypdfium2
    if engine is None:
        from rapidocr_onnxruntime import RapidOCR
        engine = RapidOCR()
    out = []
    for i, page in enumerate(pypdfium2.PdfDocument(data), 1):
        # use_cls=False: the upside-down-line check flipped some upright lines and dropped them (seen on ERB scans)
        result, _ = engine(numpy.asarray(page.render(scale=scale).to_pil().convert("RGB")), use_cls=False)
        out.append({"pdf_page": i, "printed_page": None, "text": "\n".join(r[1] for r in result or [])})
    return out


def latest(records):
    """Last record per (kind, id): a re-done record is appended, never rewritten in place."""
    return {(r["kind"], r["id"]): r for r in records}


def store_ids(path):
    return {(r["kind"], r["id"]) for r in read_store(path)}


def read_store(path):
    """Records from the gzip JSON-lines store; a half-written last line (power cut) is skipped."""
    if not os.path.exists(path):
        return []
    out = []
    with gzip.open(path, "rt", encoding="utf-8") as f:
        try:
            for line in f:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
        except EOFError:
            pass
    return out


def append_store(path, rec):
    """One gzip member per record, so a crash loses at most the record being written."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with gzip.open(path, "at", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def record(kind, row, pages):
    return {"kind": kind, "id": row["id"], "meta": {k: v for k, v in row.items() if k not in ("id", "path")},
            "url": pdf_url(row["path"]), "pages": [{"pdf_page": p["pdf_page"], "printed_page": p.get("printed_page"),
                                                    "text": p["text"]} for p in pages]}


# ---------- search hookup ----------

def key(rec):
    return f"erb:{rec['kind']}:{rec['id']}"


def label(rec):
    """(source, title) for search results."""
    m = rec["meta"]
    if rec["kind"] == "orders":
        return "ERB order", f"{m.get('case', '')} · {m.get('complainant', '')} v. {m.get('respondent', '')} · {m.get('date', '')}"
    return "Arbitration award", f"{m.get('title', '')} · {m.get('employer', '')} / {m.get('union', '')} · {m.get('date', '')}"


def pages_by_key(records):
    return {key(r): r["pages"] for r in records}
