"""Shared public library: submission vs public copy, review warnings, and releases that carry public files only."""
import io, json, zipfile
import pytest
from contractcomps import library as lib

PUB = [{"pdf_page": 1, "text": "Article 26. Salary schedules shall increase by 3.5% effective July 1, 2026."},
       {"pdf_page": 2, "text": "Employer pays $1,450.00 per month toward medical."}]


def test_same_words_on_different_pages_match():
    sub = [{"pdf_page": 1, "text": PUB[0]["text"] + " " + PUB[1]["text"]}]
    r = lib.compare("contract", sub, PUB)
    assert r["match"] and r["ratio"] == 1


def test_tentative_agreement_with_a_different_number_does_not_match():
    ta = [{"pdf_page": 1, "text": PUB[0]["text"].replace("3.5%", "4%") + " " + PUB[1]["text"]}]
    r = lib.compare("contract", ta, PUB)
    assert not r["match"] and r["missing_numbers"] == ["4"] and any("4" in a for a, b in r["diffs"])


def test_rate_sheet_matches_by_numbers():
    sub = [{"pdf_page": 1, "text": "Medical employer share 1,450.00 monthly"}]
    assert lib.compare("rate_sheet", sub, PUB)["match"]
    assert not lib.compare("rate_sheet", [{"pdf_page": 1, "text": "Medical 1,500.00"}], PUB)["match"]


def test_check_rates_finds_values_on_the_public_copy():
    rows = [{"line": "medical", "value": "1450", "wage_cap": ""}, {"line": "dental", "value": "88.10"}]
    assert lib.check_rates(rows, PUB) == ["row 2 (dental): value 88.10 is not in the public copy"]


def test_tracked_changes_are_flagged():
    import docx
    buf = io.BytesIO()
    docx.Document().save(buf)
    z_in = zipfile.ZipFile(io.BytesIO(buf.getvalue()))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for n in z_in.namelist():
            data = z_in.read(n)
            if n == "word/document.xml":
                data = data.replace(b"<w:body>", b"<w:body><w:p><w:ins w:id=\"1\" w:author=\"x\"><w:r><w:t>new</w:t></w:r></w:ins></w:p>")
            z.writestr(n, data)
    assert lib.review_flags("ta.docx", out.getvalue()) == ["it has tracked changes"]
    assert lib.review_flags("clean.docx", buf.getvalue()) == []


def test_release_round_trip_and_refusals(tmp_path):
    hub, college = tmp_path / "hub", tmp_path / "college"
    (hub / "data").mkdir(parents=True)
    (hub / "extractions.csv").write_text("file\n")
    (hub / "data" / "library_rates.csv").write_text("college\n")
    (hub / "census_secret.csv").write_text("never")                 # not a library file: left out
    data, v = lib.build_release(hub)
    assert set(v["files"]) == {"extractions.csv", "data/library_rates.csv"}
    college.mkdir()
    assert lib.apply_release(college, data) == v["date"] == lib.version(college)
    assert (college / "data" / "library_rates.csv").read_text() == "college\n"

    bad = io.BytesIO()
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("app.py", "evil")
        z.writestr("version.json", json.dumps({"date": "x", "files": {"app.py": "0"}}))
    with pytest.raises(ValueError):
        lib.apply_release(college, bad.getvalue())
    assert not (college / "app.py").exists()


def test_rates_prefill_takes_the_latest_plan_year(tmp_path):
    lib.add_rates(tmp_path, "Lane CC", "2025-26", "2025-07-01", [{"line": "pers_employer_tier1", "basis": "pct", "value": "20"}])
    lib.add_rates(tmp_path, "Lane CC", "2026-27", "2026-07-01", [{"line": "pers_employer_tier1", "basis": "pct", "value": "22"}])
    year, text = lib.rates_for(tmp_path, "Lane CC")
    assert year == "2026-27" and text.splitlines()[1].startswith("pers_employer_tier1\tpct\t22")
    assert lib.rates_for(tmp_path, "Other CC") == (None, "")
