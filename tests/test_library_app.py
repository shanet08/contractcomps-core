"""Library flow end to end in one process: a college submits, the hub matches it against the public copy,
accepts and publishes, and a college copy pulls the release. Runs in a temp folder, never the repo."""
import io, os, shutil
from pathlib import Path
os.environ["CC_PASSWORD"] = "pw"
import pytest
from fastapi.testclient import TestClient
import app as web
from contractcomps import library as lib

c = TestClient(web.app)
AUTH = ("u", "pw")
TEXT = ("Article 26 Salary. Salary schedules shall increase by 3.5% effective July 1, 2026. Employer pays $1,450 per month. "
        "Each faculty member shall be placed on the schedule according to education and years of service, and shall move "
        "one step on the schedule each year on the first day of the fall term unless the agreement provides otherwise.")
RATES_TEXT = "OEBB 2026-27 rates. " + TEXT


def pdf(text):
    canvas = pytest.importorskip("reportlab.pdfgen.canvas")
    buf = io.BytesIO()
    cv, words, y = canvas.Canvas(buf), text.split(), 750
    for i in range(0, len(words), 12):
        cv.drawString(40, y, " ".join(words[i:i + 12]))
        y -= 16
    cv.save()
    return buf.getvalue()


@pytest.fixture
def hub(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    shutil.copy(web.HERE / "manifest.csv", root / "manifest.csv")
    monkeypatch.setattr(web, "HERE", root)
    monkeypatch.setenv("CC_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("CC_HUB", "1")
    monkeypatch.setenv("CC_ADMIN_PASSWORD", "adm")
    monkeypatch.setenv("CC_LIBRARY_TOKENS", "Lane CC=tok1;Rogue CC=tok2")
    return root


def intake(name, data, token="tok1", **kw):
    return c.post("/library/intake", headers={"x-library-token": token},
                  data={"kind": "contract", "unit": "Faculty LCCEA", "plan_year": "2026-27", **kw}, files={"file": (name, data)})


def test_token_routes_need_a_library_token_not_the_password(hub):
    assert intake("a.txt", b"x", token="nope").status_code == 403
    assert c.get("/library/release.zip").status_code == 403
    assert c.get("/library").status_code == 401                     # everything else still needs the password


def test_submit_warns_on_tracked_changes_and_sends_nothing(hub, monkeypatch):
    sent = []
    monkeypatch.setattr(web.httpx, "post", lambda *a, **k: sent.append(1))
    monkeypatch.setattr(lib, "review_flags", lambda name, data: ["it has tracked changes"])
    monkeypatch.setenv("CC_LIBRARY_URL", "https://hub.example")
    r = c.post("/library/submit", data={"kind": "contract"}, files={"file": ("ta.docx", b"PK..")}, auth=AUTH)
    assert "Check before sending: it has tracked changes" in r.text and not sent


def test_match_accept_publish_and_pull(hub, monkeypatch):
    item = intake("lane faculty.txt", TEXT.encode()).json()["id"]
    page = c.get(f"/library/queue/{item}", auth=AUTH).text
    assert "waiting for a public copy" in page

    # a tentative agreement with a different raise is not a match, and can't be accepted by accident
    r = c.post(f"/library/queue/{item}", data={"do": "accept", "admin": "adm", "source_type": "website"},
               files={"public": ("public.pdf", pdf(TEXT.replace("3.5%", "4%")))}, auth=AUTH)
    assert "Not a match" in r.text and not (hub / "library.csv").exists()

    r = c.post(f"/library/queue/{item}", data={"do": "accept", "admin": "adm", "source_type": "board_packet",
                                               "source_url": "BoardDocs item 7.2"},
               files={"public": ("public.pdf", pdf(TEXT))}, auth=AUTH)
    assert "Accepted: stored as pdfs/Lane_CC_Faculty_LCCEA.pdf" in r.text
    reg = (hub / "library.csv").read_text()
    assert "board_packet" in reg and "2026-27" in reg and "extraction pending" in reg
    assert (hub / "manifest.csv").read_text().splitlines()[-1] == "Lane CC,Faculty LCCEA,BoardDocs item 7.2"

    # an update replaces the checkout: the hub's accepted files come back from the data volume
    fresh = hub.parent / "fresh"
    fresh.mkdir()
    shutil.copy(Path(web.__file__).parent / "manifest.csv", fresh / "manifest.csv")
    monkeypatch.setattr(web, "HERE", fresh)
    web._restore_hub()
    web._restore_hub()                                   # a second restart adds no duplicate manifest rows
    assert (fresh / "pdfs" / "Lane_CC_Faculty_LCCEA.pdf").exists() and (fresh / "library.csv").read_text() == reg
    assert (fresh / "manifest.csv").read_text() == (hub / "manifest.csv").read_text()
    monkeypatch.setattr(web, "HERE", hub)

    assert "Published a release" in c.post("/library/publish", data={"admin": "adm"}, auth=AUTH).text
    rel = c.get("/library/release.zip", headers={"x-library-token": "tok2"})
    assert rel.status_code == 200

    # a college copy pulls it
    college = hub.parent / "college"
    college.mkdir()
    monkeypatch.setattr(web, "HERE", college)
    monkeypatch.setenv("CC_LIBRARY_URL", "https://hub.example")
    monkeypatch.setattr(web.httpx, "get", lambda url, **k: type("R", (), {"content": rel.content, "raise_for_status": lambda s: None})())
    assert "Wrong admin password" in c.post("/library/update", data={"admin": "x"}, auth=AUTH).text
    r = c.post("/library/update", data={"admin": "adm"}, auth=AUTH)
    assert "Updated: library as of" in r.text and (college / "pdfs" / "Lane_CC_Faculty_LCCEA.pdf").exists()
    assert "Library as of" in c.get("/library", auth=AUTH).text


def test_rate_rows_are_checked_against_the_public_copy(hub):
    item = intake("rates.txt", b"Employer pays $1,450 per month", kind="rate_sheet").json()["id"]
    rates = "line\tbasis\tvalue\nmedical\tper_month\t1500\n"
    r = c.post(f"/library/queue/{item}", data={"do": "accept", "admin": "adm", "source_type": "statewide", "rates": rates},
               files={"public": ("oebb.pdf", pdf(RATES_TEXT))}, auth=AUTH)
    assert "value 1500 is not in the public copy" in r.text
    r = c.post(f"/library/queue/{item}", data={"do": "accept", "admin": "adm", "source_type": "statewide",
                                               "rates": rates.replace("1500", "1450")}, auth=AUTH)
    assert "Accepted" in r.text
    assert lib.rates_for(hub, "Lane CC")[0] == "2026-27"


def test_census_rates_tab_is_prefilled_from_the_library(hub, monkeypatch):
    lib.add_rates(hub, "Lane CC", "2026-27", "2026-07-01", [{"line": "pers_employer_tier1", "basis": "pct", "value": "22.5"}])
    monkeypatch.setattr(web, "HOME", "Lane CC")
    html = c.get("/census", auth=AUTH).text
    assert "Prefilled from the contract library (Lane CC, plan year 2026-27" in html and "pers_employer_tier1\tpct\t22.5" in html
    monkeypatch.setattr(web, "HOME", "")
    assert "Prefilled" not in c.get("/census", auth=AUTH).text


def test_only_decisions_marked_ok_to_share_reach_other_colleges(hub, monkeypatch, tmp_path):
    from contractcomps import reviews as rv
    shutil.copy(Path(web.__file__).parent / "extractions.csv", hub / "extractions.csv")
    rec = next(r for r in web.load(hub / "extractions.csv") if r["final"] == "ok" and r["college"] == "Lane CC")
    other = next(r for r in web.load(hub / "extractions.csv") if r["final"] == "ok" and r["file"] != rec["file"])
    rogue = next(r for r in web.load(hub / "extractions.csv") if r["final"] == "ok" and r["college"] == "Rogue CC")
    monkeypatch.setattr(web, "HOME", "Lane CC")
    revs = tmp_path / "reviews.csv"
    monkeypatch.setattr(web, "REVIEWS", revs)
    with open(revs, "w", newline="", encoding="utf-8-sig") as fh:
        w = __import__("csv").DictWriter(fh, rv.FIELDS)
        w.writeheader()
        for r, share in ((rec, "yes"), (other, ""), (rogue, "yes")):   # Rogue's contract: Lane can't share it
            w.writerow({"file": r["file"], "clause": r["clause"], "decision": "accept", "quote_fp": rv.fingerprint(r["quote"]),
                        "pdf_page": r["pdf_page"], "reviewer": "Pat Lee", "date": "2026-12-19", "note": "",
                        "quote": r["quote"], "group": r["group"], "share": share})
    assert "1 review decision in this copy is marked" in c.get("/library", auth=AUTH).text

    sent = {}
    def post(url, json=None, headers=None, **k):
        sent.update(json)
        res = c.post("/library/reviews", headers=headers, json=json)
        return type("R", (), {"raise_for_status": lambda s: None, "json": lambda s: res.json()})()
    monkeypatch.setattr(web.httpx, "post", post)
    monkeypatch.setenv("CC_LIBRARY_URL", "https://hub.example")
    monkeypatch.setenv("CC_LIBRARY_TOKEN", "tok1")
    assert "nothing was sent" in c.post("/library/share_reviews", data={"admin": "x"}, auth=AUTH).text
    r = c.post("/library/share_reviews", data={"admin": "adm"}, auth=AUTH)
    assert "Sent 1 decision marked OK to share; the library kept 1." in r.text
    assert [s["file"] for s in sent["rows"]] == [rec["file"]] and "Pat Lee" not in str(sent)
    shared = (hub / rv.SHARED_PATH).read_text()
    assert "Lane CC" in shared and "Pat Lee" not in shared and other["quote"][:40] not in shared

    # the hub refuses a forged quote, a contract it does not hold, and another college's contract
    bad = [dict(sent["rows"][0], quote="made up"), dict(sent["rows"][0], file="nope.pdf")]
    assert c.post("/library/reviews", headers={"x-library-token": "tok1"}, json={"rows": bad}).json() == {"kept": 0}
    assert c.post("/library/reviews", headers={"x-library-token": "tok2"}, json={"rows": sent["rows"]}).json() == {"kept": 0}
    c.post("/library/share_reviews", data={"admin": "adm"}, auth=AUTH)   # the forged send replaced Lane's set; send the real one again

    # another college pulls the release and sees the decision, credited to Lane CC, not to a person's name
    monkeypatch.setattr(web, "REVIEWS", tmp_path / "hub_reviews.csv")   # the hub's own decisions (none) are the central set
    c.post("/library/publish", data={"admin": "adm"}, auth=AUTH)
    rel = c.get("/library/release.zip", headers={"x-library-token": "tok2"}).content
    college = hub.parent / "college"
    college.mkdir()
    lib.apply_release(college, rel)
    monkeypatch.setattr(web, "HERE", college)
    monkeypatch.setattr(web, "REVIEWS", college / "reviews.csv")
    got = next(r for r in web.load(hub / "extractions.csv") if (r["file"], r["clause"], r["group"]) == (rec["file"], rec["clause"], rec["group"]))
    assert got["final"] == "accepted" and web.status_text(got).startswith("Accepted by a reviewer at Lane CC (shared library)")

    # Lane switches it back to private and sends again: withdrawn at the hub
    monkeypatch.setattr(web, "HERE", hub)
    monkeypatch.setattr(web, "REVIEWS", revs)
    rv.set_share(revs, rec["file"], rec["clause"], rec["group"], rv.fingerprint(rec["quote"]), False)
    assert "Sent 0 decisions" in c.post("/library/share_reviews", data={"admin": "adm"}, auth=AUTH).text
    assert "Lane CC" not in (hub / rv.SHARED_PATH).read_text()


def test_central_decisions_travel_neutral_and_each_copy_can_override(hub, monkeypatch, tmp_path):
    from contractcomps import reviews as rv
    import csv as _csv
    shutil.copy(__import__("pathlib").Path(web.__file__).parent / "extractions.csv", hub / "extractions.csv")
    rows = web.load(hub / "extractions.csv")
    from contractcomps.verify import numbers
    rec, fld = next((r, k) for r in rows if r["final"] == "ok" for k in web.field_keys(r["clause"])
                    if isinstance(r["fields"].get(k), (int, float, str)) and numbers(str(r["fields"][k]))
                    and numbers(str(r["fields"][k])) <= numbers(r["quote"]))
    hub_revs = tmp_path / "hub_reviews.csv"
    monkeypatch.setattr(web, "REVIEWS", hub_revs)
    with open(hub_revs, "w", newline="", encoding="utf-8-sig") as fh:
        w = _csv.DictWriter(fh, rv.FIELDS)
        w.writeheader()
        w.writerow({"file": rec["file"], "clause": rec["clause"], "decision": "accept", "quote_fp": rv.fingerprint(rec["quote"]),
                    "pdf_page": rec["pdf_page"], "reviewer": "Shane", "date": "2026-12-20", "quote": rec["quote"], "group": rec["group"]})
    c.post("/library/publish", data={"admin": "adm"}, auth=AUTH)
    rel = c.get("/library/release.zip", headers={"x-library-token": "tok2"}).content
    assert b"Shane" not in __import__("zipfile").ZipFile(io.BytesIO(rel)).read(rv.CENTRAL_PATH)

    # a college copy: central decision shows neutral, with no name
    college = hub.parent / "college"
    college.mkdir()
    lib.apply_release(college, rel)
    shutil.copy(hub / "extractions.csv", college / "extractions.csv")
    monkeypatch.setattr(web, "HERE", college)
    monkeypatch.setattr(web, "REVIEWS", tmp_path / "college_data" / "reviews.csv")
    (tmp_path / "college_data").mkdir()
    users = __import__("contractcomps.users", fromlist=["x"])
    monkeypatch.setenv("CC_DATA", str(tmp_path / "college_data"))
    users.set_user("Pat Lee", "long-password-1", "reviewer")
    auth = ("Pat Lee", "long-password-1")
    find = lambda: next(r for r in web.load(college / "extractions.csv")
                        if (r["file"], r["clause"], r["group"]) == (rec["file"], rec["clause"], rec["group"]))
    got = find()
    assert got["final"] == "accepted" and web.status_text(got) == "Centrally reviewed on 2026-12-20"
    page = c.get(f"/?clause={rec['clause']}&view=records", auth=auth).text
    assert "Change on this copy" in page

    ids = {"file": rec["file"], "clause": rec["clause"], "group": rec["group"], "back": "/"}
    count = rec["fields"][fld]
    # a correction must be in the quote
    assert c.post("/review", data=dict(ids, decision="correct", field=fld, value="9797", note="x"), auth=auth).status_code == 400
    res = c.post("/review", data=dict(ids, decision="correct", field=fld, value=str(count), note="same, as a check"), auth=auth)
    assert res.status_code == 200, res.text[:300]   # redirect followed
    got = find()
    assert got["decision_source"] == "local" and got["central_now"] == "accepted 2026-12-20" and not got.get("central_changed")
    assert "Go back to the central version" in c.get(f"/?clause={rec['clause']}&view=records", auth=auth).text

    # the central version changes later: flagged, not replaced
    cp = college / rv.CENTRAL_PATH
    text = cp.read_text(encoding="utf-8").replace(",accept,", ",reject,").replace("2026-12-20", "2026-12-21")
    cp.write_text(text, encoding="utf-8")
    got = find()
    assert got["decision_source"] == "local" and got["central_changed"] and got["final"] == "accepted"

    # go back to the central version
    c.post("/review/undo", data=dict(ids, quote_fp=rv.fingerprint(rec["quote"])), auth=auth)
    got = find()
    assert got["decision_source"] == "central" and got["final"] == "rejected"
