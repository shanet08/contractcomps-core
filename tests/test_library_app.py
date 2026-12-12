"""Library flow end to end in one process: a college submits, the hub matches it against the public copy,
accepts and publishes, and a college copy pulls the release. Runs in a temp folder, never the repo."""
import io, os, shutil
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
