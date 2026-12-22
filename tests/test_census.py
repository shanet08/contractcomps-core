"""Census loader and multi-year costing. Every row here is made up; schedules and rates are the published public files."""
from pathlib import Path

from contractcomps import census as cs, costing as cc

DATA = Path(__file__).resolve().parent.parent / "data"
HDR = cs.FIELDS
SCHED = ({("U", "classified"): {("1", 1): 40000.0, ("1", 2): 41000.0, ("1", 3): 42000.0, ("1", 4): 43000.0}}, {"2026-27"})
PREM = {"classified": {("Plan A", "family"): 2000.0, ("Plan A", "ee_only"): 900.0}}
RATES = (["line", "basis", "value", "wage_cap", "applies_to_units"],
         [{"line": "pers_employer_opsrp", "basis": "pct", "value": "20"}, {"line": "pers_pickup", "basis": "pct", "value": "6"},
          {"line": "medicare", "basis": "pct", "value": "1.45"}, {"line": "workers_comp", "basis": "per_fte", "value": "100"}])
RULES = (cs.RULE_FIELDS, [{"unit": "U", "group": "classified", "payroll_steps_per_year": "2", "steps_land": "july_1",
                           "top_payroll_step": "4", "opt_out_monthly": "300"}])
SNAP = {"snapshot_date": "2026-10-01", "fiscal_year": "2026-27"}


def row(code, step=1, salary=40000, **kw):
    r = {f: "" for f in HDR}
    r.update(row_code=code, unit="U", group="classified", level="1", payroll_step=str(step), pay_basis="12_month", fte="1",
             annual_base_salary=str(salary), benefit_eligible="Y", medical_plan="Plan A", coverage_tier="family",
             pers_tier="opsrp", status="active")
    r.update(kw)
    return r


def profile(rows, hdr=HDR, rules=RULES):
    return cs.build((hdr, rows), RATES, rules, SNAP, SCHED, PREM, raw=b"x")


def test_extra_columns_like_name_block_the_load():
    p = profile([dict(row("a"), name="Pat")], hdr=HDR + ["name"])
    assert p["rows"] == [] and "Remove these columns" in p["errors"][0] and "name" in p["errors"][0]


def test_messages_name_rows_and_columns_never_values():
    p = profile([row("a", salary=123457, fte="7"), row("a", salary=123457), row("b", step=9, salary=123457),
                 row("c", salary=48123)])
    text = " ".join(p["errors"] + p["warnings"])
    assert "row a: fte" in text and "row a: row_code is a duplicate" in text and "row b: level/payroll_step" in text
    assert "row c: annual_base_salary differs" in text
    assert "123457" not in text and "48123" not in text and "Plan A" not in text


def test_paste_reader_takes_tabs_or_commas():
    assert cs.read_text("a\tb\n1\t2\n")[1] == [{"a": "1", "b": "2"}]
    assert cs.read_text("a,b\n1,2\n\n")[1] == [{"a": "1", "b": "2"}]


def test_baseline_steps_raise_and_benefits_by_hand():
    p = profile([row("a", step=1, salary=40000), row("b", step=4, salary=43000, coverage_tier="waived")])
    assert not p["errors"], p["errors"]
    out = cc.project(p["rows"], p["groups"], years=2, raises=[{"year": 2, "pct": 3.0, "month": 7}])
    y1, y2 = out
    assert y1["baseline"]["total"]["salary"] == 83000 and y1["ongoing_change"] == 0       # year 1: already placed
    assert y2["baseline"]["total"]["salary"] == 42000 + 43000                            # a moves 2 payroll steps
    assert y2["scenario"]["total"]["salary"] == round(85000 * 1.03, 2)
    g = y1["baseline"]["total"]
    assert g["health"] == 24000 and g["opt_out"] == 3600 and g["pers_employer"] == 16600 and g["pers_pickup"] == 4980
    assert g["medicare"] == round(83000 * 0.0145, 2) and g["workers_comp"] == 200
    # ongoing change = 3% of pay plus pay-based lines (PERS 20%, pickup 6%, medicare 1.45%)
    assert abs(y2["ongoing_change"] - 85000 * 0.03 * 1.2745) < 0.05


