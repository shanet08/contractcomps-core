import csv
import zipfile

from openpyxl import load_workbook


def test_exhibit_cites_every_row(tmp_path):
    from exhibit import costs
    li = tmp_path / "line_items.csv"
    with open(li, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["Article", "item", "type", "cost", "fte", "ref", "previous", "notes", "update"])
        w.writeheader()
        w.writerow({"Article": "Art 26", "item": "COLA 3%", "type": "Ongoing", "cost": "330000", "fte": "",
                    "ref": "26.1", "previous": "220000", "notes": "", "update": ""})
        w.writerow({"Article": "Art 32", "item": "Signing bonus", "type": "One Time", "cost": "75000", "fte": "",
                    "ref": "", "previous": "", "notes": "per FTE", "update": ""})
    docx, xlsx = costs(li, str(tmp_path / "ex"))
    z = zipfile.ZipFile(docx)
    notes = z.read("word/footnotes.xml").decode()
    assert z.read("word/document.xml").decode().count("footnoteReference") == 2
    assert "sheet Art 26, ref 26.1" in notes and "Notes: per FTE" in notes
    wb = load_workbook(xlsx)
    assert [r[0] for r in wb["Sources"].iter_rows(min_row=2, values_only=True)] == [1, 2]
    assert ["Art 26", "COLA 3%", "Ongoing", "330,000", None, "220,000", 1] in [list(r) for r in wb["Exhibit"].iter_rows(values_only=True)]
