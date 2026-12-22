import os
os.environ["CC_PASSWORD"] = "pw"
from fastapi.testclient import TestClient
import app as web

c = TestClient(web.app)
AUTH = ("u", "pw")


def test_password_required():
    assert c.get("/").status_code == 401
    assert c.get("/", auth=("u", "bad")).status_code == 401


def test_only_ok_or_accepted_shown():
    rows = web.load()
    for clause in web.CLAUSES:
        shown, missing = web.comparison(rows, clause)
        assert all(r["final"] in ("ok", "accepted", "sourced", "claude_accepted") for r in shown)
        assert not {r["file"] for r in shown} & set(missing)


def test_lump_sum_page_shows_payment_note():
    html = c.get("/?clause=one_time_payment&payment_type=ratification_signing&view=records", auth=AUTH).text
    assert "Paid once for ratifying or signing" in html
    assert "Clackamas CC" in html and "PDF page" in html


def test_bad_inputs_and_pdf_paths_refused():
    assert c.get("/?clause=nope", auth=AUTH).status_code == 404
    assert c.get("/pdf/..%2Fapp.py", auth=AUTH).status_code == 404
    assert c.get("/pdf/not_in_data.pdf", auth=AUTH).status_code == 404


def test_pdf_not_on_this_copy_opens_the_colleges_public_copy():
    r = c.get("/pdf/Lane_CC_Faculty_LCCEA_2025_2029.pdf", auth=AUTH, follow_redirects=False)
    if (web.HERE / "pdfs" / "Lane_CC_Faculty_LCCEA_2025_2029.pdf").exists():
        assert r.status_code == 200
    else:
        assert r.status_code == 307 and r.headers["location"].startswith("https://")


def test_word_export():
    r = c.get("/export.docx?clause=wage_increase", auth=AUTH)
    assert r.status_code == 200 and r.content[:2] == b"PK"


def test_unit_type():
    assert web.unit_type("Lane_CC_Classified_LCCEF_2023_2029.pdf") == "classified"
    assert web.unit_type("Mt_Hood_CC_Child_Development_and_Family_Support_OSEA_2026.pdf") == "classified"
    assert web.unit_type("Portland_CC_Faculty_and_Academic_Professionals_FFAP_2023_2027.pdf") == "faculty"


def test_pct_by_year_plain_only():
    p = web.pct_by_year
    assert p({"amount": "4.75% (2025-26); 4.25% (2026-27)"}) == {2025: 4.75, 2026: 4.25}
    assert p({"amount": "6.75% for 2023/24; 3.09% for 2024/25"}) == {2023: 6.75, 2024: 3.09}
    assert p({"amount": "3.0%; 3.1%", "effective_date": "July 1, 2025; July 1, 2026"}) == {2025: 3.0, 2026: 3.1}
    assert p({"amount": "6%; 8%", "effective_date": "June 21, 2023: x; June 21, 2024"}) == {2023: 6.0, 2024: 8.0}
    assert p({"amount": "5%; 3%", "effective_date": "FY23 (academic year 22/23); FY24"}) == {2022: 5.0, 2023: 3.0}
    assert p({"amount": "3.25%", "effective_date": "2024-25, 2025-26"}) == {2024: 3.25, 2025: 3.25}
    for amount in ("CPI-U, minimum 2%", "3.00% plus 2.50% market", "additional 3% for FY 24-25"):
        assert p({"amount": amount, "effective_date": "July 1, 2025; July 1, 2026"}) is None
    assert p({"amount": "3%; 4%", "effective_date": "July 1, 2025"}) is None  # counts disagree


