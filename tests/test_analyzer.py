import io
import json
import os
os.environ["CC_PASSWORD"] = "pw"
from pathlib import Path
from fastapi.testclient import TestClient
import analyzer
import app as web
from contractcomps.llm import StubLLM

c = TestClient(web.app)
AUTH = ("u", "pw")
PROPOSAL = ("Article 26 Salary. 26.1 All salary schedules shall increase by 4.5% effective July 1, 2026. "
            "26.2 Either party may reopen any article in the second year. "
            "26.3 Employees shall receive a one-time payment of $1,500 on ratification.")
PRIOR = "Article 26 Salary. 26.1 All salary schedules shall increase by 3% effective July 1, 2026."


def post(**extra):
    data = {"proposal_text": PROPOSAL, "proposal_name": "2026.03.02 - Art 26 Salary - Union Proposal",
            "prior_text": PRIOR, "prior_name": "2026.02.09 - Art 26 Salary - Union Proposal",
            "kind": "faculty", "home": web.load()[0]["college"], **extra}
    return c.post("/analyze", data=data, files={"x": ("", b"")}, auth=AUTH, follow_redirects=False)


def token():
    r = post()
    assert r.status_code == 303, r.text[:500]
    return r.headers["location"].rsplit("/", 1)[1]


def test_report_has_all_five_sections_with_cites():
    before = sorted(p.name for p in Path(web.HERE).iterdir())
    html = c.get(f"/analyze/{token()}", auth=AUTH).text
    assert sorted(p.name for p in Path(web.HERE).iterdir()) == before      # nothing written next to the app
    for h in ("1. What changed", "2. What it costs", "3. How it compares", "4. Risk flags", "5. Counter options"):
        assert h in html
    assert "<del>3%</del>" in html and "<ins>4.5" in html            # redline against the prior version
    assert "Union proposal" in html and "2026-02-09" in html               # history rows from file names
    assert "open ended reopener" in html
    assert "Wage increase averages" in html and "PDF page" in html          # comparison rows carry page cites
    assert "one paid model call" in html


def test_word_export_has_footnotes():
    r = c.get(f"/analyze/{token()}/report.docx", auth=AUTH)
    assert r.status_code == 200 and r.content[:2] == b"PK"
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert "word/footnotes.xml" in z.namelist() and b"PDF page" in z.read("word/footnotes.xml")


def test_counters_need_the_box_ticked_and_cites_are_checked():
    t = token()
    calls = []

    class Spy(StubLLM):
        def complete(self, system, user):
            calls.append(user)
            return super().complete(system, user)

    comps = __import__("phase4").comparators(["wage_increase"])
    q = comps[0]
    reply = {"options": [{"title": "Closer", "language": "...", "rationale": "...",
                          "borrowed": [{"contract": q["contract"], "pdf_page": int(q["pdf_page"]), "quote": q["quote"][:60]}]}]}
    web.LLM = Spy([json.dumps(reply)])
    try:
        c.post(f"/analyze/{t}/counters", data={"terms": "wage_increase"}, auth=AUTH)
        assert not calls and "Tick the box" in c.get(f"/analyze/{t}", auth=AUTH).text
        c.post(f"/analyze/{t}/counters", data={"terms": "wage_increase", "confirm": "yes"}, auth=AUTH)
        html = c.get(f"/analyze/{t}", auth=AUTH).text
        assert len(calls) == 1 and "Option 1: Closer" in html and "cites checked" in html
        assert "1 of 1 borrowed quote(s) found on their cited page" in html
    finally:
        web.LLM = None



def test_no_key_mode_makes_no_call_and_checks_the_pasted_reply():
    t = token()
    calls = []

    class Spy(StubLLM):
        def complete(self, system, user):
            calls.append(user)
            return "{}"
    web.LLM = Spy([])
    try:
        c.post(f"/analyze/{t}/counters", data={"terms": "wage_increase", "mode": "prompt"}, auth=AUTH)
        html = c.get(f"/analyze/{t}", auth=AUTH).text
        assert not calls and "Paste this into your chatbot" in html and "Return JSON only" in html
        c.post(f"/analyze/{t}/counters/paste", data={"reply": "Sure! Here are some ideas."}, auth=AUTH)
        assert "no options in the requested JSON" in c.get(f"/analyze/{t}", auth=AUTH).text
        q = __import__("phase4").comparators(["wage_increase"])[0]
        reply = {"options": [
            {"title": "Borrowed", "language": "...", "rationale": "...",
             "borrowed": [{"contract": q["contract"], "pdf_page": int(q["pdf_page"]), "quote": q["quote"][:60]}]},
            {"title": "Invented", "language": "...", "rationale": "...",
             "borrowed": [{"contract": q["contract"], "pdf_page": int(q["pdf_page"]), "quote": "salaries shall double every year forever"}]}]}
        c.post(f"/analyze/{t}/counters/paste", data={"reply": "Here you go:\n" + json.dumps(reply)}, auth=AUTH)
        html = c.get(f"/analyze/{t}", auth=AUTH).text
        assert not calls and "cites checked" in html and "citation not on page" in html
    finally:
        web.LLM = None

