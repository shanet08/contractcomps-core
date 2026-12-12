from contractcomps.raises import amount_numbers, resolve


def test_numbers_skip_years_dates_and_examples():
    assert amount_numbers("2023-24: +$6,700 all cells") == {6700}
    assert amount_numbers("Sep 2026, 2027: 3% (5% with step)") == {3, 5}
    assert amount_numbers("difference between the Federal COLA and 2.5% (e.g., 0.5% if Federal COLA is 3.0%)") == {2.5}
    assert amount_numbers("CPI increase with floor of 2.5% and ceiling of 4.5%; effective July 1, 2025") == {2.5, 4.5}


def test_cpi_resolution_floor_cap_addon_multiplier():
    assert resolve(5.2, floor=2, cap=4) == 4          # Chemeketa Jul 2026 band
    assert resolve(1.1, floor=3, cap=4.5, plus=2) == 5  # Clackamas PT: floor, then +2%
    assert resolve(-0.4, floor=0) == 0                  # Rogue classified: never below 0%
    assert resolve(2.9, floor=0, times=1.015) == 4.4435  # Rogue professionals: (1+CPI) x 1.015
    assert resolve(2.9, floor=0, times=1.015, total_cap=3.5) == 3.5  # ... capped at 3.5% (p.88)


def test_multiplier_and_step_mentions():
    assert amount_numbers("Each year: CPI-U x 1.015, minimum 0%") == {0, 1.5}
    assert amount_numbers("4.5% (2026-2027); schedule includes a two percent (2%) step") == {4.5}


def test_known_answer_against_the_wage_tab():
    import phase6
    assert phase6.main()


def test_year_cells_to_fiscal_years_with_first_paid():
    from contractcomps.raises import year_cell
    r, = year_cell("Jul 2025: 3.0%", academic=True)
    assert (r["fiscal_year"], r["effective"], r["first_paid"], r["first_paid_assumed"]) == ("2025-26", "2025-07-01", "2025-09-30", True)
    r, = year_cell("Jan 2026: 2.5%", academic=False)
    assert (r["fiscal_year"], r["first_paid"]) == ("2025-26", "")
    assert [x["fiscal_year"] for x in year_cell("Sep 2026, 2027: 3% (5% with step)", True)] == ["2026-27", "2027-28"]
    r, = year_cell("FY24: 3% to step 1", True)
    assert (r["fiscal_year"], r["effective_assumed"]) == ("2023-24", True)
    assert year_cell("2025-26: CPI-U, 2% to 4%", False)[0]["kind"] == "cpi"


def test_rogue_faculty_comparator_formula():
    from contractcomps.raises import rogue_faculty_base
    # FY26-27 from FY25-26 top 112,250.88, Dec 2025 CPI-U 2.7%, Blue Mountain/COCC/SWOCC tops FY24-25 -> FY25-26
    got = rogue_faculty_base(112250.88, [97218.46, 105520, 93572], [94386.85, 104475, 92011], 2.7)
    assert abs(got - 117850.20) / 117850.20 < 0.005  # actual FY26-27 schedule; approximate by design
