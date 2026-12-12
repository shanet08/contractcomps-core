"""Admin screen: provider and key storage, spending cap, usage log, and a planted key that must never
appear in a page, a stored file or an error message."""
import json
import os
os.environ["CC_PASSWORD"] = "pw"
import pytest
from fastapi.testclient import TestClient
import app as web
from contractcomps import instance
from contractcomps.llm import StubLLM

c = TestClient(web.app)
AUTH = ("u", "pw")
PLANTED = "zz-PLANTED-0123456789abcdef"       # not key-shaped, so only exact-key redaction can catch it


@pytest.fixture(autouse=True)
def copy(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_DATA", str(tmp_path))
    monkeypatch.setenv("CC_SECRET_KEY", "host-secret")
    monkeypatch.setenv("CC_ADMIN_PASSWORD", "adm")
    yield tmp_path
    web.LLM = None


def save(**kw):
    data = {"provider": "openai", "model": "", "key": PLANTED, "cap": "25", "admin": "adm", "do": "save", **kw}
    return c.post("/admin", data=data, auth=AUTH)


def everything(tmp):
    return "".join(p.read_text(errors="replace") for p in tmp.iterdir() if p.is_file())


def test_admin_is_off_without_its_password(monkeypatch):
    monkeypatch.delenv("CC_ADMIN_PASSWORD")
    assert c.get("/admin", auth=AUTH).status_code == 404


def test_wrong_admin_password_changes_nothing(copy):
    assert "nothing changed" in save(admin="no").text
    assert instance.settings() == {}


def test_planted_key_is_stored_encrypted_and_never_shown(copy):
    r = save()
    assert "Saved." in r.text and "ending in cdef" in r.text and PLANTED not in r.text
    assert PLANTED not in c.get("/admin", auth=AUTH).text
    assert PLANTED not in everything(copy)
    assert instance._key(instance.settings()) == PLANTED and instance.settings()["model"] == "gpt-6.2-sol"
    save(key="")                                                  # blank keeps the key
    assert instance._key(instance.settings()) == PLANTED
    save(key="", provider="google")                               # a key belongs to one provider
    assert "key_enc" not in instance.settings()


def test_no_host_secret_means_no_key_stored(copy, monkeypatch):
    monkeypatch.delenv("CC_SECRET_KEY")
    assert "CC_SECRET_KEY is not set" in save().text and PLANTED not in everything(copy)


def test_errors_and_usage_log_never_carry_the_key(copy):
    save()

    class Leaky(StubLLM):
        def complete(self, system, user):
            raise RuntimeError(f"401 Incorrect API key provided: {PLANTED} / sk-proj-abcdefghij")
    web.LLM = Leaky([])
    r = save(key="", do="test")
    assert "test call failed" in r.text and PLANTED not in r.text and "sk-proj-abcdefghij" not in r.text
    assert PLANTED not in everything(copy)
    rows = instance.usage_rows()
    assert [r["purpose"] for r in rows] == ["admin test"] and set(rows[0]) == set(instance.FIELDS)


def test_cap_blocks_the_call_before_it_is_made(copy):
    instance.save("anthropic", "", "", 1)
    instance.log("anthropic", "claude-opus-5-5", "counter drafts", 300_000, 0)    # $1.20
    called = []

    class Spy(StubLLM):
        def complete(self, system, user):
            called.append(1)
            return "x"
    with pytest.raises(instance.CapReached):
        instance.get_llm("counter drafts", Spy([])).complete("s", "u")
    assert not called and len(instance.usage_rows()) == 1


def test_calls_are_logged_with_tokens(copy):
    m = StubLLM(["ok"])
    m.model, m.last_usage = "claude-sonnet-5-5", (1000, 100)
    assert instance.get_llm("counter drafts", m).complete("s", "u") == "ok"
    row = instance.usage_rows()[-1]
    assert (row["tokens_in"], row["tokens_out"], row["est_usd"]) == ("1000", "100", "0.0030")
