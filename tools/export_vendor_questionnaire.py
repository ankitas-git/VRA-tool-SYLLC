"""Export the current SYLLC vendor security questionnaire as fillable forms.

Writes a vendor-facing Excel workbook and Word document from the live question
list in data/vra.db (the Admin page is the source of truth). Internal scoring
data (weights, NIST functions, keywords) is left out.

Usage (from the project root):
    .venv/bin/python -m tools.export_vendor_questionnaire [output_dir]
"""

from __future__ import annotations

import sys
from datetime import date
from itertools import groupby
from pathlib import Path

from app.db import list_questions

COMPANY = "SecurelyYours LLC"
TITLE = "Vendor Security Questionnaire"
INSTRUCTIONS = [
    "Answer every question in the 'Vendor Response' column. If a question does not apply, write 'N/A' and explain why.",
    "Questions marked 'Yes' under 'Document Requested' ask for supporting evidence (policy, report, certificate or sample). "
    "Attach the file when you return the questionnaire and enter its file name in 'Supporting Document(s)'.",
    "Answer for the services, systems and staff that will handle our data, not the company in general, where they differ.",
    "Do not edit the question text. Put anything extra in the 'Additional Comments' column.",
    "Return the completed questionnaire and all attachments to your SecurelyYours LLC contact.",
]
DOCX_INSTRUCTIONS = [
    "Answer every question in the 'Vendor Response' column. If a question does not apply, write 'N/A' and explain why.",
    "Questions marked 'Document requested' ask for supporting evidence (policy, report, certificate or sample). "
    "Attach the file when you return the questionnaire and name it in your response.",
    INSTRUCTIONS[2],
    "Do not edit the question text.",
    INSTRUCTIONS[4],
]
VENDOR_FIELDS = ["Vendor legal name", "Service / product assessed", "Completed by (name, title)", "Email", "Date completed"]


def numbered(questions):
    """Yield (ref, section, question) with refs like 3.2, numbered by control area."""
    for s, (section, group) in enumerate(groupby(questions, key=lambda q: q["section"]), start=1):
        for n, q in enumerate(group, start=1):
            yield f"{s}.{n}", section, q