def test_toggle_and_comparators():
    rows = web.load()
    shown, _ = web.comparison(rows, "wage_increase", kind="classified", colleges=("Lane CC", "Portland CC"))
    assert shown and {r["college"] for r in shown} <= {"Lane CC", "Portland CC"}
    assert all(r["unit_type"] == "classified" for r in shown)
    a = web.averages(rows, "classified", ("Lane CC", "Portland CC"))
    assert a["wages"][2023]["avg"] == (6.75 + 6.0) / 2
    html = c.get("/?clause=wage_increase&kind=faculty&c=Lane+CC&c=Umpqua+CC", auth=AUTH).text
    assert "Comparator averages" in html and "Portland CC</td>" not in html
    assert c.get("/?c=Nowhere+CC", auth=AUTH).status_code == 404
    assert c.get("/?kind=managers", auth=AUTH).status_code == 404
    r = c.get("/export.docx?clause=one_time_payment&kind=classified&c=Lane+CC", auth=AUTH)
    assert r.status_code == 200 and r.content[:2] == b"PK"


def test_step_side_note_ignored():
    amt = "6.0% (2025-2026); 4.5% (2026-2027); schedule includes a two percent (2%) step"
    assert web.pct_by_year({"amount": amt}) == {2025: 6.0, 2026: 4.5}


def test_step_schedules(tmp_path, monkeypatch):
    p = tmp_path / "s.csv"
    p.write_text(
        "file,unit_group,schedule,pdf_page,printed_page,n_steps,values,min_pct,median_pct,max_pct,flags\n"
        'Lane_CC_Classified_LCCEF_2023_2029.pdf,classified,R1,60,58,3,"$3,000.00;$3,090.00;$3,182.70",3,3,3,\n'
        'Portland_CC_Classified_FCE_2023_2027.pdf,classified,A,40,,3,"20.00;21.00;22.05",5,5,5,\n'
        'Portland_CC_Classified_FCE_2023_2027.pdf,classified,B,40,,3,"20;30;31",3.33,26.67,50,above 15\n')
    s = web.load_schedules(p, tmp_path / "none.csv")
    assert s["Lane_CC_Classified_LCCEF_2023_2029.pdf"]["typical"] == 3.0
    assert s["Portland_CC_Classified_FCE_2023_2027.pdf"]["typical"] == 5.0  # flagged line not counted
    monkeypatch.setattr(web, "load_schedules", lambda: s)
    a = web.averages(web.load(), "classified", ("Lane CC", "Portland CC"))
    assert a["step_calc"]["avg"] == 4.0 and a["step_calc"]["n"] == 2
    html = c.get("/?clause=step_schedule&kind=classified&c=Lane+CC&c=Portland+CC", auth=AUTH).text
    assert "Step % calculated from salary schedules" in html and "4.00%" in html


def test_only_flagged_schedule_still_shown(tmp_path):
    p = tmp_path / "s.csv"
    p.write_text("file,unit_group,schedule,pdf_page,printed_page,n_steps,values,min_pct,median_pct,max_pct,flags\n"
                 'Clackamas_CC_Full_time_faculty.pdf,faculty,FT,24,,4,"77,041;91,734;104,907;110,044",4.9,14.36,19.07,above 15\n')
    c_ = web.load_schedules(p, tmp_path / "none.csv")["Clackamas_CC_Full_time_faculty.pdf"]
    assert c_["flagged"] and round(c_["typical"], 2) == 14.36


def test_one_number_and_topic_pages():
    assert web.one_number("11") == 11 and web.one_number("$1,450 per month") == 1450
    assert web.one_number("6% after 6 months") is None and web.one_number(None) is None
    for clause in web.SECTIONS["Benefits"] + web.SECTIONS["Contract topics"]:
        assert c.get(f"/?clause={clause}", auth=AUTH).status_code == 200


def test_topic_rank_and_gap(monkeypatch):
    monkeypatch.setattr(web, "HOME", "Lane CC")
    rows = [{"college": col, "unit": "Faculty", "group": "all", "fields": {"holiday_count": n}} for col, n in
            (("Lane CC", "10"), ("Rogue CC", "11"), ("Klamath CC", "12"), ("Umpqua CC", "see table"))]
    html = web.topic_html(rows, "holidays")
    assert "<b>11</b>" in html and "rank 3 of 3" in html and "-1 vs median" in html


