from contractcomps.workload import find, result, TERMS
from phase3 import pick

PAGES = [{"pdf_page": 1, "printed_page": None, "text": "Table of Contents. Article 1 Recognition."},
         {"pdf_page": 9, "printed_page": 7, "text": (
             "18.1 A full-time annual load is 45 load hour equivalents (LHEs). "
             "18.2 Lecture/lab courses count at 0.75 LHE per lab contact hour. "
             "18.3 Faculty shall not exceed 54 LHEs per year without their consent. "
             "18.4 Class size limits are set by the department, with a maximum enrollment of 30. "
             "18.5 Overload is paid at the part-time rate of $1,050 per LHE.")}]


def test_each_workload_term_finds_its_clause():
    want = {"load_units": "18.1", "lab_weighting": "18.2", "load_caps": "18.3", "class_size": "18.4", "overload_pay": "18.5"}
    for term, sec in want.items():
        (_, page, quote), = find(PAGES, term)
        assert quote.startswith(sec) and page["pdf_page"] == 9, (term, quote)


def test_occc_style_wording_is_found():
    pages = [{"pdf_page": 11, "text": "Instructional workloads will be assigned based upon the following instructional "
              "workload factors assigned to each contact hour in an eleven (11) week term. "
              "2. Overloads Overloads shall be compensated at the applicable rate from the pay scale for part-time faculty."}]
    assert "workload factors" in find(pages, "load_units")[0][2]
    assert "Overloads shall be compensated" in find(pages, "overload_pay")[0][2]
    cap = [{"pdf_page": 16, "text": "An overload assignment shall not exceed one class or five work hours per week except by mutual agreement."}]
    assert find(cap, "load_caps")
    assert not find([{"pdf_page": 1, "text": "A trial period not to exceed three hundred (300) hours applies."}], "load_caps")


def test_pay_classification_and_enrollment_reports_are_not_matches():
    pay = [{"pdf_page": 40, "text": "Part-time faculty who are paid according to the rate for lecture, lecture lab, or lab hours shall advance to Level 2."},
           {"pdf_page": 16, "text": "Pay for part-time faculty is calculated according to the classification of course section as 1) lecture, 2) lab or lecture/lab."}]
    assert not find(pay, "lab_weighting")
    assert not find([{"pdf_page": 26, "text": "For assigning load units, the 4th-week enrollment report will be used to determine applicable class size."}], "class_size")
    occc = [{"pdf_page": 11, "text": "Lecture Courses 1.00 14.00 16.00. Combination Courses 0.80 20.00 25.00 16.00 20.00 18.00."}]
    assert "Combination" in find(occc, "lab_weighting")[0][2]


def test_not_found_reports_what_was_searched():
    r = result([{"pdf_page": 1, "text": "Grievances go to step two within ten days of the event."}], "overload_pay", "x.pdf")
    assert not r["found"] and "all 1 pages" in r["searched"] and "'overload' none" in r["searched"]


def test_spot_check_is_20_rows_found_first_then_likeliest_misses():
    rows = [{"found": i < 14, "n": i, "searched": "'lab' none" if i % 2 else "'lab' [3]"} for i in range(35)]
    got = pick(rows)
    assert len(got) == 20 and all(r in got for r in rows[:14])
    assert all("none" not in r["searched"] for r in got[14:])
    assert len(pick([{"found": True, "n": i, "searched": ""} for i in range(30)])) == 20