def test_mid_year_step_and_raise_are_prorated():
    rules = (RULES[0], [dict(RULES[1][0], steps_land="step_date")])
    p = profile([row("a", step=1, salary=40000, next_step_date="2027-01")], rules=rules)
    y1 = cc.project(p["rows"], p["groups"], years=1, raises=[{"year": 1, "pct": 2.0, "month": 1}])[0]
    assert y1["baseline"]["total"]["salary"] == 41000          # half a year at 40,000, half at 42,000
    assert abs(y1["scenario"]["total"]["salary"] - 41000 * 1.01) < 1   # step and raise both from January


def test_lump_sum_is_one_time_and_filtered():
    p = profile([row("a", step=4, salary=43000), row("b", step=1, salary=20000, fte="0.5"),
                 row("v", step=1, salary=40000, status="vacant_budgeted")])
    y = cc.project(p["rows"], p["groups"], years=1, lumps=[{"year": 1, "amount": 1000}])[0]
    assert y["ongoing_change"] == 0
    assert abs(y["one_time"] - 1500 * 1.2745) < 0.05            # 1000 + 500 prorated, not the vacancy; PERS-subject by default
    top = cc.project(p["rows"], p["groups"], years=1, lumps=[{"year": 1, "amount": 1000, "top_only": True, "pers": False}])[0]
    assert abs(top["one_time"] - 1000 * 1.0145) < 0.01


def test_health_cap_and_freeze_levers():
    p = profile([row("a", step=1, salary=40000)])
    y = cc.project(p["rows"], p["groups"], years=2, freeze=[2], health_cap={"family": 1500})[1]
    assert y["scenario"]["total"]["salary"] == 40000 and y["baseline"]["total"]["salary"] == 42000
    assert y["change"]["health"] == -6000


def test_small_groups_are_combined_for_export():
    out = cs.combine_small({"A x": {"employees": 9, "total": 10}, "B y": {"employees": 2, "total": 5}, "C z": {"employees": 1, "total": 1}})
    assert set(out) == {"A x", "other (groups under 5)"} and out["other (groups under 5)"]["total"] == 6


def test_published_lane_schedules_and_premiums_load():
    sched, years = cs.load_schedules(DATA / "lane_payroll_schedules_2026-27.csv")
    assert years == {"2026-27"} and sched[("LCCEF", "classified")][("1", 1)] == 27058
    assert len(sched[("LCCEF", "classified")]) == 18 * 19 and sched[("LCCEA", "ft_faculty")][("1", 29)] == 110555
    prem = cs.load_premiums(DATA / "lane_insurance_rates_2026-27.csv")
    assert prem["classified"][("Moda Medical Plan 1, Dental Premier Plan 1, Opal Vision", "family")] == 2901.53


def test_step_dates_outside_year_one_or_in_the_past():
    rules = (RULES[0], [dict(RULES[1][0], steps_land="step_date")])
    p = profile([row("a", next_step_date="2027-09"), row("b", next_step_date="2026-08")], rules=rules)
    assert "row b: next_step_date is not after the snapshot date" in p["warnings"]
    y1, y2 = cc.project(p["rows"], p["groups"], years=2)
    assert y1["baseline"]["total"]["salary"] == 80000                    # neither moves in 2026-27
    assert abs(y2["baseline"]["total"]["salary"] - ((40000 * 2 + 42000 * 10) + (40000 + 42000 * 11)) / 12) < 0.02   # Sept; Aug


def test_raise_limited_to_a_group_name_covers_every_unit():
    p = profile([row("a", step=4, salary=43000)])
    other = cc.project(p["rows"], p["groups"], 1, raises=[{"year": 1, "pct": 5.0, "groups": ["ft_faculty"]}])[0]
    mine = cc.project(p["rows"], p["groups"], 1, raises=[{"year": 1, "pct": 5.0, "groups": ["classified"]}])[0]
    assert other["ongoing_change"] == 0 and mine["scenario"]["total"]["salary"] == round(43000 * 1.05, 2)