def test_blank_pdf_page_falls_back_to_cited_page(tmp_path):
    import app
    p = tmp_path / "x.csv"
    p.write_text("file,clause,group,final,pdf_page,model_page,printed_page,quote,fields\n"
                 "Lane_CC_Faculty_LCCEA_2025_2029.pdf,holidays,all,claude_accepted,,20,,q,\n", encoding="utf-8")
    r = app.load(p)[0]
    assert r["pdf_page"] == "20" and "as cited" in app.source_text(r)


def test_topic_panel_skips_other_units_and_text_and_lists_each_home_contract(monkeypatch):
    import app
    monkeypatch.setattr(app, "HOME", "Lane CC")
    row = lambda col, unit, v, g="all": {"college": col, "unit": unit, "group": g,
                                         "fields": {"personal_days": v, "holidays_named": "New Year's Day"}}
    shown = [row("Lane CC", "Faculty", "2"), row("Lane CC", "Classified", "24 hours per year"),
             row("Blue Mtn", "Faculty", "1 day"), row("COCC", "Faculty", "3 days per year")]
    html = __import__("re").sub(r"<svg.*?</svg>", "", app.topic_html(shown, "holidays"))   # drawing coordinates aren't values
    assert "Holidays named" not in html and "24" not in html
    assert "rank 2 of 3" in html and html.count("vs median") == 1
    assert app.in_unit("27 months", "month") and not app.in_unit("2 years", "month")


def test_article_numbers_and_terms_are_not_counted():
    import app
    assert app.one_number("two floating days per year, pro-rated per Article 1.4") is None
    assert not app.in_unit("three (3) academic terms", "day")


def test_corrections_replace_one_field_and_say_so(tmp_path):
    import app
    p, c = tmp_path / "x.csv", tmp_path / "c.csv"
    p.write_text("file,clause,group,final,pdf_page,model_page,printed_page,quote,fields,reviewer_note\n"
                 'a.pdf,grievance,all,ok,3,3,,q,"{""step_count"": ""1""}",\n', encoding="utf-8")
    c.write_text("file,clause,group,field,value,note,reviewer,date\na.pdf,grievance,all,step_count,2,informal step,Claude,2026-12-10\n", encoding="utf-8")
    r = app.load(p, c)[0]
    assert r["fields"]["step_count"] == "2" and "corrected from 1 to 2" in r["reviewer_note"]


def test_home_picker_and_ranked_list():
    rows = web.load()
    lane = "Lane CC"
    if lane not in {r["college"] for r in rows}:
        return
    for clause in web.CLAUSES:
        assert c.get(f"/?clause={clause}&home=Lane+CC", auth=AUTH).status_code == 200
    html = c.get("/?clause=wage_increase&home=Lane+CC&c=Rogue+CC", auth=AUTH).text
    assert '<option value="Lane CC" selected>' in html
    assert c.get("/?clause=wage_increase&home=Nowhere", auth=AUTH).status_code == 404


def test_ranked_list_highlights_home():
    rows = [{"college": col, "unit": "Faculty", "group": "all", "fields": {"holiday_count": n}}
            for col, n in (("Lane CC", "10"), ("Rogue CC", "11"), ("Klamath CC", "12"))]
    html = web.topic_html(rows, "holidays", "Rogue CC")
    assert "Ranked list: Holiday count" in html and "<tr class=home><td>2</td><td>Rogue CC" in html
    assert "<b>Confidence</b> (bars)" in html and "<b>High</b>: 5+ records and 80%+" in html


def test_home_none_clears_default(monkeypatch):
    monkeypatch.setattr(web, "HOME", "Lane CC")
    html = c.get("/?clause=holidays&home=-", auth=AUTH).text
    assert '<option value="-" selected>' not in html and '<option value="Lane CC" selected>' not in html


