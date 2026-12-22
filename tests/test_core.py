from contractcomps.verify import verify, normalize
from contractcomps.llm import StubLLM
from contractcomps.extract import extract_checked
from contractcomps.taxonomy import BY_KEY
from contractcomps.proposal import compare
from contractcomps.risk import scan
import json

PAGES = [
    {"pdf_page": 1, "printed_page": 1, "text": "ARTICLE 1 Recognition."},
    {"pdf_page": 13, "printed_page": 12, "text": "ARTICLE 8 - WAGES\nFor the period beginning July 1, 2026 the wages on the pay table will be adjusted up by three percent (3.00%) over the previous year.\n12"},
    {"pdf_page": 14, "printed_page": 13, "text": "Step Increase: employees shall receive one (1) step, representing a 2.5% increase to base wage."},
]
Q = "the wages on the pay table will be adjusted up by three percent (3.00%) over the previous year"


def resp(page, quote, amount):
    return json.dumps({"found": True, "pdf_page": page, "quote": quote,
                       "fields": {"amount": amount, "amount_type": "percent"}})


def test_verified_when_quote_on_page():
    assert verify(PAGES, 13, Q, "3.00")["status"] == "verified"


def test_wrong_page_is_caught():
    r = verify(PAGES, 14, Q)           # the first-pass error type: right text, wrong page
    assert r["status"] == "wrong_page" and r["found_on"] == 13


def test_invented_number_is_caught():
    assert verify(PAGES, 13, Q, "3.5")["status"] == "number_mismatch"


def test_fabricated_quote_rejected():
    assert verify(PAGES, 13, "wages will increase four percent each year of the term")["status"] == "not_found"


def test_extract_two_runs_agree():
    a = StubLLM([resp(13, Q, "3.00")]); b = StubLLM([resp(13, Q, "3.00")])
    r = extract_checked(PAGES, BY_KEY["wage_increase"], a, b)[0]
    assert r["status"] == "verified" and r["review"] == "ok" and r["printed_page"] == 12


def test_disagreement_goes_to_review():
    a = StubLLM([resp(13, Q, "3.00")]); b = StubLLM([resp(14, "one (1) step, representing a 2.5% increase", "2.5")])
    assert extract_checked(PAGES, BY_KEY["wage_increase"], a, b)[0]["review"] == "needs_review"


def test_risk_flags_by_side():
    t = "The College may contract out unit work without notice. Wages adjust by CPI increase each July."
    keys = {f["rule"] for f in scan(t, "union")}
    assert "contracting_out_unrestricted" in keys and "automatic_cola_cpi" not in keys
    assert "automatic_cola_cpi" in {f["rule"] for f in scan(t, "management")}


def test_proposal_compare_uses_only_verified():
    prop = "ARTICLE 8 WAGES\nEffective July 1, 2026 wages will increase 4.0% over the previous year."
    comps = [{"employer": "SWOCC classified", "clause": "wage_increase", "quote": Q, "pdf_page": 13,
              "source_url": "https://example.org/x.pdf", "verified": True},
             {"employer": "Unverified College", "clause": "wage_increase", "quote": "5%", "pdf_page": 1, "verified": False}]
    rows = compare(prop, comps)
    assert len(rows[0]["comparables"]) == 1 and rows[0]["comparables"][0]["vs_proposal"] == 1.0


def test_printed_page_from_footer_position(tmp_path):
    import pytest
    canvas = pytest.importorskip("reportlab.pdfgen.canvas")
    from contractcomps.pdftext import read_pages
    f = tmp_path / "t.pdf"
    c = canvas.Canvas(str(f))
    for i in range(1, 6):
        c.drawString(72, 700, f"Body text of pdf page {i}")
        if i > 1:
            c.drawString(300, 40, str(i - 1))      # footer drawn as separate text
        c.showPage()
    c.save()
    got = [(p["pdf_page"], p["printed_page"]) for p in read_pages(str(f))]
    assert got == [(1, None), (2, 1), (3, 2), (4, 3), (5, 4)]


def test_ligature_damage_tolerated():
    pages = [{"pdf_page": 36, "printed_page": 35,
              "text": "Management shall pay employees retroac\ufffdvely for negotiated Cost of Living adjustments, any applicable s\ufffdp increases."}]
    assert verify(pages, 36, "pay employees retroactively for negotiated Cost of Living adjustments")["status"] == "verified"
    assert verify(pages, 36, "pay employees retroactively for negotiated Cost of Living adjustments, any applicable fixed increases")["status"] == "not_found"


