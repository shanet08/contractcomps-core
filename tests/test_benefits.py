"""Benefits and contract-topic clause types (Dec 9 MVP)."""
import json
from contractcomps.llm import StubLLM
from contractcomps.extract import extract_checked
from contractcomps.taxonomy import BY_KEY

PAGES = [{"pdf_page": 30, "printed_page": 28, "text":
          "ARTICLE 20 - HOLIDAYS\nEmployees shall receive the following eleven (11) paid holidays. "
          "Each employee also receives two (2) personal days per fiscal year.\n"
          "ARTICLE 21 - GRIEVANCE\nA grievance is a claimed violation of this Agreement. "
          "The final step is final and binding arbitration."}]
HQ = "Employees shall receive the following eleven (11) paid holidays. Each employee also receives two (2) personal days per fiscal year."
GQ = "A grievance is a claimed violation of this Agreement. The final step is final and binding arbitration."


def reply(quote, fields):
    return json.dumps({"found": True, "items": [{"group": "all", "pdf_page": 30, "quote": quote, "fields": fields}]})


def test_day_counts_are_checked_against_the_quote():
    bad = reply(HQ, {"holiday_count": "11", "personal_days": "3"})      # 3 is not in the quote
    r = extract_checked(PAGES, BY_KEY["holidays"], StubLLM([bad]), StubLLM([bad]))[0]
    assert r["status"] == "number_mismatch" and r["review"] == "needs_review"
    good = reply(HQ, {"holiday_count": "11", "personal_days": "2"})
    r = extract_checked(PAGES, BY_KEY["holidays"], StubLLM([good]), StubLLM([good]))[0]
    assert r["status"] == "verified" and r["review"] == "ok"


def test_choice_fields_may_be_unstated_and_disagreement_goes_to_review():
    a = reply(GQ, {"definition": "contract_only", "binding_arbitration": "yes"})
    b = reply(GQ, {"definition": "contract_only", "binding_arbitration": "no"})
    r = extract_checked(PAGES, BY_KEY["grievance"], StubLLM([a]), StubLLM([b]))[0]
    assert r["review"] == "needs_review" and r["binding_arbitration"] == "yes" and any("binding_arbitration" in p for p in r["problems"])
    blank = reply(GQ, {"definition": "contract_only"})
    r = extract_checked(PAGES, BY_KEY["grievance"], StubLLM([blank]), StubLLM([blank]))[0]
    assert r["binding_arbitration"] == "" and not r["problems"]


def test_spelled_out_numbers_and_tallied_counts():
    from contractcomps.verify import numbers
    assert {"3", "2"} <= numbers("evaluated every three years, with two observations")
    # a count tallied from a listed set of holidays is not itself in the quote, so it is not number-checked
    q = "Paid holidays are New Year's Day, Memorial Day, and Thanksgiving Day."
    pages = [{"pdf_page": 5, "printed_page": 5, "text": "ARTICLE 9 HOLIDAYS. " + q}]
    rep = json.dumps({"found": True, "items": [{"group": "all", "pdf_page": 5, "quote": q, "fields": {"holiday_count": "3"}}]})
    r = extract_checked(pages, BY_KEY["holidays"], StubLLM([rep]), StubLLM([rep]))[0]
    assert r["status"] == "verified"


def test_stitched_quote_across_several_pages_verifies_but_needs_a_person():
    from contractcomps.verify import verify, numbers
    pages = [{"pdf_page": n, "printed_page": n, "text": t} for n, t in (
        (20, "ARTICLE 12 GRIEVANCE. A grievance is a claimed violation of a specific term of this Agreement."),
        (21, "Step One. The grievant meets the supervisor within thirty days."),
        (22, "Step Two. The dean answers in writing within ten days."),
        (23, "Step Three. The Association may submit the grievance to final and binding arbitration."))]
    q = ("A grievance is a claimed violation of a specific term of this Agreement. ... "
         "The Association may submit the grievance to final and binding arbitration.")
    r = verify(pages, 20, q)
    assert r["status"] == "verified" and r["gaps"] and r["spans_to"] == 23
    assert "1" in numbers("evaluated annually")


def test_claude_decisions_get_their_own_status(tmp_path):
    from contractcomps import reviews as rv
    p = tmp_path / "reviews.csv"
    q = "Employees shall receive eleven (11) paid holidays."
    p.write_text("file,clause,decision,quote_fp,pdf_page,reviewer,date,note,quote,group\n"
                 f"a.pdf,holidays,accept,{rv.fingerprint(q)},3,Claude,2026-12-10,,,\n"
                 f"b.pdf,holidays,accept,{rv.fingerprint(q)},3,Shane,2026-12-10,,,\n", encoding="utf-8")
    revs = rv.load(str(p))
    rec = {"quote": q, "review": "needs_review"}
    assert rv.final_status("a.pdf|holidays|all", rec, revs) == "claude_accepted"
    assert rv.final_status("b.pdf|holidays|all", rec, revs) == "accepted"


def test_claude_file_is_read_and_a_person_wins(tmp_path):
    from contractcomps import reviews as rv
    q = "Employees shall receive eleven (11) paid holidays."
    head = "file,clause,decision,quote_fp,pdf_page,reviewer,date,note,quote,group\n"
    people, claude = tmp_path / "reviews.csv", tmp_path / "reviews_claude.csv"
    people.write_text(head + f"a.pdf,holidays,reject,{rv.fingerprint(q)},3,Shane,2026-12-10,,,\n", encoding="utf-8")
    claude.write_text(head + f"a.pdf,holidays,accept,{rv.fingerprint(q)},3,,2026-12-10,,,\n"
                             f"b.pdf,holidays,accept,{rv.fingerprint(q)},3,,2026-12-10,,,\n", encoding="utf-8")
    revs = rv.load(str(people), str(claude))
    rec = {"quote": q, "review": "needs_review"}
    assert rv.final_status("a.pdf|holidays|all", rec, revs) == "rejected"
    assert rv.final_status("b.pdf|holidays|all", rec, revs) == "claude_accepted"