def test_supplement_records_show_their_source(tmp_path):
    import shutil, pytest
    if not (web.HERE / "data" / "supplements.csv").exists():
        pytest.skip("data/supplements.csv is only in the repo copy")
    p, x = tmp_path / "x.csv", tmp_path / "s.csv"
    p.write_text("file,clause,group,final,pdf_page,model_page,printed_page,quote,fields\n", encoding="utf-8")
    shutil.copy(web.HERE / "data" / "supplements.csv", x)
    rows = web.load(p, tmp_path / "none.csv", x)
    assert {r["final"] for r in rows} == {"sourced"}
    wage = next(r for r in rows if r["clause"] == "wage_increase")
    assert web.pct_by_year(wage["fields"]) == {2025: 3.0, 2026: 3.0}
    assert "not a contract quote" in web.status_text(wage) and web.source_text(wage).startswith("Lane's published")


def test_extra_schedule_lines_count_full_steps():
    import pytest
    if not (web.HERE / "data" / "step_schedules_extra.csv").exists():
        pytest.skip("data copy only")
    s = web.load_schedules(web.HERE / "none.csv", web.HERE / "data" / "step_schedules_extra.csv")
    c = s["Lane_CC_Classified_LCCEF_2023_2029.pdf"]
    assert 4.3 < c["typical"] < 4.4 and c["steps"] == 10


def test_totalcomp_page_and_reference_employee():
    assert c.get("/totalcomp?home=Lane+CC", auth=AUTH).status_code == 200
    rows = [{"file": "x.pdf", "clause": "health_insurance", "group": "full-time", "final": "ok",
             "fields": {"monthly_cap": "Employee $785; Family $1,953"}},
            {"file": "x.pdf", "clause": "retirement", "group": "all", "final": "ok",
             "fields": {"pers_pickup_pct": "6%", "who_pays": "College"}}]
    sched = {"x.pdf": {"lines": [{"values": "60,000;70,000;80,000", "flags": ""}]}}
    cost, notes = web.reference_employee(rows, "x.pdf", sched)
    assert cost["total"] == 70000 + 1953 * 12 + 4200 and cost["missing"] == []


def test_reference_employee_uses_entered_premium_for_pct_share():
    rows = [{"file": "x.pdf", "clause": "health_insurance", "group": "contracted faculty", "final": "ok",
             "fields": {"employer_share_pct": "100% (employee only); 90% (full family)"}}]
    sched = {"x.pdf": {"lines": [{"values": "100,000", "flags": ""}]}}
    cost, notes = web.reference_employee(rows, "x.pdf", sched, {"x.pdf": (2000.0, "OEBB 2026 rate sheet")})
    assert cost["health"] == 21600 and "entered: OEBB" in " ".join(notes)
    cost, _ = web.reference_employee(rows, "x.pdf", sched)
    assert "health" in cost["missing"]


def test_old_health_figure_is_not_compared():
    rows = [{"file": "x.pdf", "clause": "health_insurance", "group": "faculty", "final": "ok",
             "quote": "July 1, 2019 through September 30, 2019 ... family $1950.99", "fields": {"monthly_cap": "$1950.99 family"}}]
    cost, notes = web.reference_employee(rows, "x.pdf", {"x.pdf": {"lines": [{"values": "60,000", "flags": ""}]}})
    assert "health" in cost["missing"] and "too old" in " ".join(notes)


def test_hand_added_contract_row_is_labelled_as_contract():
    r = {"final": "sourced", "source_url": "", "pdf_page": "10", "printed_page": "", "reviewer_note": ""}
    assert "From the contract (PDF page 10)" in web.status_text(r) and web.source_text(r).startswith("PDF page 10")


