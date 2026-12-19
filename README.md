# ContractComps (community college slice)

Python package. Run tests: `python -m pytest -q` (21 pass).

| Module | Job |
|---|---|
| taxonomy.py | The 14 clause types to extract for community colleges |
| pdftext.py | Page-aware PDF text (PDF page and printed page kept separate) |
| verify.py | Core rule: quote must be on the cited page (spacing, punctuation, printed line numbers and page breaks forgiven; words and numbers never); numbers must match |
| extract.py | Model extraction plus verification; two runs must agree or go to human review |
| proposal.py | Split an uploaded proposal into sections, map to clauses, line up against verified comparables |
| risk.py | Rule-based risk flags by side (union or management) with sample alternative language |
| llm.py | Model interface (Anthropic API or test stub) |

Not built yet: collector (download and change detection), OCR, review queue UI, ERB monitor, web app, database.
Risk flags and alternative language are starting points for a labor professional or counsel, not legal advice.

## Web app (MVP)

`app.py` is the comparator web app: clause tabs, classified/faculty toggle, comparator picker,
comparator averages and Word export. It reads `extractions.csv` (rebuild with
`python run_extract.py --report`, no model calls) and serves PDFs from `pdfs/` (not committed).

    pip install -r requirements.txt
    $env:CC_PASSWORD = "pick-a-password"
    python -m uvicorn app:app --host 127.0.0.1 --port 8000

On Windows, copy `start_contractcomps.example.cmd` to `start_contractcomps.cmd` and double-click it: it asks for the
app password and an optional admin password (hidden, never saved) and opens the browser. The admin password turns on
`/admin` (named logins, AI key, spending cap).

Other screens: **Peer groups** (`/peers`: name a comparator set once, pick it on any screen), **Negotiation brief**
(Word, one topic: rank, median, gap, trend, peer table with a page cite on every value, unchecked records apart),
**Contracts and settlements** (`/contracts`: term, checked raises, pipeline status, alerts when a peer posts a new or
changed contract; run `python watch_contracts.py` weekly on a computer that reaches the college sites, optionally with a
`watch_pages.csv` of college contract pages: `college,page_url`), **Search** (`/search`: every word on the page; a
question is answered from the matching pages and each quote is checked against its page; Oregon ERB orders and
arbitration awards are searched too once `python erb_index.py index` and `python erb_index.py fetch` have run: text only,
each hit links to the state's PDF), **Scenarios**
(`/scenarios`: saved costing inputs compared side by side on a loaded employee census).

## Repository rules

Public layer only: published contracts' extracted facts and the code that reads them.
No employer or union private files (proposals, cost-outs, rosters, trackers). PDFs stay local.
Every file's source is in PROVENANCE.md; tests/test_provenance.py fails the build on private-data markers.