def test_footer_formats_and_conflict():
    from contractcomps.pdftext import FOOTER, fill_printed_gaps
    for t, n in [("12", 12), ("Page 36 of 65", 36), ("- 7 -", 7)]:
        assert FOOTER.fullmatch(t).group(1) == str(n)
    pages = [{"pdf_page": i, "printed_page": i, "text": ""} for i in range(1, 11)]
    pages[4]["printed_page"] = 16                     # stray number on pdf page 5
    out = fill_printed_gaps(pages)
    assert out[4]["printed_page"] == 16 and out[4]["printed_page_conflict"] and out[4]["printed_page_expected"] == 5


def test_find_all_flags_contents_page():
    from contractcomps.verify import find_all
    toc = "TABLE OF CONTENTS\n" + "\n".join(f"ARTICLE {i} ........ {i+2}" for i in range(1, 8)) + "\nAPPENDIX A - SALARY SCHEDULE ..... 58"
    pages = [{"pdf_page": 3, "printed_page": 2, "text": toc},
             {"pdf_page": 40, "printed_page": 38, "text": "The salary schedule in Appendix A applies to all faculty."}]
    hits = find_all(pages, "salary schedule")
    assert [(h["pdf_page"], h["toc"]) for h in hits] == [(3, True), (40, False)]


def test_line_numbered_prose_is_not_toc():
    from contractcomps.verify import looks_like_toc
    prose = "\n".join(f"The Employer shall pay the employee the full rate as stated {i}" for i in range(1, 30))
    assert looks_like_toc(prose, 30) is False


def test_keyword_survives_ligature_damage():
    from contractcomps.verify import count_keyword
    assert count_keyword("pay employees retroac\ufffdvely for", "retroactiv") == 1


def test_constant_footer_is_discarded():
    from contractcomps.pdftext import fill_printed_gaps
    pages = [{"pdf_page": i, "printed_page": 4, "text": ""} for i in range(1, 21)]
    out = fill_printed_gaps(pages)
    assert all(p["printed_page"] is None and p["printed_page_unreliable"] for p in out)


def test_page_numbers_at_the_top():
    from contractcomps.pdftext import fill_printed_gaps, numbers_at_top
    # PDF page 5 is printed page 1; the only number at a page bottom is a stray 5 on PDF page 17
    pages = [{"pdf_page": i, "printed_page": 5 if i == 17 else None, "text": f"{i - 4 if i > 4 else 'iv'}\nArticle"}
             for i in range(1, 35)]
    out = fill_printed_gaps(numbers_at_top([dict(p) for p in pages]))
    assert [out[i - 1]["printed_page"] for i in (4, 5, 17, 34)] == [None, 1, 13, 30]
    # with no numbers at the top, that one stray number must not number the whole contract
    out = fill_printed_gaps(numbers_at_top([dict(p, text="Article") for p in pages]))
    assert all(p["printed_page"] is None for p in out)


def test_toc_without_dot_leaders_detected():
    from contractcomps.verify import looks_like_toc
    toc = "\n".join(f"ARTICLE {i} - TOPIC NAME" for i in range(1, 15))
    assert looks_like_toc(toc, 3) is True
    assert looks_like_toc(toc, 40) is False


def test_loose_match_ignores_spacing_and_punctuation_only():
    from contractcomps.verify import verify
    pages = [{"pdf_page": 1, "printed_page": 1, "text": "shall receive a one- time payment of $1500\npayable by Nov 25"}]
    ok = verify(pages, 1, "shall receive a one-time payment of $1500, payable by Nov 25", "$1500")
    assert ok["status"] == "verified"
    bad = verify(pages, 1, "shall receive a one time payment of $1600 payable by Nov 25", "$1600")
    assert bad["status"] != "verified"


def test_printed_line_numbers_do_not_block_a_match():
    from contractcomps.verify import strip_line_numbers
    body = ["A. The salary schedule in Appendix A will be adjusted by the following percentage",
            "Cost of Living Adjustment (COLA) applied to Step 1 in each of the years listed", "below:", "",
            "2024-25 Academic Year: 3.25%", "2025-26 Academic Year: 3.25%", "2026-27 Academic Year: 3.25%",
            "In addition, to the COLA increase, the difference between each step in the",
            "salary schedule shall be $2,000.", "", "Faculty at the top step shall move one step.", "End."]
    text = "\n".join(f"{l} {i}" for i, l in enumerate(body, start=17))
    assert "3.25% 21" not in strip_line_numbers(text)
    pages = [{"pdf_page": 18, "printed_page": 17, "text": text}]
    q = ("applied to Step 1 in each of the years listed below: 2024-25 Academic Year: 3.25% "
         "2025-26 Academic Year: 3.25%")
    assert verify(pages, 18, q, "3.25%")["status"] == "verified"
    # a page whose lines just happen to end in numbers is left alone
    prose = "Pay rises by 3\nThe step is 7\nNothing else."
    assert strip_line_numbers(prose) == prose


