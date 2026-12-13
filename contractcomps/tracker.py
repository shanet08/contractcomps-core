"""Settlement tracker and per-contract status.

watch(): checks each public contract URL (manifest.csv) and each college contract page (watch_pages.csv: college,
page_url) for new or changed PDFs, by SHA-256. State lives in CC_DATA/contract_watch.csv. A new or changed PDF is
only a flag ("found, not yet extracted or checked"): no figure from it is shown until it has been extracted and
verified like any other contract.
status_rows(): one line per contract: where it is in the pipeline, its term, and its checked wage outcome."""
import csv, datetime, hashlib, re
from html.parser import HTMLParser
from urllib.parse import urljoin

from .instance import data_dir

FIELDS = ["url", "college", "unit", "source", "sha256", "bytes", "first_seen", "last_changed", "last_checked", "error"]


def _path():
    return data_dir() / "contract_watch.csv"


def load_state():
    if not _path().exists():
        return {}
    return {r["url"]: r for r in csv.DictReader(open(_path(), encoding="utf-8"))}


def save_state(state):
    with open(_path(), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(state.values())


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href") or ""
        if tag == "a" and re.search(r"\.pdf($|[?#])", href, re.I):
            self.hrefs.append(href)


def pdf_links(html, base):
    p = _Links()
    p.feed(html)
    return sorted({urljoin(base, h) for h in p.hrefs})


def watch(manifest, pages, fetch, state, today=None):
    """manifest: [{college, unit, url}]; pages: [{college, page_url}]; fetch(url) -> bytes (raises on failure).
    Returns (state, events). Event kinds: new, changed, unreachable."""
    today = today or datetime.date.today().isoformat()
    targets = [(m["url"], m["college"], m["unit"], "manifest") for m in manifest]
    events = []
    for p in pages:
        try:
            html = fetch(p["page_url"]).decode("utf-8", "replace")
        except Exception as e:
            events.append({"kind": "unreachable", "college": p["college"], "unit": "", "url": p["page_url"],
                           "note": type(e).__name__})
            continue
        known = {t[0] for t in targets}
        targets += [(u, p["college"], "", "page") for u in pdf_links(html, p["page_url"]) if u not in known]
    for url, college, unit, source in targets:
        old = state.get(url)
        try:
            data = fetch(url)
            if not data.startswith(b"%PDF"):
                raise ValueError("not a PDF")
        except Exception as e:
            if old:
                old.update(last_checked=today, error=type(e).__name__)
            events.append({"kind": "unreachable", "college": college, "unit": unit, "url": url, "note": type(e).__name__})
            continue
        sha = hashlib.sha256(data).hexdigest()
        if not old:
            state[url] = {"url": url, "college": college, "unit": unit, "source": source, "sha256": sha,
                          "bytes": len(data), "first_seen": today, "last_changed": today, "last_checked": today, "error": ""}
            events.append({"kind": "new", "college": college, "unit": unit, "url": url})
        else:
            if old["sha256"] != sha:
                old.update(sha256=sha, bytes=len(data), last_changed=today)
                events.append({"kind": "changed", "college": college, "unit": old.get("unit") or unit, "url": url})
            old.update(last_checked=today, error="")
    return state, events


def alerts(state, since, colleges=None):
    """Watch entries new or changed after `since` (ISO date or ''), for the given colleges (None = all)."""
    return [s for s in state.values() if s["last_changed"] > (since or "")
            and (colleges is None or s["college"] in colleges)]


def term(text):
    """(start year, end year) from a name like 'Faculty (LCCEA) 2025-2029', else None."""
    years = [int(y) for y in re.findall(r"(?<!\d)(20\d\d)(?!\d)", text or "")]
    return (years[-2], years[-1]) if len(years) >= 2 and years[-2] < years[-1] else None


def expiry(end_year, today=None, months=12):
    """'expired', 'soon' (ends within `months`) or ''. Oregon college contracts run July-June, so a contract
    ending in end_year ends June 30 of that year."""
    today = today or datetime.date.today()
    end = datetime.date(end_year, 6, 30)
    return "expired" if end < today else "soon" if (end - today).days <= months * 30.5 else ""