def test_blank_template_headers_load_when_filled():
    import io, openpyxl
    tabs = cs.read_xlsx(cs.template_xlsx())
    assert tabs["census"][0] == HDR and tabs["unit rules"][0] == cs.RULE_FIELDS and tabs["census"][1] == []
    wb = openpyxl.load_workbook(io.BytesIO(cs.template_xlsx()))
    wb["Census"].append([row("a")[f] for f in HDR])
    wb["Unit rules"].append(["U", "classified", 2, "july_1", 4, "N", 300])
    for r in wb["Snapshot"].iter_rows(min_row=2):
        r[1].value = {"snapshot_date": "2026-10-01", "fiscal_year": "2026-27"}.get(r[0].value, "x")
    for r in wb["Rates"].iter_rows(min_row=2):
        r[2].value = {"pers_employer_opsrp": 20, "pers_pickup": 6, "medicare": 1.45}.get(r[0].value)
    buf = io.BytesIO(); wb.save(buf)
    t = cs.read_xlsx(buf.getvalue())
    snap = {r["field"]: r["value"] for r in t["snapshot"][1]}
    p = cs.build(t["census"], t["rates"], t["unit rules"], snap, SCHED, PREM, raw=b"x")
    assert not p["errors"], p["errors"]
    assert p["groups"][("U", "classified")]["terms"]["opt_out_monthly"] == 300


def test_new_top_step_and_pay_floor():
    p = profile([row("a", step=4, salary=43000), row("b", step=1, salary=40000)])
    y2 = cc.project(p["rows"], p["groups"], 2, new_top=[{"year": 2, "pct": 5.0}])[1]
    # a at top (4) moves 2 payroll steps to a new top 5% above 43,000; b moves 1 -> 3 as usual
    assert y2["scenario"]["total"]["salary"] == round(43000 * 1.05 + 42000, 2)
    assert y2["baseline"]["total"]["salary"] == 43000 + 42000
    y1 = cc.project(p["rows"], p["groups"], 1, floor={"amount": 41500, "groups": ["classified"]})[0]
    assert y1["scenario"]["total"]["salary"] == 43000 + 41500
    assert set(y1["scenario"]["classes"]) == {"U classified (no class)"}


def test_later_fiscal_year_rate_changes_pers_from_that_year():
    hdr = RATES[0] + ["fiscal_year"]
    rates = (hdr, RATES[1] + [{"line": "pers_employer_opsrp", "basis": "pct", "value": "22", "fiscal_year": "2027-28"}])
    p = cs.build((HDR, [row("a", step=4, salary=43000)]), rates, RULES, SNAP, SCHED, PREM, raw=b"x")
    assert not p["errors"], p["errors"]
    y1, y2, y3 = cc.project(p["rows"], p["groups"], 3)
    assert y1["baseline"]["total"]["pers_employer"] == 43000 * 0.20
    assert y2["baseline"]["total"]["pers_employer"] == y3["baseline"]["total"]["pers_employer"] == round(43000 * 0.22, 2)


def test_annotated_unit_rule_headers_still_read():
    hdr = [h if h not in ("steps_land", "health_prorated_by_fte") else f"{h} (note)" for h in cs.RULE_FIELDS]
    rules = (hdr, [{"unit": "U", "group": "classified", "payroll_steps_per_year": "2", "steps_land (note)": "step_date",
                    "top_payroll_step": "4", "health_prorated_by_fte (note)": "Y"}])
    p = profile([row("a")], rules=rules)
    g = p["groups"][("U", "classified")]
    assert g["steps_land"] == "step_date" and g["terms"]["health_prorated"] is True


def test_template_headers_carry_hover_notes_and_dropdowns():
    import io, openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(cs.template_xlsx()))
    for tab in ("Census", "Rates", "Unit rules"):
        assert all(c.comment for c in wb[tab][1]), tab
    assert "july_1" in wb["Unit rules"]["D1"].comment.text and "FTE" in wb["Unit rules"]["F1"].comment.text
    assert any("step_date" in dv.formula1 for dv in wb["Unit rules"].data_validations.dataValidation)


def rates_profile(*extra):
    rows = [{"line": line, "basis": "pct", "value": v, "fiscal_year": y} for line, v, y in extra]
    return cs.build((HDR, [row("a", step=4, salary=43000)]), (RATES[0] + ["fiscal_year"], RATES[1] + rows), RULES, SNAP, SCHED, PREM, raw=b"x")


def test_rate_year_that_cannot_be_read_is_an_error():
    for y in ("2027-2028", "2027/28", "FY28", "2027-08"):
        assert any("pers_employer_opsrp: fiscal_year must look like" in e for e in rates_profile(("pers_employer_opsrp", "22", y))["errors"]), y