def test_schedule_fixes_date_lines_and_split_ranked_groups(tmp_path):
    p, fx = tmp_path / "s.csv", tmp_path / "fixes.csv"
    p.write_text("file,unit_group,schedule,pdf_page,printed_page,n_steps,values,min_pct,median_pct,max_pct,flags\n"
                 'x.pdf,u,Grid A,77,,3,"50,000;51,000;52,000",,,,\n'
                 'x.pdf,u,Grid A,78,,3,"60,000;61,000;62,000",,,,\n'
                 'x.pdf,u,AP Level 1,59,,3,"40,000;41,000;42,000",,,,\n'
                 'x.pdf,u,Monthly,60,,3,"4,000;4,100;4,200",,,,\n')
    fx.write_text("file,pdf_page,match,year,ranked_as,exclude,note\n"
                  "x.pdf,77,,2024,faculty,,\nx.pdf,78,,2025,faculty,,\nx.pdf,59,AP,2025,academic professionals,,\n"
                  "x.pdf,60,Monthly,,,1,monthly copy\n")
    s = web.load_schedules(p, tmp_path / "none.csv", fx)
    lines = s["x.pdf"]["lines"]
    assert web.ranked_groups(lines) == ["academic professionals", "faculty"]
    assert lines[3]["flags"].startswith("left out")
    rows = [{"file": "x.pdf", "clause": "health_insurance", "group": "full-time", "final": "ok",
             "fields": {"monthly_cap": "Family $1,000"}}]
    fac, notes = web.reference_employee(rows, "x.pdf", s, group="faculty")
    ap, _ = web.reference_employee(rows, "x.pdf", s, group="academic professionals")
    assert fac["salary"] == 61000 and "2025-26" in notes[0] and ap["salary"] == 41000
    assert web.one_number("9 plus the winter closure") is None


def test_like_for_like_ranks_each_peer_class_separately(monkeypatch):
    monkeypatch.setattr(web, "HOME", "Lane CC")
    assert web.peer_class("Lane_CC_Classified_LCCEF.pdf") == "Classified"
    assert web.peer_class("X_CC_Academic_professionals_and_faculty.pdf", "academic professionals") == "Academic professionals"
    assert web.peer_class("X_CC_Faculty.pdf", "full-time faculty and academic professional") == "Faculty"
    assert web.peer_class("X_CC_Faculty.pdf", "part-time faculty") == "Faculty, part-time"
    row = lambda col, f, n, g="all": {"college": col, "file": f, "unit": "u", "group": g, "fields": {"holiday_count": n}}
    rows = [row("Lane CC", "Lane_CC_Faculty.pdf", "10"), row("Rogue CC", "Rogue_CC_Faculty.pdf", "11"),
            row("Lane CC", "Lane_CC_Classified.pdf", "12"), row("Rogue CC", "Rogue_CC_Classified.pdf", "13")]
    html = web.topic_html(rows, "holidays")
    assert "Holiday count · Faculty" in html and "Holiday count · Classified" in html and "rank 2 of 2" in html
    pooled = web.topic_html(rows, "holidays", like=False)
    assert "rank 4 of 4" in pooled and "· Faculty" not in pooled


def test_dated_health_record_and_schedule_points():
    from contractcomps import refemp
    rows = [{"file": "x.pdf", "clause": "health_insurance", "group": "full-time, full family (old)", "final": "sourced",
             "plan_year": "2024-25", "source_url": "https://e", "fields": {"tier": "full family", "cost_sharing_rule": "College pays $1,000 of"}},
            {"file": "x.pdf", "clause": "health_insurance", "group": "full-time, full family", "final": "sourced",
             "plan_year": "2026-27", "source_url": "https://e", "fields": {"tier": "full family", "cost_sharing_rule": "College pays $1,500 of"}},
            {"file": "x.pdf", "clause": "health_insurance", "group": "full-time, full family (future)", "final": "sourced",
             "plan_year": "2027-28", "source_url": "https://e", "fields": {"tier": "full family", "cost_sharing_rule": "College pays $9,000 of"}}]
    sched = {"x.pdf": {"lines": [{"schedule": "A | 2024-25", "values": "50,000;60,000;70,000", "flags": ""},
                                 {"schedule": "B | 2024-25", "values": "52,000;62,000;72,000", "flags": ""}]}}
    cost, notes = web.reference_employee(rows, "x.pdf", sched)
    assert cost["health"] == 18000 and cost["health_year"] == 2026 and cost["pay_year"] == 2024
    assert "plan year 2026-27" in " ".join(notes)
    pts, _ = refemp.schedule_points(sched["x.pdf"]["lines"], step=2)
    assert (pts["entry"], pts["step"], pts["median"], pts["top"]) == (51000, 61000, 61000, 71000)
    assert refemp.schedule_points([{"values": "90,000", "flags": ""}])[0]["top"] is None


