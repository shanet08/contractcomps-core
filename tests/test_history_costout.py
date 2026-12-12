"""History from file names and the line-item cost-out. All names and numbers are made up."""
from contractcomps.costout import changes, read_rows, totals
from contractcomps.history import history_rows, parse_name


def test_names_to_history_rows(monkeypatch):
    names = ["2026.03.02 - Leave - Union Proposal - CLEAN.docx", "2026.03.02 - Leave - Union Proposal - WORD.docx",
             "2026_03_09_-_Leave_-_Employer_Counter.pdf", "2026.03.16 - Leave - TA.docx", "notes.docx"]
    rows = history_rows(names)
    assert [(r["Date"], r["Status"]) for r in rows] == [("2026-03-16", "Tentative agreement"),
                                                       ("2026-03-09", "Employer counter"), ("2026-03-02", "Union proposal")]
    assert rows[0]["Title"] == "Leave" and parse_name("notes.docx") is None
    monkeypatch.setenv("CC_PARTY_WORDS", "XEA=Union")
    assert parse_name("2026.04.01 - Pay - AMENDED - XEA Proposal.docx") == {
        "date": "2026-04-01", "title": "Pay (amended)", "party": "Union", "kind": "Proposal"}


def test_cost_out_totals_and_changes():
    items = read_rows([["Item", "Cost", "Type", "Previous cost"], ["Raise", "$1,000", "Ongoing", 800],
                       ["Bonus", 200, "One-time", None], [None, 5], ["Total", 1200]])
    t = totals(items)
    assert (t["cost"], t["ongoing"], t["one_time"], t["previous"], t["change"]) == (1200, 1000, 200, 800, 400)
    assert changes(items) == [("Raise", 800, 1000)]