def test_one_unrecognised_line_number_does_not_stop_stripping():
    """SWOCC Faculty p63: line 20 ends 'peer-20'; a number after a hyphen is not taken
    as a line number, which used to break the count so no line on the page was stripped."""
    from contractcomps.verify import strip_line_numbers
    body = [f"Filler line number {w} of the appendix" for w in
            ("one two three four five six seven eight nine ten eleven twelve "
             "thirteen fourteen fifteen sixteen seventeen eighteen nineteen").split()]
    body += ["teach. Development of online courses will only be compensated once the course has been peer-",
             "reviewed using a Quality Matters rubric and any necessary revisions have been completed.",
             "", "Faculty will be compensated for program development for programs that are requested by",
             "administration for development or that faculty request approval for from administration."]
    text = "\n".join(f"{l}{'' if l.endswith('-') else ' '}{i}" for i, l in enumerate(body, start=1))
    assert "peer-20\n" in text
    out = strip_line_numbers(text)
    assert "requested by 23" not in out and "administration. 24" not in out
    pages = [{"pdf_page": 63, "printed_page": 62, "text": text}]
    q = ("Faculty will be compensated for program development for programs that are requested by "
         "administration for development or that faculty request approval for from administration.")
    assert verify(pages, 63, q)["status"] == "verified"
    # a few lines that happen to end in numbers two apart are still left alone
    prose = "Pay rises by 3\nThe step is 5\nNothing else."
    assert strip_line_numbers(prose) == prose


def test_quote_across_a_page_break():
    pages = [{"pdf_page": 12, "printed_page": 8, "text": "7.1 (a) In the first year of this Agreement (2023-24) all cells will\n8"},
             {"pdf_page": 13, "printed_page": 9, "text": "9\nincrease by $6,700.00. In the second year all cells will increase by $2,500.00."}]
    q = "In the first year of this Agreement (2023-24) all cells will increase by $6,700.00."
    r = verify(pages, 13, q, "$6,700.00")          # model cited the page where it finishes
    assert r["status"] == "verified" and r["found_on"] == 12 and r["spans_to"] == 13
    assert verify(pages, 13, q.replace("6,700", "6,900"), "$6,900")["status"] == "not_found"


def test_quote_with_marked_gap_checks_each_part_and_goes_to_review():
    pages = [{"pdf_page": 42, "printed_page": 42, "text":
              "COLA: 4.5% increase in year 1. 3.5% increase in year 2. Longevity: 3% every year at top step. "
              "Faculty COLA: 3.5% increase in year 1. 3.0% increase in year 2."}]
    q = "COLA: 4.5% increase in year 1. 3.5% increase in year 2. ... Faculty COLA: 3.5% increase in year 1."
    r = verify(pages, 42, q, "4.5% 3.5%")
    assert r["status"] == "verified" and r["gaps"]
    joined = "COLA: 4.5% increase in year 1. 3.5% increase in year 2. Faculty COLA: 3.5% increase in year 1."
    assert verify(pages, 42, joined)["status"] == "not_found"      # unmarked splice is still rejected
    swapped = "Faculty COLA: 3.5% increase in year 1. ... COLA: 4.5% increase in year 1. 3.5% increase in year 2."
    assert verify(pages, 42, swapped)["status"] == "not_found"     # parts must be in page order
    a = StubLLM([resp(42, q, "4.5")]); b = StubLLM([resp(42, q, "4.5")])
    assert extract_checked(pages, BY_KEY["wage_increase"], a, b)[0]["review"] == "needs_review"


def test_quote_not_on_page_is_review_not_not_found():
    a = StubLLM([resp(13, "wages will increase four percent each year of the term", "4")])
    b = StubLLM([resp(13, "wages will increase four percent each year of the term", "4")])
    r = extract_checked(PAGES, BY_KEY["wage_increase"], a, b)[0]
    assert r["status"] == "unverified" and r["review"] == "needs_review" and r["model_page"] == 13


def test_review_decision_is_tied_to_the_quote(tmp_path):
    from contractcomps import reviews
    rec = {"quote": "the wages will be adjusted up by three percent (3.00%)", "review": "needs_review"}
    p = tmp_path / "reviews.csv"
    p.write_text("file,clause,decision,quote_fp,pdf_page,reviewer,date,note\n"
                 f"a.pdf,wage_increase,accept,{reviews.fingerprint(rec['quote'])},13,Shane,2026-12-05,ok\n")
    rv = reviews.load(str(p))
    assert reviews.final_status("a.pdf|wage_increase", rec, rv) == "accepted"
    changed = dict(rec, quote="the wages will be adjusted up by four percent (4.00%)")
    assert reviews.final_status("a.pdf|wage_increase", changed, rv) == "needs_review"   # new quote: decide again