def test_totalcomp_page_with_like_toggle_and_step():
    for q in ("", "?like=0", "?step=5", "?kind=classified&home=Lane+CC&like=1&step="):
        assert c.get(f"/totalcomp{q}", auth=AUTH).status_code == 200


def test_paid_days_off_and_effective_hourly():
    row = {"holiday_days": "13", "vacation_days": "22.5", "personal_days": "3", "closure_days": "10", "annual_hours": "2080"}
    days, hourly, missing = web.pto_figures(row, 60000)
    assert days == 48.5 and missing == [] and hourly == round(60000 / (2080 - 48.5 * 8), 2)
    assert web.pto_figures(dict(row, vacation_days=""), 60000) == (None, None, ["vacation"])
    assert web.pto_figures(dict(row, closure_days="0"), 60000)[0] == 38.5   # an explicit 0 = none in the contract
    assert web.pto_figures(dict(row, annual_hours=""), 60000) == (48.5, None, [])
    assert web.pto_figures(dict(row, annual_hours="1260", hours_per_day="7"), 60000)[1] == round(60000 / (1260 - 48.5 * 7), 2)


def test_fixed_raises_count_when_another_year_is_cpi_linked():
    w = web.wage_years
    out, left = w({"amount": "6.0%; 4.5%; CPI-U increase with floor of 2% and ceiling of 4%",
                   "effective_date": "July 1, 2024; July 1, 2025; July 1, 2026"})
    assert out == {2024: 6.0, 2025: 4.5} and [y for y, _ in left] == [[2026]]
    assert w({"amount": "$2.50; 1.50%", "effective_date": "July 1, 2025; July 1, 2026"})[0] == {2026: 1.5}
    assert w({"amount": "6%; 5.5%; 2024-2025 average of CPI-U, minimum 2%", "effective_date": "2022-2023; 2023-2024; 2024-2025"})[0] == {2022: 6.0, 2023: 5.5}
    # a raise with no year, or two raises in one year, could make a year look complete when it isn't
    assert w({"amount": "6.5% for 2022-2023; 2.5% each year", "effective_date": "2022-2023 year; each year thereafter"})[0] == {}
    assert w({"amount": "3% (July 1, 2025); CPI-U (January 1, 2026); 2% (July 1, 2026)"})[0] == {2026: 2.0}


def test_every_filter_form_keeps_the_other_filters():
    import re
    html = c.get("/?clause=one_time_payment&payment_type=stipend&kind=classified&home=Chemeketa+CC&like=0&c=Lane+CC", auth=AUTH).text
    forms = [f for f in re.findall(r"<form.*?</form>", html, re.S) if 'method="post"' not in f]
    want = {"clause": "one_time_payment", "payment_type": "stipend", "kind": "classified", "home": "Chemeketa CC", "like": "0", "view": "summary", "c": "Lane CC"}
    assert len(forms) == 4   # topic, payment type, home college, comparators
    for f in forms:
        own = re.search(r'<(?:select|input type="checkbox") name="(\w+)"', f).group(1)
        assert dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', f)) == {k: v for k, v in want.items() if k != own}


def test_ranks_say_how_their_records_were_checked():
    rows = [{"college": col, "unit": "Faculty", "group": "all", "final": f, "fields": {"holiday_count": n}}
            for col, n, f in (("Lane CC", "10", "ok"), ("Rogue CC", "11", "claude_accepted"), ("Klamath CC", "12", "claude_accepted"))]
    html = web.topic_html(rows, "holidays", "Lane CC")
    assert "1 machine-checked, 2 Claude-reviewed" in html and "(machine-checked)" in html
    assert "not yet checked by a person" in html and "accepted by a person" not in html


