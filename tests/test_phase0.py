import phase0
from contractcomps.articles import check, to_int, toc_articles, body_articles

TOC = ("TABLE OF CONTENTS\nARTICLE 1 RECOGNITION ............ 3\nARTICLE 2 MANAGEMENT RIGHTS ........ 4\n"
       "ARTICLE 3 WAGES ............ 6\nARTICLE 4 TERM ............... 8\nline five\n")
PAGES = [
    {"pdf_page": 2, "printed_page": None, "text": TOC},
    {"pdf_page": 4, "printed_page": 3, "text": "ARTICLE 1 - RECOGNITION\n1.1 The College recognizes the Union.\n3"},
    {"pdf_page": 5, "printed_page": 4, "text": "ARTICLE 2 MANAGEMENT RIGHTS\nAs set out in Article 3 of this Agreement, pay\n2.1 Rights.\n2.2 More."},
    {"pdf_page": 7, "printed_page": 6, "text": "ARTICLE 3: WAGES\n3.1 Raise of 3%."},
    {"pdf_page": 9, "printed_page": 8, "text": "ARTICLE 4 TERM\n4.1 Runs to 2028."},
]


def test_roman():
    assert [to_int(x) for x in ["IV", "IX", "XIV", "12"]] == [4, 9, 14, 12]


def test_toc_and_body_match():
    assert toc_articles(PAGES)[3] == {"title": "WAGES", "page": 6}
    body = body_articles(PAGES)
    assert [a["number"] for a in body] == [1, 2, 3, 4]
    assert body[1]["sections"] == ["2.1", "2.2"]      # the cross-reference line is not a heading
    assert check(PAGES)["ok"]


def test_wrong_page_and_missing_article_fail():
    pages = [dict(p) for p in PAGES[:-1]]
    pages[3] = {**pages[3], "printed_page": 7}
    res = check(pages)
    probs = {r["number"]: r["problem"] for r in res["rows"]}
    assert not res["ok"]
    assert "printed page 7" in probs[3] and "not found" in probs[4]


def test_no_contents_is_not_a_pass():
    assert not check(PAGES[1:])["ok"]


def test_dec5_wage_rows_reproduce_from_data():
    """Known answer: every CC wage increases row for the Phase 0 contracts, without the PDFs.
    phase0.py re-checks each quote against its PDF page on the PC."""
    bad = [x for x in phase0.wage_check(phase0.load_extractions()) if not x["ok"]]
    assert not bad, bad


def test_titles_with_of_and_cross_reference_with_paren():
    pages = [{"pdf_page": 2, "printed_page": None,
              "text": "TABLE OF CONTENTS\nARTICLE 7: HOURS OF WORK ....10\nARTICLE 8 - PAY .... 11\na\nb\n"},
             {"pdf_page": 11, "printed_page": 10,
              "text": "10\nsee Article 8), no repayment will be required\nARTICLE 7:  HOURS OF WORK\n7.1 Hours."},
             {"pdf_page": 12, "printed_page": 11, "text": "ARTICLE 8 -  PAY\n8.1 Pay."}]
    res = check(pages)
    assert res["ok"], res["rows"]


def test_contents_without_the_word_article():
    """Lane LCCEF: contents and headings are '<n> <Title>', leaders are spaces."""
    toc = "Table of Contents\nTable of Contents      2\n1 Agreement      3\n2 Status of Agreement      3\n3 Recognition      4\nx\n"
    pages = [{"pdf_page": 2, "printed_page": 2, "text": toc},
             {"pdf_page": 3, "printed_page": 3, "text": "1 Agreement\n1.1 Between the parties.\n2 Status of Agreement\n2.1 Supersedes."},
             {"pdf_page": 4, "printed_page": 4, "text": "3 Recognition\n4.3.4 or discontinue the assignment\n3.1 The College."}]
    res = check(pages)
    assert res["ok"], res["rows"]


def test_contents_split_into_columns():
    """Columbia Gorge: page numbers come out first, then '<n> <Title>' lines; headings use ARTICLE."""
    toc = "Page 2 of 40\nTable of Contents\nPage Ar�cle\n3\n3\n4\n1 Agreement\n2 Recogni�on\n3 Union Security\n"
    pages = [{"pdf_page": 2, "printed_page": 2, "text": toc},
             {"pdf_page": 3, "printed_page": 3, "text": "ARTICLE 1 AGREEMENT\ntext\nARTICLE 2 - RECOGNITION\nA. Membership"},
             {"pdf_page": 4, "printed_page": 4, "text": "ARTICLE 3 UNION SECURITY AND INTERESTS\ntext"}]
    res = check(pages)
    assert res["ok"], res["rows"]