def test_rejected_passage_cannot_come_back(tmp_path):
    from contractcomps import reviews
    old = "If the request is approved, the faculty member will receive a one (1)-time $600 stipend for course development."
    p = tmp_path / "reviews.csv"
    p.write_text("file,clause,decision,quote_fp,pdf_page,reviewer,date,note,quote\n"
                 f'a.pdf,one_time_payment,reject,{reviews.fingerprint(old)},21,Shane,2026-12-05,stipend not bonus,"{old}"\n')
    rv = reviews.load(str(p))
    shorter = {"quote": "the faculty member will receive a one (1)-time $600 stipend", "review": "ok"}
    assert reviews.final_status("a.pdf|one_time_payment", shorter, rv) == "rejected"
    other = {"quote": "All employees receive a $1,500 ratification bonus.", "review": "ok"}
    assert reviews.final_status("a.pdf|one_time_payment", other, rv) == "ok"
    assert "stipend not bonus" in __import__("contractcomps.extract", fromlist=["x"]).build_prompt(
        BY_KEY["one_time_payment"], [], reviews.rejected("a.pdf|one_time_payment", rv))


# ---- one record per employee group ----
GROUP_PAGES = [{"pdf_page": 110, "printed_page": 108, "text":
    "APPENDIX A. Faculty salaries shall be set by the comparator formula in Appendix A, "
    "adjusted by 2.5% each July 1. "
    "PROFESSIONAL EMPLOYEES. The salary schedule for Professional employees shall be increased by "
    "CPI-U x 1.015 each July 1, not less than 2% nor more than 5%."}]
QF = "Faculty salaries shall be set by the comparator formula in Appendix A, adjusted by 2.5% each July 1."
QP = ("The salary schedule for Professional employees shall be increased by CPI-U x 1.015 each July 1, "
      "not less than 2% nor more than 5%.")


def two_groups(include_professional=True, prof_name="Professional employees"):
    items = [{"group": "Faculty", "pdf_page": 110, "quote": QF, "fields": {"amount": "2.5%"}}]
    if include_professional:
        items.append({"group": prof_name, "pdf_page": 110, "quote": QP, "fields": {"amount": "1.015"}})
    return json.dumps({"found": True, "items": items})


def test_two_groups_both_runs_agree():
    a = StubLLM([two_groups()]); b = StubLLM([two_groups(prof_name="Professional")])
    recs = extract_checked(GROUP_PAGES, BY_KEY["wage_increase"], a, b)
    assert sorted((r["group"], r["status"], r["review"]) for r in recs) == [
        ("faculty", "verified", "ok"), ("professional", "verified", "ok")]


def test_group_missing_in_second_run_goes_to_review():
    a = StubLLM([two_groups()]); b = StubLLM([two_groups(include_professional=False)])
    by = {r["group"]: r for r in extract_checked(GROUP_PAGES, BY_KEY["wage_increase"], a, b)}
    assert by["faculty"]["review"] == "ok"
    assert by["professional"]["review"] == "needs_review" and by["professional"]["second_run_status"] == "missing"
    a = StubLLM([two_groups(include_professional=False)]); b = StubLLM([two_groups()])
    by = {r["group"]: r for r in extract_checked(GROUP_PAGES, BY_KEY["wage_increase"], a, b)}
    assert by["professional"]["review"] == "needs_review"          # only in the second run


def test_gap_quote_starting_on_the_page_before():
    pages = [{"pdf_page": 18, "printed_page": 5, "text": "Each step remains a 4% increase to the previous for credit faculty.\n2. Initial placement rules."},
             {"pdf_page": 19, "printed_page": 6, "text": "3. Step progression\nEmployees shall receive a step increase at the end of every 30 ILCs."},
             {"pdf_page": 20, "printed_page": 7, "text": "Unrelated text."}]
    q = ("Each step remains a 4% increase to the previous for credit faculty. ... "
         "Employees shall receive a step increase at the end of every 30 ILCs.")
    r = verify(pages, 19, q, "4%")                       # model cites the second page
    assert r["status"] == "verified" and r["found_on"] == 18 and r["spans_to"] == 19 and r["gaps"]
    assert verify(pages, 18, q)["found_on"] == 18          # citing the first page also works
    swapped = ("Employees shall receive a step increase at the end of every 30 ILCs. ... "
               "Each step remains a 4% increase to the previous for credit faculty.")
    assert verify(pages, 19, swapped)["status"] == "not_found"   # order still enforced
    # gaps still send the record to review
    recs = extract_checked(pages, BY_KEY["step_schedule"],
                           StubLLM([json.dumps({"found": True, "pdf_page": 19, "quote": q, "fields": {"approx_pct_per_step": "4%"}})]),
                           StubLLM([json.dumps({"found": True, "pdf_page": 19, "quote": q, "fields": {"approx_pct_per_step": "4%"}})]))
    assert recs[0]["review"] == "needs_review" and recs[0]["pdf_page"] == 18