def test_bad_inputs():
    assert c.get("/analyze/nope", auth=AUTH).status_code == 404
    assert "Upload the proposal or paste" in post(proposal_text="").text
    assert post(home="Nowhere CC").status_code == 404
    r = c.post("/analyze", data={"kind": "faculty", "home": "Lane CC"},
               files={"proposal": ("p.exe", b"MZ")}, auth=AUTH)
    assert "upload a .docx, .pdf or .txt" in r.text


def test_docx_upload_read_in_memory():
    import docx
    d, buf = docx.Document(), io.BytesIO()
    d.add_paragraph(PROPOSAL)
    d.save(buf)
    assert "reopen any article" in analyzer.read_upload("p.docx", buf.getvalue())[0]["text"]


def test_article_text_stops_at_next_article():
    pages = [{"pdf_page": 1, "printed_page": 1, "text": "Article 1 Recognition\nThe College recognizes the Association."},
             {"pdf_page": 2, "printed_page": 2, "text": "Article 2 Salary\n2.1 Raises are 3%.\nArticle 3 Leave\nSick leave."}]
    text, first, title = analyzer.article_text(pages, 2)
    assert "Raises are 3%" in text and "Sick leave" not in text and first["pdf_page"] == 2 and title == "Salary"
    assert analyzer.article_text(pages, 9) is None


def test_costing_picks_the_article_sheet():
    import pytest
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    wb.active.title = "Summary"
    ws = wb.create_sheet("Art 26 Salary")
    ws.append(["Proposal costs, made-up numbers"])
    ws.append(["Item", "Type", "Cost", "FTE", "Reference", "Notes", "Previous cost"])
    ws.append(["4.5% COLA", "Ongoing", "$450,000", None, "26.1", None, 300000])
    ws.append(["Ratification bonus", "One-time", 120000, None, "26.3", None, 0])
    ws.append(["Total", None, 570000])
    buf = io.BytesIO()
    wb.save(buf)
    got = analyzer.costing(buf.getvalue(), article="Article 26")
    assert got["sheet"] == "Art 26 Salary" and got["totals"]["cost"] == 570000 and got["totals"]["change"] == 270000
    assert got["totals"]["one_time"] == 120000
    assert "Pick the article's sheet" in analyzer.costing(buf.getvalue(), sheet="nope")["error"]


def test_trace_lists_the_steps_behind_the_report():
    html = c.get(f"/analyze/{token()}", auth=AUTH).text
    i = html.index("How this was found")
    trace = html[i:html.index("</details>", i)]
    assert "Read the proposal</b>: 1 page(s)" in trace and "Compared with an earlier version</b>: 2026.02.09" in trace
    assert "Recognized what it is about</b>: Wage increase" in trace and "contract record(s)" in trace
    assert "Checked the risk rules" in trace and "matched" in trace and "no costing workbook given" in trace


def test_precedent_picker_and_use_or_set_aside():
    t = token()
    html = c.get(f"/analyze/{t}", auth=AUTH).text
    assert "Precedent</b>:" in html and "name='precedent'" in html
    comps = __import__("phase4").comparators(["wage_increase"])
    files = sorted({q["contract"] for q in comps})
    seen = []

    class Spy(StubLLM):
        def complete(self, system, user):
            seen.append(user)
            q = next(x for x in comps if x["contract"] == files[0])
            return json.dumps({"options": [{"title": "Closer", "language": "All salary schedules shall increase by 3% effective July 1, 2026.",
                                            "rationale": "...", "borrowed": [{"contract": q["contract"], "pdf_page": int(q["pdf_page"]), "quote": q["quote"][:60]}]}]})
    web.LLM = Spy([])
    try:
        data = {"terms": "wage_increase", "confirm": "yes", "shown_precedent": files, "precedent": files[:1]}
        c.post(f"/analyze/{t}/counters", data=data, auth=AUTH)
    finally:
        web.LLM = None
    assert len(seen) == 1 and all(f not in seen[0] for f in files[1:] if f not in files[0])   # unticked contracts not sent
    html = c.get(f"/analyze/{t}", auth=AUTH).text
    assert "Changes from the proposal (tracked)" in html and "<del>4.5 %</del> <ins>3%</ins>" in html
    c.post(f"/analyze/{t}/counters/decide", data={"option": "1", "decision": "use"}, auth=AUTH)
    assert "Using this</span>" in c.get(f"/analyze/{t}", auth=AUTH).text
    c.post(f"/analyze/{t}/counters/decide", data={"option": "1", "decision": "aside"}, auth=AUTH)
    assert "panel aside" in c.get(f"/analyze/{t}", auth=AUTH).text
    assert c.post(f"/analyze/{t}/counters/decide", data={"option": "9", "decision": "use"}, auth=AUTH).status_code == 404
