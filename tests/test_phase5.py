from contractcomps.risk import scan


def hits(text, side="both"):
    return {f["rule"] for f in scan(text, side)}


def test_rules_fire():
    cases = {
        "sole_discretion": "The Employer may assign duties in its sole discretion.",
        "waiver": "Employees waive any claim to overtime.",
        "contracting_out_unrestricted": "The Employer may contract out unit work without notice.",
        "open_ended_reopener": "Either party may reopen any article during the term.",
        "automatic_cola_cpi": "Salaries shall increase by the CPI adjustment each July.",
        "evergreen": "This Agreement shall continue in effect until a successor is signed.",
    }
    for rule, text in cases.items():
        assert rule in hits(text), rule


def test_side_filter():
    text = "Either party may reopen any article during the term."
    assert "open_ended_reopener" in hits(text, "management") and "open_ended_reopener" not in hits(text, "union")
