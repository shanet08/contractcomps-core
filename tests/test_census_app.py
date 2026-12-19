"""Census screens: load by paste, reconciliation, analyzer costing, forget, passphrase, and the sentinel scan
(nothing from the census lands on disk or in a log). All rows are made up."""
import io
import logging
import os
import tempfile
os.environ["CC_PASSWORD"] = "pw"
from pathlib import Path
from fastapi.testclient import TestClient
import app as web
from contractcomps import census as cs

c = TestClient(web.app)
AUTH = ("u", "pw")
PLAN = ("Moda Medical Plan 1", "Dental Premier Plan 1", "Opal Vision")
SENTINEL_SALARY, SENTINEL_RATE = "51234", "1234.5"


def census_text():
    rows = ["\t".join(cs.FIELDS)]
    for k, (step, sal, off) in enumerate([(1, "30647", ""), (3, "31979", ""), (5, "33368", ""), (19, "44944", ""),
                                          (19, "44944", ""), (7, SENTINEL_SALARY, "Y")]):
        v = {"row_code": f"r{k}", "unit": "LCCEF", "group": "classified", "level": "3", "payroll_step": str(step),
             "off_schedule": off, "pay_basis": "12_month", "fte": "1", "annual_base_salary": sal, "benefit_eligible": "Y",
             "medical_plan": PLAN[0], "dental_plan": PLAN[1], "vision_plan": PLAN[2], "coverage_tier": "family",
             "pers_tier": "opsrp", "status": "active"}
        rows.append("\t".join(v.get(f, "") for f in cs.FIELDS))
    v = {"row_code": "p1", "unit": "LCCEA", "group": "pt_faculty", "pay_basis": "hourly", "fte": "0.4", "annual_base_salary": "1",
         "pt_annual_units": "37", "pt_rate": SENTINEL_RATE, "benefit_eligible": "N", "coverage_tier": "waived", "pers_tier": "opsrp"}
    rows.append("\t".join(v.get(f, "") for f in cs.FIELDS))
    return "\n".join(rows)


RATES = "line\tbasis\tvalue\npers_employer_opsrp\tpct\t20\npers_pickup\tpct\t6\nmedicare\tpct\t1.45"
RULES = ("unit\tgroup\tpayroll_steps_per_year\tsteps_land\ttop_payroll_step\n"
         "LCCEF\tclassified\t2\tjuly_1\t19\nLCCEA\tpt_faculty\t0\tjuly_1\t0")


def load():
    web.CENSUS.clear()
    r = c.post("/census", data={"census": census_text(), "rates": RATES, "rules": RULES, "snapshot_date": "2026-10-01",
                                "fiscal_year": "2026-27", "source_report": "made-up test census"},
               files={"x": ("", b"")}, auth=AUTH, follow_redirects=False)
    assert r.status_code == 303, r.text[:800]
    (p,) = web.CENSUS.values()
    return p


def snapshot_files(*dirs):
    out = {}
    for d in dirs:
        for f in Path(d).rglob("*"):
            try:
                if f.is_file() and f.stat().st_size < 50_000_000:
                    out[f] = f.stat().st_mtime
            except OSError:
                pass
    return out


