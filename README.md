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

## Repository rules

Public layer only: published contracts' extracted facts and the code that reads them.
No employer or union private files (proposals, cost-outs, rosters, trackers). PDFs stay local.
Every file's source is in PROVENANCE.md; tests/test_provenance.py fails the build on private-data markers.

