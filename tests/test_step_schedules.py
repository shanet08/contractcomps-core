from step_schedules_v2 import PER_FILE, analyse_custom


def test_clackamas_steps_flagged_not_annual():
    rule = PER_FILE["Clackamas_CC_Full_time_faculty.pdf"]
    page = {"pdf_page": 24, "printed_page": 24,
            "text": "Step 0 1 2 3\nSalary $110,044 $100,040 $90,945 $82,677\n"}
    rows = analyse_custom("Clackamas_CC_Full_time_faculty.pdf", rule, [page])
    assert rows and all("not annual" in r["flags"] for r in rows)


def test_years_to_top():
    from app import years_to_top
    assert years_to_top("X.pdf", {"steps": 12}) == (11, "assumes one step a year")
    assert years_to_top("X.pdf", None) is None
    assert years_to_top("Clackamas_CC_Full_time_faculty.pdf", {"steps": 4})[0] == 15
