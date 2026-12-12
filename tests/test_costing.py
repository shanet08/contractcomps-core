from contractcomps import costing as cc

TERMS = {"A": {"health_monthly": {"family": 2000, "employee": 800}, "opt_out_monthly": 300, "pers_pickup_pct": 0.06}}
RATES = {"pers_employer": {"opsrp": 0.20},
         "lines": {"medicare": {"pct": 0.0145}, "social_security": {"pct": 0.062, "cap": 100000},
                   "workers_comp": {"per_fte": 100}}}


def test_one_employee_all_lines():
    c = cc.cost_employee({"unit": "A", "fte": 1, "salary": 120000, "health_tier": "family", "pers_tier": "opsrp"}, TERMS["A"], RATES)
    assert c["health"] == 24000 and c["pers_pickup"] == 7200 and c["pers_employer"] == 24000
    assert c["social_security"] == 6200 and c["medicare"] == 1740 and c["workers_comp"] == 100
    assert c["total"] == 120000 + 24000 + 7200 + 24000 + 6200 + 1740 + 100 and c["missing"] == []


def test_missing_inputs_are_listed_not_guessed():
    c = cc.cost_employee({"unit": "A", "salary": 50000, "health_tier": "employee_spouse", "pers_tier": "tier1_2"}, TERMS["A"], RATES)
    assert set(c["missing"]) == {"health", "pers_employer"} and "health" not in c


def test_pct_share_of_premium_and_waiver():
    t = {"health_pct": 0.9, "premium_monthly": {"family": 2500}, "opt_out_monthly": 350}
    assert cc.health_cost("family", t) == 27000
    c = cc.cost_employee({"unit": "A", "fte": 0.5, "salary": 30000, "health_tier": "waive"}, t, {})
    assert c["opt_out"] == 2100


def test_roster_totals_whatif_and_no_row_data():
    roster = [{"id": "x1", "unit": "A", "fte": 1, "salary": 100000, "health_tier": "family", "pers_tier": "opsrp"},
              {"id": "x2", "unit": "A", "fte": 0.5, "salary": 40000, "health_tier": "waive", "pers_tier": "opsrp"}]
    base = cc.cost_roster(roster, TERMS, RATES)
    assert base["by_unit"]["A"]["employees"] == 2 and base["total"]["salary"] == 140000
    assert "x1" not in str(base)
    d = cc.compare(base, cc.cost_roster(cc.what_if(roster, 0.03), TERMS, RATES))
    assert d["salary"] == 4200 and d["health"] == 0 and round(d["pers_pickup"], 2) == 252


def test_refemp_readers_on_real_record_text():
    from contractcomps import refemp as rf
    assert rf.family_monthly({"monthly_cap": "Employee $785; Employee + Spouse $1,416; Employee + Children $1,315; Family $1,953"})[0] == 1953
    assert rf.family_monthly({"monthly_cap": "2023/2024: EE Only $902.73; EE+Ch $1,966.37; EE+Sp $1,750.05; FF $2,820.68"})[0] == 2820.68
    assert rf.family_monthly({"monthly_cap": "$827.73/Mo. Employee Only; $1,805.01/Mo. EE+ Spouse/Partner; $1,592.29/Mo. EE+ Children; $2,567.51/Mo. Full Family"})[0] == 2567.51
    assert rf.family_monthly({"monthly_cap": "$1,594.93 per month"})[0] is None
    assert rf.family_share({"employer_share_pct": "100% (employee only); 95% (employee + spouse/partner and employee + child(ren)); 90% (full family)"}) == 0.9
    assert rf.family_share({"employer_share_pct": "92%"}) == 0.92
    assert rf.pickup({"pers_pickup_pct": "6%", "who_pays": "The College"})[0] == 0.06
    assert rf.pickup({"who_pays": "The College picks up, assumes, and pays the required employee contribution to PERS"})[0] == 0.06
    assert rf.pickup({"pers_pickup_pct": "6.00%", "who_pays": "College will no longer pay the PERS contribution (PERS pickup); salary schedule increased by 6.00% instead"})[0] == 0.0
    assert rf.pickup({"who_pays": "Faculty members contribute to PERS in compliance with PERS rules"})[0] == 0.0
    assert rf.pickup({"conditions": "Eligibility for PERS participation is determined by PERS"})[0] is None
    assert rf.median_step_salary([{"values": "60,000;70,000;80,000", "flags": ""}, {"values": "20;21", "flags": ""}])[0] == 70000


def test_employee_pays_own_share_is_no_pickup():
    from contractcomps import refemp as rf
    assert rf.pickup({"who_pays": "College pays its contribution required under the plan; employee pays the employee's contribution as defined in the plan"})[0] == 0.0


def test_family_lists_published_rows_and_latest_year():
    from contractcomps import refemp as rf
    k = ("Employee Only: 780.00 (2022-2023), 800.00 (2023-2024); Emp & Spouse: 1,650.00, 1,700.00; "
         "Emp & Children: 1,500.00, 1,545.00; Emp & Spouse & Children: 2,300.00, 2,370.00, 2,440.00, 2,510.00")
    assert rf.family_monthly({"monthly_cap": k})[0] == 2510
    assert rf.family_monthly({"tier": "full family", "cost_sharing_rule": "College pays $2,901.53 of the $2,937.65 monthly premium"})[0] == 2901.53
    lines = [{"schedule": "a | 2024-2025", "values": "50,000;60,000;70,000"}, {"schedule": "a | 2025-2026", "values": "52,000;62,000;72,000"}]
    sal, how = rf.median_step_salary(lines)
    assert sal == 62000 and "2025-26" in how


def test_short_year_labels_and_year_cap():
    from contractcomps import refemp as rf
    assert rf.line_year("Step | 23-24") == 2023 and rf.line_year("x | 2023/4") == 2023 and rf.line_year("2026-27 LEVEL 1") == 2026
    lines = [{"schedule": f"Step | {y}-{y + 1}", "values": f"{v};{v + 2000};{v + 4000}"} for y, v in ((25, 50000), (26, 52000), (27, 54000))]
    sal, how = rf.median_step_salary(lines)
    assert sal == 54000 and "2026-27" in how
    assert rf.latest_year("July 1, 2019 through September 30, 2019") == 2019


def test_health_year_is_the_one_before_the_amount_and_undated_lines_dropped():
    from contractcomps import refemp as rf
    q = "A. July 1, 2019 through September 30, 2019 ... Family contribution is $1950.99 ... B. October 1, 2027 through June 30, 2028"
    assert rf.latest_year(q, 1950.99) == 2019
    lines = [{"schedule": "x | 2026-27", "values": "60,000;70,000;80,000"}, {"schedule": "undated", "values": "10,000;20,000;30,000"}]
    assert rf.median_step_salary(lines)[0] == 70000
