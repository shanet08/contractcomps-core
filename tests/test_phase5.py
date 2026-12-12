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


def test_employer_side_rules_fire_and_cite_a_basis():
    cases = {
        "midterm_change_consent": "The College shall not change any working condition without the agreement of the Association.",
        "maintain_all_conditions": "All past practices shall continue in effect.",
        "permissive_subject": "Minimum staffing levels in each department shall be four employees.",
        "internal_parity": "Faculty shall receive the same increase granted to any other bargaining unit.",
        "grievance_beyond_contract": "A grievance is any dispute between an employee and the Employer.",
        "uncapped_load": "Faculty may accept overload assignments at the overload rate, and overload shall be paid monthly.",
    }
    for rule, text in cases.items():
        found = [f for f in scan(text, "management") if f["rule"] == rule]
        assert found and found[0]["basis"], rule
        assert rule not in hits(text, "union")


def test_limited_language_not_flagged():
    assert "uncapped_load" not in hits("Overload shall not exceed 6 load units per term and may be offered by the Dean.")
    assert "grievance_beyond_contract" not in hits("A grievance is a claim that the Employer violated a specific provision.")
    assert "midterm_change_consent" not in hits("The College will give notice of changes under ORS 243.698.")