def test_past_rate_never_replaces_this_years_but_fills_a_gap_with_a_warning():
    cost = lambda p, k: cc.project(p["rows"], p["groups"], 1)[0]["baseline"]["total"][k]
    p = rates_profile(("pers_employer_opsrp", "18", "2025-26"))
    assert not p["errors"] and cost(p, "pers_employer") == 43000 * 0.20 and not any("earlier rate" in w for w in p["warnings"])
    p = rates_profile(("unemployment", "1", "2025-26"))
    assert cost(p, "unemployment") == 430 and any("unemployment: no 2026-27 row" in w for w in p["warnings"])
    p = rates_profile(("unemployment", "1", "2025-27"))      # a biennium that covers the census year
    assert cost(p, "unemployment") == 430 and not any("earlier rate" in w for w in p["warnings"])


def test_pickup_that_changes_in_a_later_year():
    p = rates_profile(("pers_pickup", "0", "2027-28"), ("pers_employer_opsrp", "24", "2028-29"))
    ys = [y["baseline"]["total"]["pers_pickup"] for y in cc.project(p["rows"], p["groups"], 3)]
    assert not p["errors"] and ys == [2580, 0, 0]



def test_status_quo_has_no_step_movement_or_raise():
    p = profile([row("a", step=1, salary=40000), row("b", step=4, salary=43000, coverage_tier="waived")])
    y1, y2 = cc.project(p["rows"], p["groups"], years=2, raises=[{"year": 2, "pct": 3.0, "month": 7}])
    assert y1["status_quo"] == y1["baseline"]["total"]["total"]          # year 1: already placed
    assert y2["status_quo"] == y1["status_quo"] < y2["baseline"]["total"]["total"]   # a would have moved a step


def test_statutory_costs_prefill_the_rates_tab():
    costs = cs.employer_costs(DATA / "employer_costs.csv")
    text = cs.add_statutory("line\tbasis\tvalue\nmedicare\tpct\t1.4\npers_employer_opsrp\tpct\t20\npers_pickup\tpct\t6", costs)
    p = cs.build((HDR, [row("a", salary=200000, level="", payroll_step="", off_schedule="Y")]), cs.read_text(text), RULES, SNAP, SCHED, PREM)
    assert not p["errors"], p["errors"]
    y1, y2 = cc.project(p["rows"], p["groups"], years=2)
    a, b = y1["baseline"]["total"], y2["baseline"]["total"]
    assert a["paid_leave_oregon"] == 738 and b["paid_leave_oregon"] == 769.2         # 0.4% up to that year's wage cap
    assert a["social_security"] == 11439 and a["medicare"] == 2800                   # a line already given is kept
    assert (a["workers_benefit_fund"], b["workers_benefit_fund"]) == (21.84, 24.96)
    assert not [k for k in a if "transit" in k or "eugene" in k]                     # community colleges are exempt
    assert any("workers_comp: no value" in w for w in p["warnings"]) and not any("social_security" in w for w in p["warnings"])
    t = cs.read_xlsx(cs.template_xlsx(costs))["rates"][1]
    assert [r["wage_cap"] for r in t if r["line"] == "paid_leave_oregon"] == ["184500", "192300"]


def test_line_that_starts_in_a_later_year_is_flagged():
    p = rates_profile(("paid_leave_oregon", "0.4", "2027-28"))
    assert any("paid_leave_oregon: no rate for 2026-27" in w for w in p["warnings"])


def test_other_employer_cost_starts_in_its_year_for_its_group():
    p = profile([row("a", fte="0.5", salary=20000)])
    x = [{"name": "PLO share", "line": {"pct": 0.006}, "year": 2, "groups": ["classified"]},
         {"name": "total", "line": {"per_fte": 600}, "year": 1},                     # a name can't overwrite a cost line
         {"name": "not mine", "line": {"pct": 0.5}, "year": 1, "groups": ["ft_faculty"]}]
    y1, y2 = cc.project(p["rows"], p["groups"], years=2, freeze=[1, 2], other_costs=x)
    assert y1["ongoing_change"] == 300 and y1["scenario"]["total"]["added: total"] == 300
    s = y2["scenario"]["total"]
    assert s["added: PLO share"] == round(s["salary"] * 0.006, 2) and "added: not mine" not in s