def one_item(group, quote, amount):
    return json.dumps({"found": True, "items": [
        {"group": group, "pdf_page": 110, "quote": quote, "fields": {"amount": amount}}]})


def test_relabeled_group_with_same_quote_pairs_ok_with_note():
    a = StubLLM([one_item("all", QP, "1.015")])
    b = StubLLM([one_item("Professional employees", QP + " ", "1.015")])
    recs = extract_checked(GROUP_PAGES, BY_KEY["wage_increase"], a, b)
    assert len(recs) == 1
    r = recs[0]
    assert r["group"] == "all" and r["review"] == "ok"            # first run's label kept
    assert "second run labeled this group 'professional'" in r["problems"]


def test_relabeled_group_with_different_values_needs_review():
    # second run quotes only part of the passage (one quote contains the other), so the
    # numbers differ: paired by quote, but not agreed
    short = "The salary schedule for Professional employees shall be increased by CPI-U x 1.015 each July 1"
    a = StubLLM([one_item("all", QP, "2% 5%")])
    b = StubLLM([one_item("Professional", short, "1.015")])
    recs = extract_checked(GROUP_PAGES, BY_KEY["wage_increase"], a, b)
    assert len(recs) == 1
    assert recs[0]["review"] == "needs_review"
    assert "second run labeled this group 'professional'" in recs[0]["problems"]


def test_leftover_with_different_quote_stays_unpaired():
    a = StubLLM([one_item("all", QP, "1.015")])
    b = StubLLM([one_item("Faculty", QF, "2.5%")])
    by = {r["group"]: r for r in extract_checked(GROUP_PAGES, BY_KEY["wage_increase"], a, b)}
    assert by["all"]["review"] == "needs_review" and by["all"]["second_run_status"] == "missing"
    assert by["faculty"]["review"] == "needs_review" and by["faculty"]["second_run_status"] == "only_in_second_run"
    assert not any("labeled this group" in p for r in by.values() for p in r["problems"])


def test_group_numbers_still_checked_against_quote():
    bad = json.dumps({"found": True, "items": [
        {"group": "Faculty", "pdf_page": 110, "quote": QF, "fields": {"amount": "3.5%"}}]})
    recs = extract_checked(GROUP_PAGES, BY_KEY["wage_increase"], StubLLM([bad]), StubLLM([bad]))
    assert recs[0]["status"] == "number_mismatch" and recs[0]["review"] == "needs_review"


def test_old_single_item_shape_is_group_all():
    recs = extract_checked(PAGES, BY_KEY["wage_increase"], StubLLM([resp(13, Q, "3.00")]), StubLLM([resp(13, Q, "3.00")]))
    assert len(recs) == 1 and recs[0]["group"] == "all" and recs[0]["review"] == "ok"


def test_group_slug():
    from contractcomps.extract import group_slug
    assert group_slug("Professional Employees") == "professional"
    assert group_slug("Part-Time Faculty") == "part-time faculty"
    assert group_slug("the bargaining unit") == "all" and group_slug(None) == "all"
    assert group_slug("Librarians") == "librarian" and group_slug("Classified") == "classified"


def test_old_cache_key_loads_as_group_all(tmp_path):
    import run_extract
    p = tmp_path / "extractions.json"
    p.write_text(json.dumps({"a.pdf|wage_increase": {"clause": "wage_increase", "quote": Q, "review": "ok"},
                             "a.pdf|step_schedule|faculty": {"clause": "step_schedule", "group": "faculty"}}))
    c = run_extract.load_cache(str(p))
    assert set(c) == {"a.pdf|wage_increase|all", "a.pdf|step_schedule|faculty"}
    assert c["a.pdf|wage_increase|all"]["group"] == "all" and c["a.pdf|wage_increase|all"]["quote"] == Q


def test_review_decision_survives_group_key(tmp_path):
    from contractcomps import reviews
    import run_extract
    rec = {"quote": Q, "review": "needs_review", "group": "all"}
    p = tmp_path / "reviews.csv"
    p.write_text("file,clause,decision,quote_fp,pdf_page,reviewer,date,note,quote\n"
                 f'a.pdf,wage_increase,accept,{reviews.fingerprint(Q)},13,Shane,2026-12-05,ok,"{Q}"\n')
    rv = reviews.load(str(p))
    assert reviews.final_status("a.pdf|wage_increase|all", rec, rv) == "accepted"
    assert reviews.final_status("a.pdf|wage_increase|faculty", dict(rec, group="faculty"), rv) == "accepted"
    assert run_extract.needs_retry({"a.pdf|wage_increase|all": rec}, rv) is False
    # one bad group makes the whole pair re-run
    assert run_extract.needs_retry({"a.pdf|wage_increase|all": rec,
                                    "a.pdf|wage_increase|professional": {"quote": QP, "review": "needs_review"}}, rv)
    # adding the group column keeps every decision
    assert reviews.ensure_group_column(str(p)) is True
    rv2 = reviews.load(str(p))
    assert reviews.final_status("a.pdf|wage_increase|all", rec, rv2) == "accepted"
    assert rv2["a.pdf|wage_increase"][0]["group"] == ""


