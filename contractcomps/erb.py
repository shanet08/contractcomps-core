"""Oregon ERB precedent library: read the public indexes of ERB orders and arbitration awards.

Sources (all public, see docs in the Dec 8 proposal):
  - State of Oregon Law Library CONTENTdm collection p17027coll9: every ERB order since 1969,
    metadata plus OCR/full text via its JSON web services (robots: Crawl-Delay 1).
  - ERB's SharePoint library /erb/Documents: the tables on Orders.aspx and ArbAwards.aspx are
    views of it ("FinalOrdersView", "Public Arb Awards Search"), read through Lists.asmx
    (robots.txt allows /_vti_bin/Lists.asmx).
Parsing is kept apart from fetching so it can be tested offline."""
import json
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from html import unescape

CDM = "https://cdm17027.contentdm.oclc.org/digital/bl/dmwebservices/index.php?q="
COLL = "p17027coll9"
SP_WEB = "https://www.oregon.gov/erb"
SP_LIST = "Documents"
AWARDS_VIEW = "Public Arb Awards Search"
ORDERS_VIEW = "FinalOrdersView"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) erb-index/0.1"
SOAP_NS = "http://schemas.microsoft.com/sharepoint/soap/"
ROW_NS = "#RowsetSchema"

_last = [0.0]


def fetch(url, data=None, headers=None, delay=1.0, timeout=90):
    """GET/POST with one request per second at most (the sites' crawl delay)."""
    wait = _last[0] + delay - time.time()
    if wait > 0:
        time.sleep(wait)
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    finally:
        _last[0] = time.time()


# ---------- CONTENTdm (Law Library) ----------

def cdm_query_url(start, maxrecs=1024, search="0", fields="title!subjec!date!type!find"):
    return f"{CDM}dmQuery/{COLL}/{search}/{fields}/nosort/{maxrecs}/{start}/1/0/0/0/0/json"


def text_of(v):
    return v.strip() if isinstance(v, str) else ""      # CONTENTdm returns {} for empty fields


def parse_cdm_page(raw):
    """dmQuery JSON -> (total, records). Records keep pointer, parent and the four ERB fields."""
    d = json.loads(raw)
    recs = [{"pointer": r["pointer"], "parent": r.get("parentobject", -1), "filetype": r.get("filetype", ""),
             "case": text_of(r.get("title")), "name": text_of(r.get("subjec")),
             "date": text_of(r.get("date")), "type": text_of(r.get("type")).strip("; \n")}
            for r in d.get("records", [])]
    return int(d["pager"]["total"]), recs


def cdm_index(get=fetch):
    """Every order in the collection (about 4,900 records in five requests)."""
    out, start, total = [], 1, None
    while total is None or start <= total:
        total, recs = parse_cdm_page(get(cdm_query_url(start)))
        if not recs:
            break
        out += recs
        start += len(recs)
    return out


def cdm_search(phrase, get=fetch):
    """Order pointers whose full text contains the phrase. Hits on single pages of a
    multi-page object point at the parent order."""
    q = f"transc^{phrase.replace(' ', '%20')}^all^and"
    out, start, total = set(), 1, None
    while total is None or start <= total:
        total, recs = parse_cdm_page(get(cdm_query_url(start, search=q, fields="title")))
        if not recs:
            break
        out |= {int(r["parent"]) if int(r["parent"]) > 0 else int(r["pointer"]) for r in recs}
        start += len(recs)
    return out


def cdm_item_url(pointer):
    return f"{CDM}dmGetItemInfo/{COLL}/{pointer}/json"


def cdm_pdf_url(pointer):
    return f"https://cdm17027.contentdm.oclc.org/digital/api/collection/{COLL}/id/{pointer}/download"


def parse_cdm_item(raw):
    """dmGetItemInfo JSON -> full text ('' when the item has no transcript, e.g. compound objects)."""
    return text_of(json.loads(raw).get("transc"))


# ---------- SharePoint (ERB website tables) ----------

def soap(method, body_xml):
    env = ('<?xml version="1.0" encoding="utf-8"?><soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
           f'<soap:Body><{method} xmlns="{SOAP_NS}">{body_xml}</{method}></soap:Body></soap:Envelope>')
    return fetch(f"{SP_WEB}/_vti_bin/Lists.asmx", data=env.encode("utf-8"),
                 headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{SOAP_NS}{method}"'})


def parse_views(raw):
    """GetViewCollection response -> {display name: view GUID}."""
    root = ET.fromstring(raw)
    return {v.get("DisplayName"): v.get("Name") for v in root.iter(f"{{{SOAP_NS}}}View")}


def clean_value(v):
    """SharePoint lookup/multi values look like '12;#Employer' or ';#A;#B;#'. Keep the text parts."""
    v = unescape(v or "")
    if ";#" not in v:
        return v.strip()
    parts = [p for p in v.split(";#") if p and not p.isdigit()]
    return "; ".join(p.strip() for p in parts)


def parse_rows(raw):
    """GetListItems response -> (rows as {field: value} without the ows_ prefix, next-page token)."""
    root = ET.fromstring(raw)
    rows = [{k[4:]: clean_value(v) for k, v in z.attrib.items() if k.startswith("ows_")}
            for z in root.iter(f"{{{ROW_NS}}}row")]
    nxt = next((d.get("ListItemCollectionPositionNext") for d in root.iter("{urn:schemas-microsoft-com:rowset}data")), None)
    return rows, nxt


def sp_view_rows(view_name):
    guid = parse_views(soap("GetViewCollection", f"<listName>{SP_LIST}</listName>"))[view_name]
    rows, pos = [], None
    while True:
        opts = f'<queryOptions><QueryOptions><Paging ListItemCollectionPositionNext="{pos}" /></QueryOptions></queryOptions>' if pos else ""
        page, pos = parse_rows(soap("GetListItems", f"<listName>{SP_LIST}</listName><viewName>{guid}</viewName>"
                                                     f"<rowLimit>5000</rowLimit>{opts}"))
        rows += page
        if not pos:
            return rows


def file_url(row):
    """Absolute URL of the PDF behind a library row (FileRef is 'erb/Documents/x.pdf')."""
    ref = row.get("FileRef", "")
    return "https://www.oregon.gov/" + ref.lstrip("/") if ref else ""


# ---------- Pilot selection ----------

SCOPE_PHRASES = ["permissive subject", "mandatory subject", "prohibited subject"]
SCHOOL = re.compile(r"college|school", re.I)


def pilot_orders(index, scope_hits, since="1992"):
    """Community college orders (all years), declaratory rulings (all years), and
    scope-of-bargaining hits since 1992. Returns {pointer: reason}."""
    out = {}
    for r in index:
        p = int(r["pointer"])
        if "community college" in r["name"].lower():
            out[p] = "community college"
        elif "declaratory" in r["type"].lower():
            out[p] = "declaratory ruling"
        elif p in scope_hits and r["date"] >= since:
            out[p] = "scope of bargaining"
    return out


def pilot_awards(rows, employer_field):
    """Awards whose employer is a college or school."""
    return [r for r in rows if SCHOOL.search(r.get(employer_field, ""))]
