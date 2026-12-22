"""ERB library: table parsing, text-only store, search hookup. Made-up rows shaped like the ERB's public tables."""
import gzip, os
os.environ["CC_PASSWORD"] = "pw"
import pytest
from fastapi.testclient import TestClient
import app as web
from contractcomps import erb

ROWS = """<?xml version="1.0"?><soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>
<GetListItemsResponse xmlns="http://schemas.microsoft.com/sharepoint/soap/"><GetListItemsResult>
<listitems xmlns:rs="urn:schemas-microsoft-com:rowset" xmlns:z="#RowsetSchema"><rs:data ItemCount="2">
<z:row ows_ID="6847" ows_Title="AA-001-26 Board Order" ows_Date_x0020_Issued="2026-11-30 00:00:00"
 ows_Complainant_x002f_Petitioner_x002f_Appellant="Lincoln County" ows_Respondent_x0028_s_x0029_="Lincoln County Employees Association"
 ows_Case_x0020_Type=";#Other;#" ows_Key_x0020_Words=";#Scope of bargaining;#" ows_Keywords_x0020_B_x002d_D=";#Duty to bargain;#"
 ows_FileRef="6847;#erb/Documents/AA-001-26.pdf" />
<z:row ows_ID="6858" ows_Title="Blair Grv Award" ows_Date_x0020_Issued="2026-12-04 00:00:00" ows_Employer="Lane Community College"
 ows_Labor_x0020_Organization="LCCEA" ows_Topic=";#Arbitration;#Grievance Arbitration;#" ows_Prevailing_x0020_Party="N/A"
 ows_Arbitrator="https://www.oregon.gov/erb/Documents/BLAIR.pdf, BLAIR*"
 ows_FileRef="6858;#erb/Documents/Grv-MCSO-MCCDA(Suspension12.4.26)Blair_Redacted-LO.pdf" />
</rs:data></listitems></GetListItemsResult></GetListItemsResponse></soap:Body></soap:Envelope>"""


def test_rows_from_the_erb_tables():
    o, a = erb.parse_rows(ROWS)
    order, award = erb.order_row(o), erb.award_row(a)
    assert order["date"] == "2026-11-30" and order["case_type"] == "Other"
    assert order["keywords"] == "Scope of bargaining; Duty to bargain" and order["path"] == "erb/Documents/AA-001-26.pdf"
    assert award["topic"] == "Arbitration; Grievance Arbitration" and award["arbitrator"] == "BLAIR"
    assert erb.pdf_url(award["path"]) == ("https://www.oregon.gov/erb/Documents/"
                                          "Grv-MCSO-MCCDA%28Suspension12.4.26%29Blair_Redacted-LO.pdf")


def test_view_id_falls_back_when_the_view_list_call_fails():
    calls = []

    def get(url, data=None, headers=None):
        calls.append(url)
        if "Views.asmx" in url:
            raise OSError("500")
        assert "{F7B7981B-59A2-4B5A-BA3F-74A0229FFC83}" in data.decode()
        return ROWS.encode()
    assert len(erb.view_rows("awards", get)) == 2 and calls[-1].endswith("Lists.asmx")


def test_store_keeps_text_only_and_survives_a_torn_write(tmp_path):
    path = str(tmp_path / "erb.jsonl.gz")
    row = erb.order_row(erb.parse_rows(ROWS)[0])
    erb.append_store(path, erb.record("orders", row, [{"pdf_page": 1, "printed_page": 1, "text": "permissive subject"}]))
    with open(path, "ab") as f:
        f.write(gzip.compress(b'{"kind": "orders", "id": "9", "pag')[:-8])   # a crash mid-record
    recs = erb.read_store(path)
    assert [r["id"] for r in recs] == ["6847"] and erb.store_ids(path) == {("orders", "6847")}
    assert "path" not in recs[0]["meta"] and recs[0]["url"].endswith("AA-001-26.pdf")


def test_search_page_lists_erb_hits_linked_to_the_state_copy(tmp_path, monkeypatch):
    path = tmp_path / "erb.jsonl.gz"
    row = erb.order_row(erb.parse_rows(ROWS)[0])
    erb.append_store(str(path), erb.record("orders", row, [{"pdf_page": 3, "printed_page": 2,
                                                             "text": "Class size is a permissive subject of bargaining."}]))
    monkeypatch.setattr(web, "ERB_STORE", path)
    monkeypatch.setattr(web, "contracts_here", lambda rows: [])
    html = TestClient(web.app).get("/search", params={"q": '"permissive subject"'}, auth=("u", "pw")).text
    assert "ERB order" in html and "AA-001-26 Board Order" in html
    assert "https://www.oregon.gov/erb/Documents/AA-001-26.pdf#page=3" in html


def test_ocr_reads_a_scanned_order_and_the_redo_replaces_the_old_record(tmp_path):
    pytest.importorskip("pypdfium2")
    pytest.importorskip("rapidocr_onnxruntime")
    import io
    from PIL import Image, ImageDraw, ImageFont
    img = Image.new("RGB", (1700, 2200), "white")
    ImageDraw.Draw(img).text((150, 300), "Class size is a permissive subject", fill="black",
                             font=ImageFont.load_default(size=60))
    buf = io.BytesIO()
    img.save(buf, "PDF", resolution=200)
    pages = erb.ocr_pages(buf.getvalue(), scale=1)
    assert pages[0]["pdf_page"] == 1 and "permissive subject" in pages[0]["text"].lower()

    path = str(tmp_path / "erb.jsonl.gz")
    row = erb.order_row(erb.parse_rows(ROWS)[0])
    old = dict(erb.record("orders", row, [{"pdf_page": 1, "printed_page": None, "text": ""}]), scan_suspected=True)
    erb.append_store(path, old)
    erb.append_store(path, dict(old, pages=pages, ocr=True, scan_suspected=False))
    (rec,) = erb.latest(erb.read_store(path)).values()
    assert rec["ocr"] and "permissive" in rec["pages"][0]["text"].lower()


def test_admin_upload_replaces_the_erb_store_and_rejects_other_files(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_ADMIN_PASSWORD", "adm")
    monkeypatch.setattr(web, "ERB_STORE", tmp_path / "erb_text" / "erb.jsonl.gz")
    web._erb_cache.clear()
    src = str(tmp_path / "built.gz")
    row = erb.order_row(erb.parse_rows(ROWS)[0])
    erb.append_store(src, erb.record("orders", row, [{"pdf_page": 1, "printed_page": 1, "text": "permissive subject"}]))
    c = TestClient(web.app)
    bad = c.post("/admin/erb", data={"admin": "adm"}, files={"store": ("x.gz", gzip.compress(b'{"a": 1}\n'))}, auth=("u", "pw"))
    assert "nothing changed" in bad.text and not web.ERB_STORE.exists()
    wrong = c.post("/admin/erb", data={"admin": "no"}, files={"store": ("erb.jsonl.gz", open(src, "rb").read())}, auth=("u", "pw"))
    assert "Wrong admin password" in wrong.text and not web.ERB_STORE.exists()
    ok = c.post("/admin/erb", data={"admin": "adm"}, files={"store": ("erb.jsonl.gz", open(src, "rb").read())}, auth=("u", "pw"))
    assert "Loaded 1 ERB" in ok.text and list(web._erb_records()) == ["erb:orders:6847"]