def test_unreadable_reply_is_review_not_not_found():
    cut = '{"found": true, "items": [{"group": "Faculty", "pdf_page": 110, "quote": "Faculty sal'
    recs = extract_checked(GROUP_PAGES, BY_KEY["wage_increase"], StubLLM([cut]), StubLLM([two_groups()]))
    assert all(r["review"] == "needs_review" for r in recs)
    assert any(r["status"] == "error" for r in recs)


def test_groups_hint_in_prompt():
    from contractcomps.extract import build_prompt
    p = build_prompt(BY_KEY["wage_increase"], GROUP_PAGES, (), ["faculty", "professional employees"])
    assert ("This contract has separate provisions for these employee groups; check each one and return an "
            "item for every group that has its own provision for this clause: faculty, professional employees.") in p
    auto = build_prompt(BY_KEY["wage_increase"], [{"pdf_page": 1, "text": "For Professional employees, the CPI-U applies."}])
    assert "Professional employees" in auto.split("Look only at this text")[0]
    assert "separate provisions" not in build_prompt(BY_KEY["wage_increase"], PAGES[:1])


def test_keyword_across_line_break():
    from contractcomps.extract import candidate_pages
    pages = [{"pdf_page": 16, "printed_page": 16, "text":
              "f. Faculty who achieve Associate Part-Time status will receive a one-time\npayment of $200."},
             {"pdf_page": 17, "printed_page": 17, "text": "Nothing relevant here."},
             {"pdf_page": 18, "printed_page": 18, "text": "a one-\ntime payment and a retro-\nactive raise"}]
    # order not checked: page 18 also scores on the 'retroactive' keyword (lump-sum rule)
    assert sorted(p["pdf_page"] for p in candidate_pages(pages, BY_KEY["one_time_payment"])) == [16, 18]
    assert [p["pdf_page"] for p in candidate_pages(pages, BY_KEY["retroactivity"])] == [18]
    steps = [{"pdf_page": 1, "text": "will advance to the next\nstep at the start of the fiscal year"},
             {"pdf_page": 2, "text": "Step 1 of the grievance is informal"}]
    assert [p["pdf_page"] for p in candidate_pages(steps, BY_KEY["step_schedule"])] == [1]


def test_group_scoped_rejection(tmp_path):
    from contractcomps import reviews
    from contractcomps.extract import build_prompt
    p92 = "Salary schedules ranges shall annually adjust by the Dec-Dec U.S. CPI-U."
    p = tmp_path / "reviews.csv"
    p.write_text("file,clause,decision,quote_fp,pdf_page,reviewer,date,note,quote,group\n"
                 f'r.pdf,wage_increase,reject,{reviews.fingerprint(p92)},92,Shane,2026-12-05,not faculty,"{p92}",faculty\n')
    rv = reviews.load(str(p))
    fac = {"quote": p92, "review": "ok", "group": "faculty"}
    pro = {"quote": p92, "review": "ok", "group": "professional"}
    assert reviews.final_status("r.pdf|wage_increase|faculty", fac, rv) == "rejected"
    assert reviews.final_status("r.pdf|wage_increase|professional", pro, rv) == "ok"
    part = {"quote": "shall annually adjust by the Dec-Dec U.S. CPI-U", "review": "ok"}   # overlap rule
    assert reviews.final_status("r.pdf|wage_increase|faculty", dict(part, group="faculty"), rv) == "rejected"
    assert reviews.final_status("r.pdf|wage_increase|professional", dict(part, group="professional"), rv) == "ok"
    # prompt notes: labelled with the group, and left out when only other groups are extracted
    notes = reviews.rejected("r.pdf|wage_increase", rv)
    assert notes == [(p92, "not faculty", "faculty")]
    assert "rejected this passage for the faculty group" in build_prompt(BY_KEY["wage_increase"], [], notes)
    assert reviews.rejected("r.pdf|wage_increase", rv, ["Faculty", "professional employees"]) == notes
    assert reviews.rejected("r.pdf|wage_increase", rv, ["professional employees"]) == []


