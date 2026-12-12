"""Phase 7: board and bargaining exhibits as .docx and .xlsx, one source cite per row.

The .docx gets real Word footnotes (a footnote mark after each row's first cell); the .xlsx gets a
"Note" column with the footnote number and a Sources sheet with the same cite text.
"""
from xml.sax.saxutils import escape

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
FOOTNOTES_CT = "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"
FOOTNOTES_RT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/footnotes"


def _footnotes_xml(notes):
    sep = (f'<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
           f'<w:footnote w:type="continuationSeparator" w:id="0"><w:p><w:r><w:continuationSeparator/></w:r></w:p></w:footnote>')
    body = "".join(
        f'<w:footnote w:id="{n}"><w:p><w:pPr><w:pStyle w:val="FootnoteText"/></w:pPr>'
        f'<w:r><w:rPr><w:vertAlign w:val="superscript"/></w:rPr><w:footnoteRef/></w:r>'
        f'<w:r><w:t xml:space="preserve"> {escape(text)}</w:t></w:r></w:p></w:footnote>'
        for n, text in enumerate(notes, 1))
    return f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:footnotes xmlns:w="{W}">{sep}{body}</w:footnotes>'


def footnote_mark(paragraph, n):
    from docx.oxml import parse_xml
    paragraph._p.append(parse_xml(
        f'<w:r xmlns:w="{W}"><w:rPr><w:vertAlign w:val="superscript"/></w:rPr><w:footnoteReference w:id="{n}"/></w:r>'))


def write_docx(path, title, intro, headers, rows, cites):
    """rows: list of cell lists; cites: one source text per row, shown as that row's footnote."""
    from docx import Document
    from docx.enum.section import WD_ORIENT
    doc = Document()
    sec = doc.sections[0]  # landscape: comparison tables are wide
    sec.orientation, sec.page_width, sec.page_height = WD_ORIENT.LANDSCAPE, sec.page_height, sec.page_width
    doc.add_heading(title, 1)
    if intro:
        doc.add_paragraph(intro)
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    for cell, h in zip(table.rows[0].cells, headers):
        cell.text = ""
        cell.paragraphs[0].add_run(str(h)).bold = True
    for n, row in enumerate(rows, 1):
        cells = table.add_row().cells
        for cell, v in zip(cells, row):
            cell.text = "" if v is None else str(v)
        footnote_mark(cells[0].paragraphs[0], n)
    attach_footnotes(doc, cites)
    doc.save(path)


def attach_footnotes(doc, cites):
    """Add the footnotes part holding cites (footnote n = cites[n-1]); mark rows with footnote_mark()."""
    from docx.opc.packuri import PackURI
    from docx.opc.part import Part
    part = Part(PackURI("/word/footnotes.xml"), FOOTNOTES_CT, _footnotes_xml(cites).encode("utf-8"), doc.part.package)
    doc.part.relate_to(part, FOOTNOTES_RT)


def write_xlsx(path, title, intro, headers, rows, cites):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    wb = Workbook()
    ws = wb.active
    ws.title = "Exhibit"
    ws.append([title])
    ws["A1"].font = Font(bold=True, size=14)
    if intro:
        ws.append([intro])
    ws.append([])
    ws.append(list(headers) + ["Note"])
    for c in ws[ws.max_row]:
        c.font = Font(bold=True)
    for n, row in enumerate(rows, 1):
        ws.append(list(row) + [n])
    src = wb.create_sheet("Sources")
    src.append(["Note", "Source"])
    for c in src[1]:
        c.font = Font(bold=True)
    for n, text in enumerate(cites, 1):
        src.append([n, text])
        src.cell(src.max_row, 2).alignment = Alignment(wrap_text=True, vertical="top")
    src.column_dimensions["B"].width = 110
    wb.save(path)


def write_both(stem, title, intro, headers, rows, cites):
    assert len(rows) == len(cites), "every row needs a source cite"
    write_docx(f"{stem}.docx", title, intro, headers, rows, cites)
    write_xlsx(f"{stem}.xlsx", title, intro, headers, rows, cites)
    return f"{stem}.docx", f"{stem}.xlsx"
