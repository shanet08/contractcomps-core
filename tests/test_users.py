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
