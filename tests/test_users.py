"""Named sign-ins and in-app review: the signed-in reviewer's name goes on the decision."""
import csv
import os
os.environ["CC_PASSWORD"] = "pw"
import pytest
from fastapi.testclient import TestClient
import app as web
from contractcomps import users

c = TestClient(web.app)


@pytest.fixture(autouse=True)
def copy(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_DATA", str(tmp_path))
    monkeypatch.setenv("CC_ADMIN_PASSWORD", "adm")
    monkeypatch.setattr(web, "REVIEWS", tmp_path / "reviews.csv")
    yield tmp_path


def test_named_users_replace_the_shared_password():
    assert c.get("/", auth=("anyone", "pw")).status_code == 200
    users.set_user("Pat Lee", "long-password-1", "reviewer")
    assert c.get("/", auth=("anyone", "pw")).status_code == 401
    assert c.get("/", auth=("Pat Lee", "wrong-password")).status_code == 401
    assert c.get("/", auth=("Pat Lee", "long-password-1")).status_code == 200
    assert "long-password-1" not in (web.instance.data_dir() / "users.json").read_text()
    for bad in (("x", "long-password-1", "reviewer"), ("Claude", "long-password-1", "reviewer"),
                ("Pat", "short", "reviewer"), ("Pat", "long-password-1", "boss")):
        with pytest.raises(ValueError):
            users.set_user(*bad)


def test_reviewer_confirms_a_record_under_their_name(copy):
    users.set_user("Pat Lee", "long-password-1", "reviewer")
    users.set_user("Sam Roe", "long-password-2", "viewer")
    r = next(x for x in web.load() if x["final"] == "ok" and x["clause"] == "holidays")
    url = f"/?clause=holidays&view=records"
    assert "confirmed by Pat Lee" in c.get(url, auth=("Pat Lee", "long-password-1")).text
    assert "confirmed by" not in c.get(url, auth=("Sam Roe", "long-password-2")).text
    form = {"file": r["file"], "clause": r["clause"], "group": r["group"], "decision": "accept", "back": "//evil"}
    assert c.post("/review", data=form, auth=("Sam Roe", "long-password-2")).status_code == 403
    assert c.post("/review", data=dict(form, decision="reject"), auth=("Pat Lee", "long-password-1")).status_code == 400
    res = c.post("/review", data=form, auth=("Pat Lee", "long-password-1"), follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"] == "/peers"
    row = list(csv.DictReader(open(copy / "reviews.csv", encoding="utf-8-sig")))[-1]
    assert row["reviewer"] == "Pat Lee" and row["decision"] == "accept" and row["file"] == r["file"]
    now = next(x for x in web.load() if (x["file"], x["clause"], x["group"]) == (r["file"], r["clause"], r["group"]))
    assert now["final"] == "accepted" and web.status_text(now).startswith("Accepted by Pat Lee on ")
    assert c.post("/review", data=form, auth=("Pat Lee", "long-password-1")).status_code == 404   # already decided


def test_admin_adds_and_removes_users():
    base = {"name": "Pat Lee", "password": "long-password-1", "role": "reviewer", "do": "save"}
    assert "Wrong admin password" in c.post("/admin/users", data=dict(base, admin="no"), auth=("u", "pw")).text
    assert "Saved Pat Lee" in c.post("/admin/users", data=dict(base, admin="adm"), auth=("u", "pw")).text
    auth = ("Pat Lee", "long-password-1")
    assert "Pat Lee" in c.get("/admin", auth=auth).text
    c.post("/admin/users", data=dict(base, admin="adm", do="remove"), auth=auth)
    assert users.load() == {}


def test_decisions_are_private_unless_marked_and_can_be_switched_back(copy, monkeypatch):
    users.set_user("Pat Lee", "long-password-1", "reviewer")
    auth = ("Pat Lee", "long-password-1")
    a, b = [x for x in web.load() if x["final"] == "ok" and x["clause"] == "holidays"][:2]
    theirs = next(x for x in web.load() if x["final"] == "ok" and x["clause"] == "holidays" and x["college"] != a["college"])
    monkeypatch.setattr(web, "HOME", a["college"])
    page = c.get("/?clause=holidays&view=records", auth=auth).text
    assert web.SHARE_LABEL in page and "what goes where" in page
    form = lambda r, **kw: {"file": r["file"], "clause": r["clause"], "group": r["group"], "decision": "accept", "back": "/", **kw}
    c.post("/review", data=form(a), auth=auth)
    c.post("/review", data=form(b, share="yes"), auth=auth)
    shared = web.rv.shareable(copy / "reviews.csv")
    assert [s["file"] for s in shared] == [b["file"]] and "reviewer" not in shared[0]
    now = {(x["file"], x["group"]): x for x in web.load() if x["clause"] == "holidays"}
    assert now[(a["file"], a["group"])]["share"] == "" and now[(b["file"], b["group"])]["share"] == "yes"
    page = c.get("/?clause=holidays&view=records", auth=auth).text
    assert "Keep private" in page and "Mark OK to share" in page
    # the reviewer changes their mind: keep it private after all
    nb = now[(b["file"], b["group"])]
    res = c.post("/review/share", data={"file": nb["file"], "clause": "holidays", "group": nb["group"],
                                        "quote_fp": nb["quote_fp"], "share": "", "back": "/"}, auth=auth, follow_redirects=False)
    assert res.status_code == 303 and web.rv.shareable(copy / "reviews.csv") == []
    # another college's contract: no share box, and a forged share is ignored or refused
    c.post("/review", data=form(theirs, share="yes"), auth=auth)
    assert web.rv.shareable(copy / "reviews.csv") == []
    nt = next(x for x in web.load() if (x["file"], x["clause"], x["group"]) == (theirs["file"], "holidays", theirs["group"]))
    assert c.post("/review/share", data={"file": nt["file"], "clause": "holidays", "group": nt["group"],
                                         "quote_fp": nt["quote_fp"], "share": "yes"}, auth=auth).status_code == 400
    assert "another college's contract" in c.get("/?clause=holidays&view=records", auth=auth).text
    assert c.post("/review/share", data={"file": "x.pdf", "clause": "holidays", "group": "", "quote_fp": "0", "share": ""},
                  auth=auth).status_code == 404
