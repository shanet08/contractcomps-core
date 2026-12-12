import json
from contractcomps import erb

CDM_PAGE = json.dumps({"pager": {"start": "1", "maxrecs": "3", "total": 3}, "records": [
    {"pointer": 4999, "filetype": "pdf", "parentobject": -1, "title": "C-197 Certification",
     "subjec": "Chemeketa Community College Chapter, OEA v. Chemeketa Community College", "date": "1974-02-25",
     "type": "Representation/Unit Clarification"},
    {"pointer": 229, "filetype": "pdfpage", "parentobject": "253", "title": "UP-22-05 93", "subjec": {}, "date": {}, "type": {}},
    {"pointer": 10, "filetype": "pdf", "parentobject": -1, "title": "DR-1-95", "subjec": "X v. Y", "date": "1995-01-01",
     "type": "Declaratory Ruling;"}]})

VIEWS = """<?xml version="1.0"?><soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>
<GetViewCollectionResponse xmlns="http://schemas.microsoft.com/sharepoint/soap/"><GetViewCollectionResult><Views>
<View Name="{AAA}" DisplayName="Public Arb Awards Search" /><View Name="{BBB}" DisplayName="FinalOrdersView" />
</Views></GetViewCollectionResult></GetViewCollectionResponse></soap:Body></soap:Envelope>"""

ROWS = """<?xml version="1.0"?><soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>
<GetListItemsResponse xmlns="http://schemas.microsoft.com/sharepoint/soap/"><GetListItemsResult>
<listitems xmlns:rs="urn:schemas-microsoft-com:rowset" xmlns:z="#RowsetSchema"><rs:data ItemCount="2" ListItemCollectionPositionNext="Paged=TRUE&amp;p_ID=2">
<z:row ows_ID="1" ows_Employer="Lane Community College" ows_Topic=";#Grievance Arbitration;#" ows_FileRef="1;#erb/Documents/Grv-Lane.pdf" />
<z:row ows_ID="2" ows_Employer="Linn County" ows_FileRef="2;#erb/Documents/Grv-Linn.pdf" />
</rs:data></listitems></GetListItemsResult></GetListItemsResponse></soap:Body></soap:Envelope>"""


def test_cdm_page_parse_blank_fields_and_types():
    total, recs = erb.parse_cdm_page(CDM_PAGE)
    assert total == 3 and recs[1]["name"] == "" and recs[2]["type"] == "Declaratory Ruling"


def test_cdm_search_maps_page_hits_to_parent():
    assert erb.cdm_search("permissive subject", get=lambda url: CDM_PAGE) == {4999, 253, 10}


def test_sharepoint_views_rows_and_paging():
    assert erb.parse_views(VIEWS)["FinalOrdersView"] == "{BBB}"
    rows, nxt = erb.parse_rows(ROWS)
    assert nxt == "Paged=TRUE&p_ID=2"
    assert rows[0]["Topic"] == "Grievance Arbitration"
    assert erb.file_url(rows[0]) == "https://www.oregon.gov/erb/Documents/Grv-Lane.pdf"


def test_pilot_selection():
    _, recs = erb.parse_cdm_page(CDM_PAGE)
    recs.append({"pointer": 7, "name": "A v. B", "date": "1985-01-01", "type": "Unfair Labor Practice"})
    recs.append({"pointer": 8, "name": "C v. D", "date": "2004-01-01", "type": "Unfair Labor Practice"})
    picked = erb.pilot_orders(recs, scope_hits={7, 8})
    assert picked == {4999: "community college", 10: "declaratory ruling", 8: "scope of bargaining"}
    rows, _ = erb.parse_rows(ROWS)
    assert [r["ID"] for r in erb.pilot_awards(rows, "Employer")] == ["1"]