def test_load_reconcile_cost_forget_and_nothing_on_disk_or_in_logs(caplog):
    caplog.set_level(logging.DEBUG)
    dirs = (web.HERE, tempfile.gettempdir())
    before = snapshot_files(*dirs)
    p = load()
    assert not p["errors"], p["errors"]
    html = c.get("/census", auth=AUTH).text
    assert "Ready to cost" in html and "LCCEF classified" in html and "made-up test census" in html
    assert "51,234" not in html and SENTINEL_SALARY not in html and "fewer than 5" in html    # PT group of 1 noted
    # analyzer: pre-filled from the proposal, costed only on Cost
    r = c.post("/analyze", data={"proposal_text": "26.1 All salary schedules shall increase by 4.5% effective July 1, 2027. "
                                                  "26.3 Employees shall receive a one-time payment of $1,500 on ratification.",
                                 "proposal_name": "Art 26 test", "kind": "classified", "home": "Lane CC"},
               files={"x": ("", b"")}, auth=AUTH, follow_redirects=False)
    token = r.headers["location"].rsplit("/", 1)[1]
    page = c.get(f"/analyze/{token}", auth=AUTH).text
    assert "name='raise1' size='4' value='4.5'" in page and "name='lump' size='7' value='1500'" in page
    assert "formaction='/scenarios'" in page and "value='Art 26 test'" in page   # save the levers as a scenario
    assert "Cost against the employee census" in page and "census_cost" not in web.REPORTS[token]
    cid = next(iter(web.CENSUS))
    r = c.post(f"/analyze/{token}/census", data={"census": cid, "years": "2", "raise2": "4.5", "lump": "1500", "lump_year": "1"},
               auth=AUTH, follow_redirects=False)
    assert r.status_code == 303
    cz = web.REPORTS[token]["census_cost"]
    assert cz["years"][0]["ongoing"] == 0 and cz["years"][0]["one_time"] > 1500 * 6
    assert cz["years"][1]["ongoing"] > 0 and "fingerprint" in cz["cite"] and "year 2 raise 4.5%" in cz["cite"]
    assert "With proposal" in c.get(f"/analyze/{token}", auth=AUTH).text
    docx = c.get(f"/analyze/{token}/report.docx", auth=AUTH).content
    import docx as d
    text = "\n".join(x.text for t in d.Document(io.BytesIO(docx)).tables for row in t.rows for x in row.cells)
    assert "Cost against the employee census" in "\n".join(x.text for x in d.Document(io.BytesIO(docx)).paragraphs)
    assert "With proposal" in text
    assert "other (groups under 5)" in text and "LCCEA pt_faculty" not in text
    # sentinel scan: no new or changed file anywhere here or in temp holds a census value; no log line either
    after = snapshot_files(*dirs)
    for f, m in after.items():
        if before.get(f) != m:
            data = f.read_bytes()
            assert SENTINEL_SALARY.encode() not in data and SENTINEL_RATE.encode() not in data, f
    logs = "\n".join(r.getMessage() for r in caplog.records)
    assert SENTINEL_SALARY not in logs and SENTINEL_RATE not in logs
    # forget
    c.post(f"/census/{cid}/forget", auth=AUTH)
    assert web.CENSUS == {} and "Census as of" not in c.get("/census", auth=AUTH).text


def test_extra_column_is_refused_and_parse_errors_hide_values():
    web.CENSUS.clear()
    text = census_text().replace("row_code", "name\trow_code", 1)
    c.post("/census", data={"census": text, "rates": RATES, "rules": RULES, "snapshot_date": "2026-10-01",
                            "fiscal_year": "2026-27"}, files={"x": ("", b"")}, auth=AUTH)
    (p,) = web.CENSUS.values()
    assert p["rows"] == [] and "Remove these columns" in p["errors"][0]
    html = c.get("/census", auth=AUTH).text
    assert "Not ready" in html and SENTINEL_SALARY not in html
    web.CENSUS.clear()


def test_costing_passphrase_gate():
    os.environ["CC_COSTING_PASSWORD"] = "secret"
    try:
        web.COST_SESSIONS.clear()
        assert "costing passphrase" in c.get("/census", auth=AUTH).text
        assert c.post("/census", data={"census": "x"}, files={"x": ("", b"")}, auth=AUTH).status_code == 403
        assert "Wrong passphrase" in c.post("/census/unlock", data={"passphrase": "no"}, auth=AUTH).text
        r = c.post("/census/unlock", data={"passphrase": "secret"}, auth=AUTH, follow_redirects=False)
        assert r.status_code == 303 and "Load an employee census" in c.get("/census", auth=AUTH).text
    finally:
        os.environ.pop("CC_COSTING_PASSWORD")
        c.cookies.clear()

