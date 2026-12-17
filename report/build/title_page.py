"""Титульна сторінка (КПІ ім. Ігоря Сікорського) — з плейсхолдерами для заповнення командою."""
from __future__ import annotations

from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt


def _p(doc, text="", *, bold=False, size=14, align="center", space_after=0, caps=False, italic=False):
    p = doc.add_paragraph()
    p.alignment = {"center": WD_ALIGN_PARAGRAPH.CENTER, "left": WD_ALIGN_PARAGRAPH.LEFT,
                   "right": WD_ALIGN_PARAGRAPH.RIGHT}[align]
    pf = p.paragraph_format
    pf.first_line_indent = Cm(0)
    pf.line_spacing_rule = WD_LINE_SPACING.SINGLE
    pf.space_after = Pt(space_after)
    if text:
        r = p.add_run(text.upper() if caps else text)
        r.bold, r.italic = bold, italic
        r.font.size = Pt(size)
    return p


def _no_borders(table) -> None:
    tblPr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "nil")
        borders.append(el)
    tblPr.append(borders)


def title_page(b, *, members: list[str], supervisor: str, year: str) -> None:
    doc = b.doc
    _p(doc, "МІНІСТЕРСТВО ОСВІТИ І НАУКИ УКРАЇНИ")
    _p(doc, "НАЦІОНАЛЬНИЙ ТЕХНІЧНИЙ УНІВЕРСИТЕТ УКРАЇНИ")
    _p(doc, "«КИЇВСЬКИЙ ПОЛІТЕХНІЧНИЙ ІНСТИТУТ")
    _p(doc, "імені ІГОРЯ СІКОРСЬКОГО»", space_after=12)
    _p(doc, "Факультет програмних систем та прикладної математики")
    _p(doc, "Кафедра прикладної математики", space_after=60)

    _p(doc, "КУРСОВА РОБОТА", bold=True, size=16, space_after=6)
    _p(doc, "з дисципліни «Бази даних та інформаційні системи»", space_after=6)
    _p(doc, "на тему: «Проєктування та розробка розподіленої високонавантаженої системи збору, "
            "збереження, повнотекстового пошуку та моніторингу інформації»", space_after=6)
    _p(doc, "Варіант 10. Предметна область: «Подкасти та Гості»", italic=True, space_after=48)

    t = doc.add_table(rows=1, cols=2)
    t.alignment = WD_TABLE_ALIGNMENT.RIGHT
    _no_borders(t)
    left, right = t.rows[0].cells
    left.width, right.width = Cm(7.0), Cm(10.0)
    rp = right.paragraphs[0]

    def line(text, bold=False):
        p = right.add_paragraph() if rp.text or right.paragraphs[-1].text else right.paragraphs[-1]
        p.paragraph_format.first_line_indent = Cm(0)
        p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        r = p.add_run(text)
        r.bold = bold
        r.font.size = Pt(14)

    line("Виконали:", bold=True)
    line("студенти 3 курсу, групи КМ-41")
    for m in members:
        line(m)
    line("")
    line("Керівник:", bold=True)
    line(supervisor)
    line("")
    line("Кількість балів: ________")
    line("Оцінка: ________")

    for _ in range(4):
        _p(doc)
    _p(doc, f"Київ – {year}")
