"""Peer groups, settlement tracker, search and Q&A, negotiation brief, scenarios. Made-up inputs or public data."""
import io, json, os
os.environ["CC_PASSWORD"] = "pw"
import pytest
from fastapi.testclient import TestClient
import app as web
from contractcomps import peers, search, tracker
from contractcomps.llm import StubLLM

AUTH = ("u", "pw")
c = TestClient(web.app)


@pytest.fixture(autouse=True)
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_DATA", str(tmp_path))
    yield tmp_path


def test_peer_group_saved_and_offered():
    r = c.post("/peers", data={"name": "Valley peers", "c": ["Lane CC", "Rogue CC"], "back": "/?c=Lane+CC&c=Rogue+CC"},
               auth=AUTH, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/?c=")
    assert peers.load() == {"Valley peers": ["Lane CC", "Rogue CC"]}
    html = c.get("/", auth=AUTH).text
    assert "Valley peers" in html and "c=Lane+CC&amp;c=Rogue+CC" in html.replace("%20", "+")
    assert "Unknown college" in c.post("/peers", data={"name": "x", "c": ["Nowhere CC"]}, auth=AUTH).text
    c.post("/peers/delete", data={"name": "Valley peers"}, auth=AUTH)
    assert peers.load() == {}


def test_back_link_stays_on_site():
    assert web._safe_back("//evil.example") == "/peers" and web._safe_back("https://x") == "/peers"


def test_watch_flags_new_changed_and_page_links():
    files = {"https://a/x.pdf": b"%PDF one", "https://a/contracts": b'<a href="y.pdf">new</a><a href="/z.html">no</a>'}
    fetch = lambda u: files[u] if u in files else (_ for _ in ()).throw(OSError("down"))
    manifest = [{"college": "A CC", "unit": "Faculty 2024-2027", "url": "https://a/x.pdf"}]
    state, ev = tracker.watch(manifest, [{"college": "A CC", "page_url": "https://a/contracts"}], fetch, {}, "2026-12-01")
    assert [(e["kind"], e["url"]) for e in ev] == [("new", "https://a/x.pdf"), ("unreachable", "https://a/y.pdf")]
    files["https://a/x.pdf"], files["https://a/y.pdf"] = b"%PDF two", b"%PDF new"
    state, ev = tracker.watch(manifest, [{"college": "A CC", "page_url": "https://a/contracts"}], fetch, state, "2026-12-08")
    assert sorted(e["kind"] for e in ev) == ["changed", "new"]
    assert state["https://a/x.pdf"]["first_seen"] == "2026-12-01" and state["https://a/x.pdf"]["last_changed"] == "2026-12-08"
    assert [a["url"] for a in tracker.alerts(state, "2026-12-05", {"A CC"})] == ["https://a/x.pdf", "https://a/y.pdf"]
    assert tracker.alerts(state, "2026-12-08") == [] and tracker.alerts(state, "", {"B CC"}) == []


def test_term_and_expiry():
    import datetime
    assert tracker.term("Faculty (LCCEA) 2025-2029") == (2025, 2029) and tracker.term("Classified") is None
    d = datetime.date(2026, 12, 13)
    assert tracker.expiry(2026, d) == "expired" and tracker.expiry(2027, d) == "soon" and tracker.expiry(2029, d) == ""


def test_contracts_page_and_alert_banner():
    tracker.save_state({"u": {"url": "https://x/y.pdf", "college": "Lane CC", "unit": "", "source": "page", "sha256": "1",
                              "bytes": "1", "first_seen": "2026-12-01", "last_changed": "2026-12-01", "last_checked": "2026-12-01", "error": ""}})
    html = c.get("/contracts", auth=AUTH).text
    assert "Lane CC" in html and "LCCEA" in html and "2025-2029" in html and "Alerts" in html
    assert "not in the library" in html
    assert "New or changed contract posted" in c.get("/", auth=AUTH).text
    c.post("/contracts/seen", auth=AUTH)
    assert "New or changed contract posted" not in c.get("/", auth=AUTH).text


PAGES = {"A.pdf": [{"pdf_page": 1, "printed_page": 1, "text": "Article 9 Sick Leave. Employees earn eight (8) hours of sick leave per month."},
                   {"pdf_page": 2, "printed_page": 2, "text": "Article 10 Holidays. There are eleven paid holidays."}]}


def test_search_needs_every_term_and_phrases():
    assert [h["pdf_page"] for h in search.search(PAGES, "sick hours")] == [1]
    assert search.search(PAGES, '"paid holidays"')[0]["pdf_page"] == 2
    assert search.search(PAGES, "sick holidays") == []


def test_answer_checked_only_when_quotes_on_page():
    good = json.dumps({"answer": "Employees earn 8 hours a month.", "cites": [
        {"file": "A.pdf", "pdf_page": 1, "quote": "Employees earn eight (8) hours of sick leave per month."}]})
    r = search.ask("sick leave hours", PAGES, StubLLM([good]))
    assert r["checked"] and r["cites"][0]["found"]
    wrong_page = good.replace('"pdf_page": 1', '"pdf_page": 2')
    assert not search.ask("sick leave hours", PAGES, StubLLM([wrong_page]))["checked"]
    extra_number = good.replace("8 hours", "12 hours")
    r = search.ask("sick leave hours", PAGES, StubLLM([extra_number]))
    assert not r["checked"] and r["unquoted_numbers"] == ["12"]
    assert not search.ask("nothing here at all", PAGES, StubLLM([]))["checked"]


def test_brief_has_cites_and_separate_unchecked_section():
    from docx import Document
    r = c.get("/brief.docx?clause=wage_increase&home=Lane+CC", auth=AUTH)
    assert r.status_code == 200
    text = "\n".join(p.text for p in Document(io.BytesIO(r.content)).paragraphs)
    cells = "\n".join(cell.text for t in Document(io.BytesIO(r.content)).tables for row in t.rows for cell in row.cells)
    assert "Where Lane CC stands" in text and "Not yet checked" in text and "Trend" in text
    assert "PDF page" in cells and "Rank (1 = highest)" in cells
    assert c.get("/brief.docx?clause=nope", auth=AUTH).status_code == 404


def test_scenarios_saved_and_costed_side_by_side():
    assert c.post("/scenarios", data={"name": "Three", "years": "2", "raise1": "3"}, auth=AUTH, follow_redirects=False).status_code == 303
    c.post("/scenarios", data={"name": "Lump", "years": "2", "lump": "1000"}, auth=AUTH)
    assert "Years must be 1 to 6" in c.post("/scenarios", data={"name": "Bad", "years": "9"}, auth=AUTH).text
    assert set(web.saved_scenarios()) == {"Three", "Lump"}
    calls = []
    web.analyzer.census_cost, real = (lambda p, y, lev: calls.append((y, lev)) or {
        "years": [{"year": k, "baseline": 100.0, "scenario": 103.0, "change": 3.0, "ongoing": 3.0, "one_time": 0.0} for k in range(1, y + 1)],
        "missing": {}, "cite": "made-up census"}), web.analyzer.census_cost
    try:
        web.CENSUS["t1"] = {"errors": [], "date": "2026-07-01", "fy": "2026-27", "rows": [], "used": __import__("time").time(), "warnings": []}
        html = c.get("/scenarios?census=t1&s=Three&s=Lump", auth=AUTH).text
    finally:
        web.analyzer.census_cost = real
        web.CENSUS.pop("t1", None)
    assert "Side by side" in html and "Three: cost" in html and "Lump: cost" in html
    # listed by date, then name: Lump before Three
    assert calls[1][1]["raises"] == [{"year": 1, "pct": 3.0, "month": 7}] and calls[0][1]["lumps"][0]["amount"] == 1000.0
    c.post("/scenarios/delete", data={"name": "Lump"}, auth=AUTH)
    assert set(web.saved_scenarios()) == {"Three"}


def test_spring_dated_raise_starts_the_current_fiscal_year():
    assert web.fiscal_years("January 1, 2026") == [2025] and web.fiscal_years("July 1, 2026") == [2026]


def test_range_only_schedule_shows_entry_and_top_but_is_not_ranked():
    from pathlib import Path
    d = Path(web.HERE) / "data"
    sched = web.load_schedules(d / "step_schedules_v2.csv", d / "step_schedules_extra.csv", d / "schedule_fixes.csv")
    f = "Rogue_CC_Classified_OSEA_152_2022_2027.pdf"
    assert sched[f]["pcts"] == [] and sched[f]["typical"] is None          # entry-to-max is not a step
    cost, notes = web.reference_employee(web.load(), f, sched)
    pts = cost["points"]
    assert cost["missing"] == ["median_step_salary"] and pts["median"] is None and pts["step"] is None
    assert (pts["year"], pts["entry"], pts["top"]) == (2026, 47250.0, 61347.0)   # Groups 1-9 x 1,968 hours, middle group 5
    assert "no median step" in notes[0]


def test_swocc_classified_2026_27_annual_schedule():
    from pathlib import Path
    d = Path(web.HERE) / "data"
    sched = web.load_schedules(d / "step_schedules_v2.csv", d / "step_schedules_extra.csv", d / "schedule_fixes.csv")
    cost, notes = web.reference_employee(web.load(), "Southwestern_Oregon_CC_Classified_AFT_3972.pdf", sched)
    pts = cost["points"]
    # Levels E-J, 2026-27 block, x 2,080: entry = median of step 1 (G $18.69, H $19.92), top = median of step 15 (G, H)
    assert (pts["year"], pts["entry"], pts["top"]) == (2026, (38875 + 41434) / 2, (54954 + 58552) / 2)
    assert cost["salary"] == pts["median"]


def test_erb_store_read_incrementally_while_a_download_appends(tmp_path, monkeypatch):
    from contractcomps import erb
    store = tmp_path / "erb.jsonl.gz"
    monkeypatch.setattr(web, "ERB_STORE", store)
    monkeypatch.setattr(web, "_erb_cache", {})
    rec = lambda i: {"kind": "order", "id": str(i), "meta": {}, "url": f"https://x/{i}.pdf",
                     "pages": [{"pdf_page": 1, "printed_page": None, "text": f"order {i}"}]}
    erb.append_store(str(store), rec(1))
    assert len(web._erb_records()) == 1
    erb.append_store(str(store), rec(2))
    good = store.stat().st_size
    with open(store, "ab") as f:          # the download is part-way through writing record 3
        f.write(__import__("gzip").compress(b'{"kind": "order", "id": "3"')[:15])
    assert len(web._erb_records()) == 2 and web._erb_cache["size"] < good
    data = store.read_bytes()[:good]
    store.write_bytes(data)
    erb.append_store(str(store), rec(3))
    assert sorted(r["id"] for r in web._erb_records().values()) == ["1", "2", "3"]
    store.write_bytes(b"")                # store replaced: read again from scratch
    assert web._erb_records() == {}


def test_search_flattens_each_page_once():
    pages = {"A.pdf": [dict(p) for p in PAGES["A.pdf"]]}
    search.search(pages, "sick")
    assert pages["A.pdf"][0]["_low"].startswith("article 9 sick leave")


def test_group_raise_rows_replace_the_all_groups_raise():
    form = {"years": "2", "raise1": "3", "raise1_pt_faculty": "5", "raise2_classified": "2"}
    _, lev = web._levers(lambda k: form.get(k, ""))
    assert lev["raises"] == [{"year": 1, "pct": 3.0, "month": 7, "groups": ["ft_faculty", "classified"]},
                             {"year": 1, "pct": 5.0, "month": 7, "groups": ["pt_faculty"]},
                             {"year": 2, "pct": 2.0, "month": 7, "groups": ["classified"]}]
    assert "for pt_faculty" in web.analyzer.describe(lev, 2)


def test_impact_cards_and_chart():
    res = {"A": {"years": [{"year": 1, "scenario": 1_030_000.0, "change": 30_000.0}, {"year": 2, "scenario": 1_070_000.0, "change": 50_000.0}]}}
    base = {1: 1_000_000.0, 2: 1_020_000.0}
    html = web.impact_cards(base, res) + web.cost_chart(base, res)
    assert "+$80K" in html and "$2.10M total over 2 year(s)" in html and "$2.02M" in html
    assert html.count("<polyline") == 2 and "A, year 2: $1,070,000" in html and "Baseline" in html


def test_every_scenario_field_has_a_tip():
    html = c.get("/scenarios", auth=AUTH).text
    form = html[html.index("New scenario"):]
    import re
    names = set(re.findall(r"name='([a-z0-9_]+)'", form))
    missing = [n for n in names if not re.search(rf"title='[^']+' name='{n}'", form)]
    assert missing == [], missing
    assert form.count("class='tip'") >= 14


def test_census_screen_fields_have_tips():
    html = c.get("/census", auth=AUTH).text
    for k in ("workbook", "snapshot_date", "fiscal_year", "source_report", "census_tab", "rates", "rules"):
        assert web.escape(web.TIPS[k]) in html, k


def test_census_template_download():
    r = c.get("/census/template.xlsx", auth=AUTH)
    assert r.status_code == 200 and r.content[:2] == b"PK" and "Census_Template_blank.xlsx" in r.headers["content-disposition"]
    assert "/census/template.xlsx" in c.get("/census", auth=AUTH).text


def test_bargaining_labels_order_and_new_levers():
    c.post("/scenarios", data={"name": "Counter", "years": "2", "raise1": "2", "side": "college", "round": "1", "date": "2026-02-01",
                               "top_pct": "3", "top_year": "2", "top_group": "classified", "floor": "40000"}, auth=AUTH)
    c.post("/scenarios", data={"name": "Ask", "years": "2", "raise1": "5", "side": "union", "round": "1", "date": "2026-01-13"}, auth=AUTH)
    assert "Date must be YYYY-MM-DD" in c.post("/scenarios", data={"name": "X", "date": "Jan 5"}, auth=AUTH).text
    saved = web.saved_scenarios()
    assert saved["Counter"]["side"] == "college" and saved["Counter"]["date"] == "2026-02-01"
    html = c.get("/scenarios", auth=AUTH).text
    assert html.index("Ask</td>") < html.index("Counter</td>") and "Union round 1 2026-01-13" in html
    _, lev = web._levers(lambda k: str(saved["Counter"].get(k, "")))
    assert lev["new_top"] == [{"year": 2, "pct": 3.0, "groups": ["classified"]}] and lev["floor"] == {"amount": 40000.0, "year": 1}
    for n in ("Counter", "Ask"):
        c.post("/scenarios/delete", data={"name": n}, auth=AUTH)


def test_breakdown_combines_small_classes():
    res = {"A": {"groups": {"U classified": {"employees": 9, "change": 900.0}},
                 "classes": {"U classified C1": {"employees": 7, "change": 700.0}, "U classified C2": {"employees": 2, "change": 200.0}}}}
    html = web.breakdown(res)
    assert "U classified C1" in html and "C2" not in html and "other (groups under 5)" in html and "+200" in html


def test_head_to_head_compares_with_the_college_offer():
    yr = lambda y, s, ch, ot=0.0: {"year": y, "scenario": s, "change": ch, "one_time": ot, "ongoing": ch - ot}
    res = {"Union ask": {"years": [yr(1, 1_050_000.0, 50_000.0), yr(2, 1_100_000.0, 80_000.0)]},
           "Counter": {"years": [yr(1, 1_020_000.0, 20_000.0, 5_000.0), yr(2, 1_040_000.0, 20_000.0)]}}
    ref = web.reference(res, {"Union ask": {"side": "union"}, "Counter": {"side": "college"}})
    html = web.head_to_head(res, ref)
    assert ref == "Counter" and "against <b>Counter</b>" in html and "Cumulative difference over the term</b> vs. Counter" in html
    assert "Difference, year 1</td><td class='num ref'></td><td class='num'><span class='up'>+$30,000" in html
    assert "Cumulative difference through year 1 vs. Counter</td><td class='num ref'></td><td class='num'><b>+$30,000</b>" in html
    assert "Year 1 new cost" in html and "+150.0% higher</span> $50,000" in html and "gap up'>+$90,000" in html and "$5,000" in html
    assert "cost above steps as usual" in html   # no status quo given
    assert html.index(">Counter</th>") < html.index(">Union ask</th>")   # reference is the first column
    assert web.reference(res, {}) == "Counter"   # no sides: the latest dated
    assert web.head_to_head({"Only": res["Counter"]}) == ""


def test_envelope_card_shows_room_or_overage():
    res = {"A": {"years": [{"year": 1, "scenario": 1_030_000.0, "change": 30_000.0}]},
           "B": {"years": [{"year": 1, "scenario": 1_060_000.0, "change": 60_000.0}]}}
    html = web.impact_cards({1: 1_000_000.0}, res, 50_000.0)
    assert "$20K left of $50K (60% used)" in html and "Over the parameters by $10K" in html and "env over" in html
    assert "env" not in web.impact_cards({1: 1_000_000.0}, res).replace("envelope", "")
    assert "Bargaining parameters must be a dollar amount" in c.get("/scenarios?envelope=lots", auth=AUTH).text
    # with the status quo (no steps, no raise) known, the parameters count step movement too
    res["A"]["years"][0]["status_quo"] = 990_000.0
    html = web.impact_cards({1: 1_000_000.0}, {"A": res["A"]}, 50_000.0)
    assert "New cost incl. steps: Y1 +$40K" in html and "$10K left of $50K (80% used)" in html


def test_comparator_card_has_median_home_rank_and_range():
    nums = [5.0, 4.0, 3.0, 2.0, 1.0]
    rank = lambda n: 1 + sum(x > n for x in nums)
    html = web.comparator_card("Raise % · Faculty FT", nums, [({}, 2.0)], rank, "Lane CC")
    assert "Comparator median</div><b>3</b>" in html and "<b>2 <span class='band below'>below</span></b>" in html and "4 of 5" in html
    assert "<rect" in html and "Marked: 2" in html and "Lane CC</div>" in html
    assert "<circle" not in web.range_bar([1.0, 1.0])


def test_saving_over_a_name_keeps_versions_and_restores():
    c.post("/scenarios", data={"name": "Offer", "years": "2", "raise1": "2", "side": "college", "round": "1"}, auth=AUTH)
    c.post("/scenarios", data={"name": "Offer", "years": "2", "raise1": "2.5", "side": "college", "round": "1"}, auth=AUTH)
    c.post("/scenarios", data={"name": "Offer", "years": "2", "raise1": "2.5", "side": "college", "round": "1"}, auth=AUTH)  # unchanged: no new version
    saved = web.saved_scenarios()["Offer"]
    assert saved["raise1"] == "2.5" and [h["raise1"] for h in saved["_history"]] == ["2"]
    html = c.get("/scenarios", auth=AUTH).text
    assert "1 earlier version(s)" in html and "Next round" in html
    assert c.post("/scenarios/restore", data={"name": "Offer", "version": "0"}, auth=AUTH, follow_redirects=False).status_code == 303
    saved = web.saved_scenarios()["Offer"]
    assert saved["raise1"] == "2" and saved["_history"][0]["raise1"] == "2.5"
    assert c.post("/scenarios/restore", data={"name": "Offer", "version": "5"}, auth=AUTH).status_code == 404
    nxt = c.get("/scenarios?start=Offer", auth=AUTH).text
    assert "Filled in from <b>Offer</b>" in nxt and '"round": "2"' in nxt and '"name": "Offer (next round)"' in nxt
    c.post("/scenarios/delete", data={"name": "Offer"}, auth=AUTH)


def test_confidence_and_on_target_band():
    ok, cl = {"final": "ok"}, {"final": "claude_accepted"}
    assert web.confidence([ok, ok]) == 1 and web.confidence([ok] * 5) == 4 and web.confidence([ok] * 4) == 3
    assert web.confidence([cl] * 6) == 2 and web.confidence([ok, ok, ok, cl, cl]) == 3
    assert "Confidence high" in web.confidence_html([ok] * 5) and "5 machine-checked" in web.confidence_html([ok] * 5)
    assert web.band(3.1, 3.0) == "on target" and web.band(2.5, 3.0) == "below" and web.band(3.4, 3.0) == "above"


def test_other_employer_cost_saves_describes_and_validates():
    data = {"name": "PLO", "years": "2", "other1_name": "Employees' share <b>", "other1_value": "0.6", "other1_year": "2",
            "other1_group": "classified", "other2_name": "VEBA", "other2_value": "50", "other2_basis": "per_month"}
    c.post("/scenarios", data=data, auth=AUTH)
    _, lev = web._levers(lambda k: str(web.saved_scenarios()["PLO"].get(k, "")))
    assert [x["line"] for x in lev["other_costs"]] == [{"pct": 0.006}, {"per_fte": 600.0}]
    html = c.get("/scenarios", auth=AUTH).text
    assert "0.6% of pay for classified" in html and "VEBA $600 per 1.0 FTE a year" in html and "share <b>" not in html
    c.post("/scenarios/delete", data={"name": "PLO"}, auth=AUTH)
    for bad in ({"other1_name": "VEBA"}, {"other1_value": "-1"}, {"other1_value": "101"},
                {"other1_name": "A", "other1_value": "1", "other2_name": "A", "other2_value": "1"}):
        assert "ther employer cost" in c.post("/scenarios", data={"name": "Bad", **bad}, auth=AUTH).text.split("Saved scenarios")[0]
    assert "Bad" not in web.saved_scenarios()


def test_census_screen_shows_payroll_taxes_and_who_pays():
    html = c.get("/census", auth=AUTH).text
    assert "paid_leave_oregon\tpct\t0.4\t184500" in html and "TriMet payroll tax" in html and "Does a community college owe it?" in html
