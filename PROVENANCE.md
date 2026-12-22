# Provenance

Where every file in this repository comes from. The core holds **public-source material only**: published
collective bargaining agreements, salary schedules and benefit rate sheets that their owners post publicly,
public board items, Oregon ERB records, and code with no private employer or union content.

History: this repository was started on December 12, 2026 with fresh history. It was seeded file by file from
the earlier `shanet08/contractcomps` repository at commit `ccd5668`, keeping only files that the clean-room
audit ("ContractComps clean-room audit and rebuild plan", Dec 12 2026) tagged as public-source. Files and lines that
came from or were tuned on a private employer source (a bargaining cost workbook, a bargaining tracker, team
markups, employer payroll knowledge) were left out or rewritten from the public-only specs in that audit.
`tests/test_provenance.py` fails the build if a private-source marker or an unrecorded Google Drive link appears,
or if a file is missing from this table.

Tags: **public** = from a public source or generic code; **rewritten** = written fresh on Dec 12 2026 from the
audit's public-only spec, not copied from the earlier code.

| Path | Tag | Source and notes |
|---|---|---|
| `README.md` | public | Setup and repository rules |
| `PROVENANCE.md` | public | This file |
| `.gitignore` | public | Keeps PDFs, Office files, census files and local outputs out of git |
| `requirements.txt` | public | Python packages |
| `docs/ROADMAP.md` | public | Roadmap for Oregon community colleges |
| `collect.py` | public | Downloads public contract PDFs listed in manifest.csv |
| `run_extract.py`, `reverify.py`, `try_quote.py` | public | Extraction runs and checks on public contracts |
| `step_schedules_v2.py` | public | Step % from salary schedules printed in public contracts |
| `phase0.py`, `phase3.py`, `phase6.py` | public | Known-answer checks on public contracts (articles, workload terms, wage increases) |
| `phase4.py` | public | Counter-option drafter runner; LCC-specific wording removed |
| `erb_index.py` | public | Index of Oregon ERB orders and arbitration awards (public records) |
| `data/erb/` | public | Index of the ERB's public orders and awards tables (oregon.gov/erb, /erb/Documents library); texts stay local in erb_text/ |
| `exhibit.py` | public | Word/Excel exhibit export; cost-out input documented generically |
| `app.py` | public | Web app. Removed: LCC defaults (LCCEA preselect, Lane CC fallback, real proposal name placeholder), the per-1% cost figures from a private workbook, the reviewer's years-to-top figures, LCC wording. Years-to-top overrides were re-derived Dec 13 2026 from each public contract's own step rule, with PDF pages. Home college, side, pay schedules and rate sheet are settings (CC_HOME, CC_SIDE, CC_PAY_SCHEDULES, CC_RATE_SHEET) |
| `analyzer.py` | rewritten | Report pipeline kept; history and cost-out now use `contractcomps/history.py` and `contractcomps/costout.py`; risk side from CC_SIDE |
| `contractcomps/history.py` | rewritten | Article history from document names (date, party, kind); party words configurable. Replaces a module built on a private bargaining tracker's columns |
| `contractcomps/costout.py` | rewritten | Plain line-item cost-out (Item, Type, Cost, FTE, Reference, Notes, Previous cost). Replaces a reader built on a private cost workbook's layout |
| `contractcomps/drafting.py` | public | Verbatim-quote drafting; side is a setting (was fixed to management) |
| `contractcomps/risk.py` | public | Starter rules (general labor-relations practice), plus employer-side rules written Dec 12 2026 from Oregon PECBA (ORS 243.650, 243.698, 243.746) and comparator contracts in this corpus; each carries its basis. The earlier repo's employer-side rules were not reused |
| `contractcomps/census.py` | public | In-memory census loader; unit rules and rate-sheet names are user input or match the published rate-sheet format |
| `contractcomps/costing.py` | public | Roster costing engine (generic); its earlier check against a private workbook was dropped, public fixtures remain |
| `contractcomps/redline.py` | public | Word-level redline and markup reader (generic). Re-checked Dec 12 2026 on two public versions of the COCC Faculty Forum contract (tests/test_redline.py); PDF split-word artifacts no longer count as changes. Dec 13 2026: also reads colour/underline additions and Word tracked changes; checked on a public SCFT proposal to State Center CCD (scccd.edu) |
| `contractcomps/__init__.py`, `contractcomps/articles.py`, `contractcomps/erb.py`, `contractcomps/exhibit.py`, `contractcomps/extract.py`, `contractcomps/llm.py`, `contractcomps/pdftext.py`, `contractcomps/proposal.py`, `contractcomps/raises.py`, `contractcomps/refemp.py`, `contractcomps/reviews.py`, `contractcomps/taxonomy.py`, `contractcomps/verify.py`, `contractcomps/workload.py` | public | Extraction engine and readers of public contracts and records |
| `manifest.csv` | public | Public contract URLs |
| `extractions.csv`, `extractions.json` | public | Facts quoted from public contracts, with PDF and printed pages |
| `reviews.csv` | public | Review decisions on quotes from public contracts |
| `data/step_schedules_v2.csv` | public | From public contracts |
| `data/paid_time_off.csv` | public | Paid holidays, vacation, personal and closure days and standard hours, page-checked Dec 13 2026 from the public contracts (PDF pages and key phrases per row) |
| `data/cc_wage_increases_2026-12-05.csv` | public | Wage clauses of public contracts; PCC rows from public board items 26-069/26-070 |
| `data/corrections.csv`, `reviews_claude.csv`, `data/schedule_fixes.csv` | public | Reviewed fixes to readings of public contracts. Dec 13 2026: the benefit and contract-topic records (Dec 9 run on public contracts, formerly data/benefits_extractions_2026-12-09.csv) moved into extractions.json/.csv, and Claude's review calls to reviews_claude.csv, where the app and run_extract.py read them |
| `data/lane_payroll_schedules_2026-27.csv`, `data/lane_insurance_rates_2026-27.csv`, `data/premiums.csv` | public | Lane CC published 2026-27 salary schedules and benefit rate sheets (inside.lanecc.edu, open without sign-in, confirmed Dec 12 2026) |
| `data/employer_costs.csv` | public | Payroll tax and paid leave rates, who pays and whether a community college owes each, read Dec 22 2026 from official pages (SSA, IRS, Oregon Employment Department, Revenue and DCBS, City of Eugene, Wilsonville and Canby); source URL on each row |
| `data/step_schedules_extra.csv`, `data/supplements.csv` | public | Published schedules and rate sheets of Lane, PCC, COCC, Columbia Gorge, Mt. Hood and Rogue, each row with its source URL. Dec 13 2026: Rogue classified 2026-27 pay ranges (entry and maximum only, flagged "range only"); SWOCC classified 2026-27 annual lines from its public contract (Appendix A, PDF p. 40, hourly x 2,080 per Art. 8.1). Dec 13 2026: supplements rows carry a plan_year (benefit plan year of the published or contract figure, read from the source) |
| `tests/` | public | Made-up text and numbers, or public contract data. Fixtures that copied a private workbook or real proposal names were replaced with invented values |
| `raises_by_fy.csv` | public | Generated by phase6.py from public data (gitignored) |
| `Dockerfile`, `.dockerignore` | public | Container for one college's copy (ported Dec 12 2026 from the earlier repo's PR #5) |
| `contractcomps/instance.py` | public | Admin settings: AI provider, encrypted key, monthly cap, usage log (PR #5) |
| `contractcomps/users.py`, `tests/test_users.py` | public | Named sign-ins (salted scrypt hashes in CC_DATA/users.json) and reviewer roles for in-app confirm/reject (generic code, written Dec 19 2026) |
| `contractcomps/library.py` | public | Shared public contract library: intake, review against the public copy, releases (PR #5) |
| `docs/COLLEGE_SETUP.md` | public | Hosting and setup guide for a college's copy (PR #5) |
| `contractcomps/peers.py`, `contractcomps/tracker.py`, `contractcomps/search.py`, `watch_contracts.py` | public | Saved peer groups, settlement watch and per-contract status, full-text search and page-cited Q&A (generic code, written Dec 13 2026 from the public competitor scan; reads public contracts only) |
| `tests/test_competitor_features.py` | public | Made-up pages and inputs, plus public contract data |