def write_xlsx(questions, path: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Protection, Side
    from openpyxl.worksheet.datavalidation import DataValidation

    navy, light, section_fill = "1F3864", "D9E1F2", "EDF1F9"
    thin = Side(style="thin", color="BFBFBF")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    wrap = Alignment(wrap_text=True, vertical="top")
    unlocked = Protection(locked=False)

    wb = Workbook()
    info = wb.active
    info.title = "Instructions"
    info["A1"] = f"{COMPANY} - {TITLE}"
    info["A1"].font = Font(bold=True, size=16, color=navy)
    info["A3"] = "Vendor details"
    info["A3"].font = Font(bold=True, size=12)
    for r, label in enumerate(VENDOR_FIELDS, start=4):
        info.cell(r, 1, label).font = Font(bold=True)
        c = info.cell(r, 2)
        c.border, c.protection = box, unlocked
    r = 4 + len(VENDOR_FIELDS) + 1
    info.cell(r, 1, "Instructions").font = Font(bold=True, size=12)
    for i, line in enumerate(INSTRUCTIONS, start=1):
        c = info.cell(r + i, 1, f"{i}. {line}")
        c.alignment = wrap
        info.merge_cells(start_row=r + i, start_column=1, end_row=r + i, end_column=2)
        info.row_dimensions[r + i].height = 32
    info.cell(r + len(INSTRUCTIONS) + 2, 1, f"{len(questions)} questions. Version {date.today().isoformat()}.").font = Font(italic=True, color="808080")
    info.column_dimensions["A"].width = 32
    info.column_dimensions["B"].width = 80
    info.protection.sheet = True

    ws = wb.create_sheet("Questionnaire")
    headers = ["Ref", "Control Area", "Question", "Document Requested", "Vendor Response", "Supporting Document(s)", "Additional Comments"]
    ws.append(headers)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor=navy)
        c.alignment = Alignment(wrap_text=True, vertical="center")
        c.border = box
    for ref, section, q in numbered(questions):
        ws.append([ref, section, q["text"], "Yes" if q["requires_document"] else "", None, None, None])
        row = ws.max_row
        for c in ws[row]:
            c.alignment, c.border = wrap, box
        for col in (1, 2, 3, 4):
            ws.cell(row, col).fill = PatternFill("solid", fgColor=section_fill if section_index(section, questions) % 2 else "FFFFFF")
        for col in (5, 6, 7):
            ws.cell(row, col).protection = unlocked
        if q["requires_document"]:
            ws.cell(row, 4).font = Font(bold=True, color="C00000")
    for col, width in zip("ABCDEFG", (7, 26, 62, 11, 60, 28, 30)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = f"A1:G{ws.max_row}"
    ws.protection.sheet = True
    ws.protection.autoFilter = False
    ws.protection.formatRows = False
    ws.protection.formatColumns = False
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.print_title_rows = "1:1"
    wb.save(path)


_SECTION_ORDER: dict = {}


def section_index(section, questions) -> int:
    if not _SECTION_ORDER:
        for q in questions:
            _SECTION_ORDER.setdefault(q["section"], len(_SECTION_ORDER))
    return _SECTION_ORDER[section]


def write_docx(questions, path: Path) -> None:
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor, Inches

    def shade(cell, hex_color):
        tc_pr = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), hex_color)
        tc_pr.append(shd)

    def set_widths(table, widths):
        table.autofit = False  # fixed layout so Word keeps these widths
        tbl_w = table._tbl.tblPr.find(qn("w:tblW"))
        tbl_w.set(qn("w:type"), "dxa")
        tbl_w.set(qn("w:w"), str(sum(int(w.twips) for w in widths)))
        for col, w in zip(table.columns, widths):
            col.width = w
        for row in table.rows:
            for cell, w in zip(row.cells, widths):
                cell.width = w

    doc = Document()
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.LANDSCAPE
    sec.page_width, sec.page_height = sec.page_height, sec.page_width
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(sec, side, Inches(0.7))
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(10)

    doc.add_heading(f"{COMPANY} - {TITLE}", level=0)
    doc.add_heading("Vendor details", level=2)
    t = doc.add_table(rows=len(VENDOR_FIELDS), cols=2, style="Table Grid")
    for i, label in enumerate(VENDOR_FIELDS):
        t.cell(i, 0).text = label
        t.cell(i, 0).paragraphs[0].runs[0].bold = True
        shade(t.cell(i, 0), "D9E1F2")
    set_widths(t, (Inches(2.6), Inches(7.0)))
    doc.add_heading("Instructions", level=2)
    for line in DOCX_INSTRUCTIONS:
        doc.add_paragraph(line, style="List Number")
    doc.add_paragraph(f"{len(questions)} questions. Version {date.today().isoformat()}.").runs[0].italic = True

    for s, (section, group) in enumerate(groupby(questions, key=lambda q: q["section"]), start=1):
        doc.add_heading(f"{s}. {section}", level=1)
        group = list(group)
        table = doc.add_table(rows=1, cols=3, style="Table Grid")
        for cell, text in zip(table.rows[0].cells, ("Ref", "Question", "Vendor Response")):
            cell.text = text
            run = cell.paragraphs[0].runs[0]
            run.bold, run.font.color.rgb = True, RGBColor(0xFF, 0xFF, 0xFF)
            shade(cell, "1F3864")
        for n, q in enumerate(group, start=1):
            cells = table.add_row().cells
            cells[0].text = f"{s}.{n}"
            cells[1].text = q["text"]
            if q["requires_document"]:
                p = cells[1].add_paragraph()
                r = p.add_run("Document requested: attach and name the file in your response.")
                r.bold, r.italic, r.font.color.rgb = True, True, RGBColor(0xC0, 0x00, 0x00)
                r.font.size = Pt(9)
            cells[2].text = ""
        set_widths(table, (Inches(0.6), Inches(4.4), Inches(4.6)))
    doc.save(path)


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("exports")
    out.mkdir(parents=True, exist_ok=True)
    questions = list_questions(active_only=True)
    if not questions:
        sys.exit("No active questions found.")
    stem = f"SYLLC_Vendor_Security_Questionnaire_{date.today().isoformat()}"
    write_xlsx(questions, out / f"{stem}.xlsx")
    write_docx(questions, out / f"{stem}.docx")
    print(f"{len(questions)} questions written to:\n  {out / (stem + '.xlsx')}\n  {out / (stem + '.docx')}")


if __name__ == "__main__":
    main()
