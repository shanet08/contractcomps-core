"""Settlement watch: check every public contract URL in manifest.csv, and every college contract page listed in
watch_pages.csv (columns: college, page_url), for new or changed PDFs. Run it on a computer that can reach the
college websites (weekly is plenty), then open Contracts and settlements in the app to see alerts.

Usage:  python watch_contracts.py
Saves CC_DATA/contract_watch.csv (URL, SHA-256, dates). Downloads are hashed and dropped, not kept: run
collect.py to fetch a new contract into the library. Nothing is sent anywhere."""
import csv, os, urllib.request

from collect import UA
from contractcomps import tracker


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def main():
    manifest = list(csv.DictReader(open("manifest.csv", encoding="utf-8")))
    pages = list(csv.DictReader(open("watch_pages.csv", encoding="utf-8"))) if os.path.exists("watch_pages.csv") else []
    state, events = tracker.watch(manifest, pages, fetch, tracker.load_state())
    tracker.save_state(state)
    for e in events:
        print(f"{e['kind'].upper():12} {e['college']} {e['unit']} {e['url']} {e.get('note', '')}")
    print(f"{len(state)} PDFs watched; {sum(e['kind'] in ('new', 'changed') for e in events)} new or changed.")


if __name__ == "__main__":
    main()