def test_word_files_say_not_legal_advice():
    import io
    from docx import Document
    for url in ("/export.docx", "/brief.docx"):
        doc = Document(io.BytesIO(c.get(url, auth=AUTH).content))
        assert any("Not legal advice" in p.text for p in doc.paragraphs), url
        assert "Not legal advice" in doc.sections[0].footer.paragraphs[0].text, url


def test_overview_splits_topics_into_their_own_screens():
    html = c.get("/", auth=AUTH).text
    assert "Overview" in html and 'class="side"' in html and "/?clause=holidays" in html
    assert "<blockquote" not in html   # no contract records on the start screen
    recs = c.get("/?clause=holidays&view=records", auth=AUTH).text
    summ = c.get("/?clause=holidays", auth=AUTH).text
    assert "Open PDF at this page" in recs and "Open PDF at this page" not in summ
    assert "Nothing is guessed" in c.get("/?clause=holidays&view=missing", auth=AUTH).text
    assert c.get("/?clause=holidays&view=nope", auth=AUTH).status_code == 404


def test_accepted_records_name_who_confirmed_them():
    r = {"final": "accepted", "reviewer_note": "", "reviewer": "Pat Lee", "review_date": "2026-12-05"}
    assert web.status_text(r) == "Accepted by Pat Lee on 2026-12-05"
    assert web.status_text({"final": "accepted", "reviewer_note": ""}) == "Accepted by a person (name not recorded)"


def test_browser_errors_get_a_readable_page_scripts_keep_json():
    html = {"accept": "text/html"}
    r = c.get("/?clause=nope", auth=AUTH, headers=html)
    assert r.status_code == 404 and "Go back" in r.text and "Unknown clause" in r.text
    r = c.get("/totalcomp?kind=zz", auth=AUTH, headers=html)
    assert "Go back" in r.text
    assert c.get("/?clause=nope", auth=AUTH).json()["detail"] == "Unknown clause"
    r = c.get("/", headers=html)
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Basic"


def test_overview_shows_where_the_home_college_stands():
    html = c.get("/?home=Lane+CC", auth=AUTH).text
    assert "Where Lane CC stands on raises" in html and "#page=68" in html
    assert "Where" not in c.get("/?home=-", auth=AUTH).text.split("<main>")[1].split("</main>")[0]
    shown = web.comparison(web.load(), "wage_increase")[0]
    lines = web.standing(shown, "Lane CC", True)
    assert lines and all(r["college"] == "Lane CC" and n in nums for _, _, r, n, nums in lines)
    assert [x[:2] for x in lines if x[1] == "Faculty"][0] == ("2028-29", "Faculty")   # newest first
    # a picked set of comparators without the home college still ranks it
    assert "Where Lane CC stands on raises" in c.get("/?home=Lane+CC&c=Chemeketa+CC&c=Portland+CC", auth=AUTH).text


def test_wage_records_show_years_and_keep_the_contract_wording():
    html = c.get("/?clause=wage_increase&view=records&home=Lane+CC", auth=AUTH).text
    body = html.split("<tbody>")[1]
    assert body.startswith("<tr class=home>")
    assert "CPI 2–4%" in body and "CPI-U increase with floor of 2% and ceiling of 4%" in body
    assert "Not set out by year: 4.5% (year 1), 3.5% (year 2), 3.5% (year 3)" in body
    assert "<b>Conditions</b>" in body and "printed page" in body
    assert web.pts(3.175) == "3.175" and web.pts(3) == "3.00" and web.pts(-0.25, "+") == "-0.25"
    assert "CPI, see details" in web.year_cell("CPI increase, minimum 3% and maximum 4.5%, plus an additional 2%")