def test_blank_group_rejection_blocks_every_group(tmp_path):
    from contractcomps import reviews
    p92 = "Salary schedules ranges shall annually adjust by the Dec-Dec U.S. CPI-U."
    p = tmp_path / "reviews.csv"
    p.write_text("file,clause,decision,quote_fp,pdf_page,reviewer,date,note,quote,group\n"
                 f'r.pdf,wage_increase,reject,{reviews.fingerprint(p92)},92,Shane,2026-12-05,no,"{p92}",\n')
    rv = reviews.load(str(p))
    for g in ("faculty", "professional", "all"):
        assert reviews.final_status(f"r.pdf|wage_increase|{g}", {"quote": p92, "review": "ok", "group": g}, rv) == "rejected"
    assert reviews.rejected("r.pdf|wage_increase", rv, ["professional employees"])[0][2] is None


def test_reopener_rules_in_prompt_and_two_reopeners_kept():
    from contractcomps.extract import SYSTEM, build_prompt, run_pair
    s = " ".join(SYSTEM.split())
    assert "including wages, insurance or benefits" in s
    assert "Article 14 Insurance only" in s
    assert "health-insurance reopener when asked for a wage reopener" not in s
    assert "Automatic-renewal clauses" in s and "severability" in s
    assert "additional_articles" in s and "timing" in s
    assert "every sentence that names the articles" in s
    assert "more than one reopener" in s
    assert BY_KEY["reopener"].fields == ("trigger", "timing", "deadline", "scope", "additional_articles")
    assert "Fields: trigger, timing, deadline, scope, additional_articles" in build_prompt(BY_KEY["reopener"], [])
    pages = [{"pdf_page": 23, "printed_page": 22, "text": "9.2 Either party may reopen Article 9 for wages in year 2.\n"
              "21.1 Article 21 may be reopened under ORS 243.698 if insurance is taxed."}]
    a = "Either party may reopen Article 9 for wages in year 2."
    b = "Article 21 may be reopened under ORS 243.698 if insurance is taxed."
    reply = json.dumps({"found": True, "items": [
        {"group": "all", "pdf_page": 23, "quote": a, "fields": {"scope": "Article 9"}},
        {"group": "all", "pdf_page": 23, "quote": b, "fields": {"scope": "Article 21 Insurance only"}}]})
    recs = run_pair(pages, BY_KEY["reopener"], StubLLM([reply, reply]))
    assert [r["group"] for r in recs] == ["all", "all #2"]
    assert all(r["review"] == "ok" for r in recs)


def test_numbered_group_decisions_match_their_own_record(tmp_path):
    from contractcomps import reviews
    from contractcomps.extract import group_slug, build_prompt
    assert group_slug("all #2") == "all #2" and group_slug("All #2") == "all #2"
    assert group_slug("Professional Employees #2") == "professional #2"
    assert group_slug("all") == "all" and group_slug("Professional Employees") == "professional"
    q = "Article 14.2 of the CBA will be re-opened under ORS 243.698."
    p = tmp_path / "reviews.csv"
    p.write_text("file,clause,decision,quote_fp,pdf_page,reviewer,date,note,quote,group\n"
                 f'c.pdf,reopener,accept,{reviews.fingerprint(q)},45,Shane,2026-12-05,ok,"{q}",all\n'
                 f'c.pdf,reopener,reject,{reviews.fingerprint(q)},45,Shane,2026-12-05,duplicate,"{q}",all #2\n')
    rv = reviews.load(str(p))
    rec = lambda g: {"quote": q, "review": "needs_review", "group": g}
    assert reviews.final_status("c.pdf|reopener|all", rec("all"), rv) == "accepted"
    assert reviews.final_status("c.pdf|reopener|all #2", rec("all #2"), rv) == "rejected"
    notes = reviews.rejected("c.pdf|reopener", rv)
    assert notes == [(q, "duplicate", "all #2")]
    assert "for the all #2 group" in build_prompt(BY_KEY["reopener"], [], notes)


