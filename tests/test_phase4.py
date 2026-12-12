import json
from contractcomps.drafting import draft, LABEL
from contractcomps.llm import StubLLM

PAGE = {"pdf_page": 16, "printed_page": 16, "text": "An overload assignment shall not exceed one class or five work "
        "hours per week except by mutual agreement of the College and the faculty member."}
COMP = [{"contract": "CGCC.pdf", "pdf_page": 16, "quote": PAGE["text"]}]


def pages_for(contract):
    return [PAGE] if contract == "CGCC.pdf" else None


def test_options_are_labeled_and_citations_checked():
    reply = {"options": [
        {"title": "Mutual agreement", "language": "...", "rationale": "...",
         "borrowed": [{"contract": "CGCC.pdf", "pdf_page": 16, "quote": "shall not exceed one class or five work hours per week except by mutual agreement"}]},
        {"title": "Made-up cite", "language": "...", "rationale": "...",
         "borrowed": [{"contract": "CGCC.pdf", "pdf_page": 16, "quote": "overload shall never exceed three classes in any term"}]},
        {"title": "No cite", "language": "...", "rationale": "...", "borrowed": []}]}
    opts = draft(StubLLM([json.dumps(reply)]), "Workload", "No overload limits.", COMP, pages_for)
    assert [o["status"] for o in opts] == ["cites checked", "citation not on page", "no citation"]
    assert all(o["label"] == LABEL for o in opts)


def test_unusable_reply_is_an_error_not_a_draft():
    import pytest
    with pytest.raises(ValueError):
        draft(StubLLM(["sorry"]), "Workload", "x", COMP, pages_for)


def test_cloud_checks_against_phase3_quotes():
    from phase4 import quote_pages
    pages = quote_pages([{"contract": "CGCC.pdf", "pdf_page": "16", "quote": PAGE["text"]}])["CGCC.pdf"]
    from contractcomps.verify import verify
    assert verify(pages, 16, "shall not exceed one class or five work hours per week")["status"] == "verified"


def test_clause_types_come_from_checked_extractions():
    from phase4 import comparators
    rows = comparators(["wage_increase"], path="missing.csv")
    assert rows and all(r["term"] == "wage_increase" and r["quote"] for r in rows)


def test_check_option_accepts_contract_name_without_pdf():
    from contractcomps.drafting import check_option
    pages = {"A.pdf": [{"pdf_page": 3, "text": "Pay is due on a regular payday."}]}
    o = check_option({"borrowed": [{"contract": "A", "pdf_page": 3, "quote": "on a regular payday"}]}, pages.get)
    assert o["status"] == "cites checked"
