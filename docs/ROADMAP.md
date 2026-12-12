# Roadmap: community colleges first

## Stage A (done in this slice)
Verifier, extractor, proposal comparison, risk rules, 8 passing tests.

## Stage B: data (needs working PDF access and an API key)
1. Collector for the ~17 Oregon community colleges: every unit (classified, faculty, academic professional, part-time), current contract link, change detection.
2. Run extraction on all 14 clause types; hand-check the first 6 contracts to build the gold set; measure flag rate.
3. Review queue: show disputed records with the PDF page beside the value.

## Stage C: proposal features
1. Upload (.docx or PDF) a bargaining proposal or draft article; split and map to clauses.
2. Language comparison: side-by-side with the closest comparable clauses, similarity score, numbers that differ.
3. Risk scan by side; suggested alternative language drawn from comparables first, templates second.
4. Report export (.docx) with page links.

## Stage D: timeliness
ERB filings monitor, ratification checks, last-verified dates on every number.

## Open decisions for Shane
- Which side is the first customer: management (HR/labor relations) or union staff? Risk rules and wording differ.
- Where the project lives: a folder on your computer or a GitHub repo.