def test_lump_sum_rule_capture_all_and_tag_each_type(tmp_path, monkeypatch):
    from contractcomps.extract import SYSTEM, build_prompt, run_pair
    from contractcomps.taxonomy import PAYMENT_TYPES, PAYMENT_TYPE_NOTES
    s = " ".join(SYSTEM.split())
    assert "top-step lump sum" not in s and "course development" not in s     # old exclusions gone
    assert "every lump-sum or one-time-type cash payment" in s
    assert "Recurring payments still count" in s and "step increases are not lump sums" in s
    c = BY_KEY["one_time_payment"]
    assert "payment_type" in c.fields and dict(c.choices)["payment_type"] == PAYMENT_TYPES
    for k in ("retroactive", "red-circle", "red circled", "lump-sum", "longevity", "in lieu"):
        assert k in c.keywords
    assert set(PAYMENT_TYPE_NOTES) == set(PAYMENT_TYPES)
    assert PAYMENT_TYPE_NOTES["retroactive"].startswith("Back pay for a period before the contract")
    assert "Allowed values for payment_type: ratification_signing," in build_prompt(c, [])
    assert "Allowed values" not in build_prompt(BY_KEY["wage_increase"], [])

    q1 = "Each member shall receive a one-time ratification bonus of $1,000."
    q2 = "Employees at the top step shall receive a lump sum of $500 in lieu of a step."
    q3 = "Faculty shall receive a stipend of $250 per term for program coordination."
    pages = [{"pdf_page": 9, "printed_page": 9, "text": " ".join([q1, q2, q3])}]
    it = lambda g, q, amt, t: {"group": g, "pdf_page": 9, "quote": q, "fields": {"amount": amt, "payment_type": t}}
    a = json.dumps({"found": True, "items": [it("all", q1, "$1,000", "ratification_signing"),
                                             it("all", q2, "$500", "top_step_or_red_circle"),
                                             it("all #3", q3, "$250", "stipend")]})
    # second run: same payments, different order and numbering, one with a bad type
    b = json.dumps({"found": True, "items": [it("all", q3, "$250", "stipend"),
                                             it("all #2", q1, "$1,000", "ratification_signing"),
                                             it("all #3", q2, "$500", "bonus")]})
    recs = run_pair(pages, c, StubLLM([a, b]))
    by = {r["quote"]: r for r in recs}
    assert [r["group"] for r in recs] == ["all", "all #2", "all #3"]
    assert by[q1]["review"] == "ok" and by[q1]["payment_type"] == "ratification_signing"
    assert not any("more than once" in p or "labeled this group" in p for p in by[q1]["problems"])
    assert by[q3]["review"] == "ok" and by[q3]["payment_type"] == "stipend"
    assert by[q2]["review"] == "needs_review"                               # runs disagree on the type
    assert "second run tagged this payment 'other'" in by[q2]["problems"]

    # reports carry the type and its note
    import run_extract
    monkeypatch.chdir(tmp_path)
    run_extract.write({f"x.pdf|one_time_payment|{r['group']}": r for r in recs})
    import csv as _csv
    rows = list(_csv.DictReader(open("extractions.csv", encoding="utf-8-sig")))
    assert rows[0]["payment_type"] == "ratification_signing"
    assert rows[0]["payment_type_note"] == PAYMENT_TYPE_NOTES["ratification_signing"]
    md = open("extractions.md", encoding="utf-8").read()
    assert "Payment type: stipend. " + PAYMENT_TYPE_NOTES["stipend"] in md


def test_batch_mode_sends_both_runs_and_keeps_the_two_run_check():
    from run_extract import run_batched

    class FakeBatch:
        def batch(self, prompts, batch_id=None, on_created=print):
            self.sent = prompts
            # pair 0: both runs agree; pair 1: runs disagree; pair 2: request failed (missing)
            return {"p0a": resp(13, Q, "3.00"), "p0b": resp(13, Q, "3.00"),
                    "p1a": resp(13, Q, "3.00"),
                    "p1b": resp(14, "one (1) step, representing a 2.5% increase", "2.5")}

    wage = BY_KEY["wage_increase"]
    fake = FakeBatch()
    out = run_batched([(PAGES, wage, (), ()), (PAGES, wage, (), ()), (PAGES, wage, (), ())], fake)
    assert sorted(fake.sent) == ["p0a", "p0b", "p1a", "p1b", "p2a", "p2b"]
    assert fake.sent["p0a"] == fake.sent["p0b"]              # two independent runs of one prompt
    assert out[0][0]["review"] == "ok"
    assert out[1][0]["review"] == "needs_review"
    assert out[2][0]["status"] == "error"                     # a failed request goes to a person


def test_anthropic_batch_collects_text_and_usage_and_skips_failures():
    from types import SimpleNamespace as N
    from contractcomps.llm import AnthropicLLM
    llm = AnthropicLLM.__new__(AnthropicLLM)
    llm.model, llm.max_tokens, llm.last_usage = "claude-sonnet-5-5", 10, (0, 0)
    status = iter(["in_progress", "ended"])
    msg = N(content=[N(type="text", text="hi")], usage=N(input_tokens=5, output_tokens=2))
    sent = {}
    llm.client = N(messages=N(batches=N(
        create=lambda requests: sent.setdefault("r", requests) and N(id="b1"),
        retrieve=lambda i: N(processing_status=next(status)),
        results=lambda i: [N(custom_id="x", result=N(type="succeeded", message=msg)),
                           N(custom_id="y", result=N(type="errored"))])))
    ids = []
    assert llm.batch({"x": ("s", "u"), "y": ("s", "u")}, poll=0, on_created=ids.append) == {"x": "hi"}
    assert ids == ["b1"] and llm.last_usage == (5, 2)
    assert sent["r"][0]["params"]["messages"] == [{"role": "user", "content": "u"}]
