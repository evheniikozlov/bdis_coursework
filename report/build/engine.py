"""Рушій форматування звіту за ДСТУ 3008:2015 (python-docx).

Зміст звіту описується списком операцій (див. report_content.py):
    H1("1 НАЗВА"), H2("1.1 Назва"), P("текст з **жирним** і `кодом`"),
    BUL([...]), FIG("label", "path.png", "Підпис"), TAB("label", "Назва", header, rows, widths),
    CODE("..."), PAGEBREAK(), RAW(callable)
Посилання в тексті: {fig:label} / {tab:label} → «2.3» (двопрохідна нумерація по розділах).

Оформлення: A4, поля 30/10/20/20 мм, Times New Roman 14, інтервал 1.5, абзац 1.25 см,
вирівнювання по ширині; заголовки розділів — з нової сторінки, по центру, великими літерами;
номери сторінок — праворуч угорі (титульна без номера); підписи «Рисунок N.M – …» під рисунком,
«Таблиця N.M – …» над таблицею; зміст — поле TOC (оновлюється при відкритті).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Mm, Pt, RGBColor

FONT = "Times New Roman"
MONO = "Courier New"
TEXT_WIDTH_CM = 17.0  # 210 − 30 − 10 мм


# ------------------------------------------------------------------ операції
@dataclass
class Op:
    kind: str
    args: tuple = ()
    kw: dict = field(default_factory=dict)


def H1(text: str, *, numbered: bool = True, toc: bool = True) -> Op:
    """Заголовок розділу. numbered=False — структурні елементи (ВСТУП, ВИСНОВКИ…)."""
    return Op("h1", (text,), {"numbered": numbered, "toc": toc})


def H2(text: str) -> Op:
    return Op("h2", (text,))


def H3(text: str) -> Op:
    return Op("h3", (text,))


def P(text: str, **kw: Any) -> Op:
    return Op("p", (text,), kw)


def BUL(items: list[str], numbered: bool = False) -> Op:
    return Op("bul", (items,), {"numbered": numbered})


def FIG(label: str, path: str | Path, caption: str, width_cm: float = 16.5) -> Op:
    return Op("fig", (label, Path(path), caption), {"width_cm": width_cm})


def TAB(label: str, caption: str, header: list[str], rows: list[list[Any]],
        widths_cm: list[float] | None = None, font_pt: float = 12) -> Op:
    return Op("tab", (label, caption, header, rows), {"widths_cm": widths_cm, "font_pt": font_pt})


def CODE(text: str, font_pt: float = 10) -> Op:
    return Op("code", (text,), {"font_pt": font_pt})


def PAGEBREAK() -> Op:
    return Op("pagebreak")


def RAW(fn: Callable[["Builder"], None]) -> Op:
    return Op("raw", (fn,))


def APPENDIX(letter: str, title: str) -> Op:
    """Додаток: «ДОДАТОК А» + назва; рисунки/таблиці в ньому нумеруються «А.1»."""
    return Op("appendix", (letter, title))


# ------------------------------------------------------------------ XML-хелпери
def _set_cell_shading(cell, hex_fill: str) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_fill)
    tcPr.append(shd)


def _add_field(paragraph, instr: str, placeholder: str = "") -> None:
    """Вставляє поле Word (PAGE, TOC …) як fldChar begin/instr/separate/end."""
    run = paragraph.add_run()
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    fld_begin.set(qn("w:dirty"), "true")
    run._r.append(fld_begin)
    run2 = paragraph.add_run()
    instr_el = OxmlElement("w:instrText")
    instr_el.set(qn("xml:space"), "preserve")
    instr_el.text = instr
    run2._r.append(instr_el)
    run3 = paragraph.add_run()
    sep = OxmlElement("w:fldChar")
    sep.set(qn("w:fldCharType"), "separate")
    run3._r.append(sep)
    if placeholder:
        paragraph.add_run(placeholder)
    run4 = paragraph.add_run()
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run4._r.append(end)


def _set_repeat_header(row) -> None:
    trPr = row._tr.get_or_add_trPr()
    el = OxmlElement("w:tblHeader")
    el.set(qn("w:val"), "true")
    trPr.append(el)


def _keep_row_together(row) -> None:
    trPr = row._tr.get_or_add_trPr()
    el = OxmlElement("w:cantSplit")
    el.set(qn("w:val"), "true")
    trPr.append(el)


def _set_lang(style_or_run_element, lang: str = "uk-UA") -> None:
    rPr = style_or_run_element.get_or_add_rPr()
    el = OxmlElement("w:lang")
    el.set(qn("w:val"), lang)
    el.set(qn("w:eastAsia"), lang)
    rPr.append(el)


INLINE_RE = re.compile(r"(\*\*.+?\*\*|`[^`]+`|\*[^*]+\*)")


# ------------------------------------------------------------------ Builder
class Builder:
    def __init__(self) -> None:
        self.doc = Document()
        self.labels: dict[str, str] = {}
        self._chapter = "0"
        self._fig_n = 0
        self._tab_n = 0
        self.stats = {"figs": 0, "tabs": 0}
        self._setup_page()
        self._setup_styles()

    # -------------------------------------------------------------- стилі
    def _setup_page(self) -> None:
        s = self.doc.sections[0]
        s.page_height, s.page_width = Mm(297), Mm(210)
        s.left_margin, s.right_margin = Mm(30), Mm(10)
        s.top_margin, s.bottom_margin = Mm(20), Mm(20)
        s.header_distance = Mm(10)
        s.different_first_page_header_footer = True
        hp = s.header.paragraphs[0]
        hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        hp.paragraph_format.first_line_indent = Cm(0)
        _add_field(hp, "PAGE", "2")
        for r in hp.runs:
            r.font.name, r.font.size = FONT, Pt(14)
        # Попросити Word оновити поля (зміст) при відкритті
        settings = self.doc.settings.element
        upd = OxmlElement("w:updateFields")
        upd.set(qn("w:val"), "true")
        settings.append(upd)

    def _setup_styles(self) -> None:
        st = self.doc.styles
        normal = st["Normal"]
        normal.font.name = FONT
        normal.font.size = Pt(14)
        normal.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
        normal.element.rPr.rFonts.set(qn("w:cs"), FONT)
        _set_lang(normal.element)
        pf = normal.paragraph_format
        pf.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
        pf.first_line_indent = Cm(1.25)
        pf.space_before = Pt(0)
        pf.space_after = Pt(0)
        pf.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        pf.widow_control = True

        def heading(name: str, size: int, *, center: bool, caps: bool, before: int, after: int,
                    page_break: bool, indent: bool) -> None:
            h = st[name]
            h.base_style = normal
            f = h.font
            f.name, f.size, f.bold, f.italic, f.all_caps = FONT, Pt(size), True, False, False
            f.color.rgb = RGBColor(0, 0, 0)
            h.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
            h.element.rPr.rFonts.set(qn("w:ascii"), FONT)
            h.element.rPr.rFonts.set(qn("w:hAnsi"), FONT)
            h.element.rPr.rFonts.set(qn("w:cs"), FONT)
            # прибрати шрифти теми (asciiTheme…) — інакше заголовки йдуть «Calibri Light»
            for attr in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
                h.element.rPr.rFonts.attrib.pop(qn(attr), None)
            p = h.paragraph_format
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER if center else WD_ALIGN_PARAGRAPH.LEFT
            p.first_line_indent = Cm(1.25) if indent else Cm(0)
            p.space_before, p.space_after = Pt(before), Pt(after)
            p.keep_with_next = True
            p.page_break_before = page_break
            p.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE

        heading("Heading 1", 14, center=True, caps=True, before=0, after=18, page_break=True, indent=False)
        heading("Heading 2", 14, center=False, caps=False, before=12, after=6, page_break=False, indent=True)
        heading("Heading 3", 14, center=False, caps=False, before=6, after=0, page_break=False, indent=True)
        st["Heading 3"].font.bold = True
        st["Heading 3"].font.italic = False

        for name in ("Caption", "TableText", "CodeText"):
            if name not in [s.name for s in st]:
                st.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        cap = st["Caption"]
        cap.base_style = normal
        cap.font.name, cap.font.size, cap.font.bold, cap.font.italic = FONT, Pt(14), False, False
        cap.font.color.rgb = RGBColor(0, 0, 0)
        cap.paragraph_format.first_line_indent = Cm(0)
        cap.paragraph_format.space_after = Pt(6)
        tt = st["TableText"]
        tt.base_style = normal
        tt.font.size = Pt(12)
        tt.paragraph_format.first_line_indent = Cm(0)
        tt.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
        tt.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT
        ct = st["CodeText"]
        ct.base_style = normal
        ct.font.name, ct.font.size = MONO, Pt(10)
        ct.element.get_or_add_rPr()
        ct.paragraph_format.first_line_indent = Cm(0)
        ct.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
        ct.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT

    # -------------------------------------------------------------- inline
    def _resolve(self, text: str) -> str:
        def rep(m: re.Match) -> str:
            key = f"{m.group(1)}:{m.group(2)}"
            if key not in self.labels:
                raise KeyError(f"невідома мітка {key}")
            return self.labels[key]
        return re.sub(r"\{(fig|tab):([\w-]+)\}", rep, text)

    def add_inline(self, paragraph, text: str, size: float | None = None) -> None:
        text = self._resolve(text)
        for part in INLINE_RE.split(text):
            if not part:
                continue
            if part.startswith("**") and part.endswith("**"):
                r = paragraph.add_run(part[2:-2])
                r.bold = True
            elif part.startswith("`") and part.endswith("`"):
                r = paragraph.add_run(part[1:-1])
                r.font.name = MONO
                r._r.get_or_add_rPr().get_or_add_rFonts().set(qn("w:hAnsi"), MONO)
                r.font.size = Pt((size or 14) - 2)
            elif part.startswith("*") and part.endswith("*") and len(part) > 2:
                r = paragraph.add_run(part[1:-1])
                r.italic = True
            else:
                r = paragraph.add_run(part)
            if size and not (part.startswith("`")):
                r.font.size = Pt(size)

    # -------------------------------------------------------------- пре-прохід
    def _prepass(self, ops: list[Op]) -> None:
        chapter, fig, tab = "", 0, 0
        for op in ops:
            if op.kind == "h1" and op.kw.get("numbered"):
                chapter = op.args[0].split()[0]
                fig = tab = 0
            elif op.kind == "appendix":
                chapter = op.args[0]
                fig = tab = 0
            elif op.kind == "fig":
                fig += 1
                self.labels[f"fig:{op.args[0]}"] = f"{chapter}.{fig}" if chapter else str(fig)
            elif op.kind == "tab":
                tab += 1
                self.labels[f"tab:{op.args[0]}"] = f"{chapter}.{tab}" if chapter else str(tab)

    # -------------------------------------------------------------- рендер
    def render(self, ops: list[Op]) -> None:
        self._prepass(ops)
        for op in ops:
            getattr(self, f"_op_{op.kind}")(*op.args, **op.kw)

    def _op_h1(self, text: str, numbered: bool, toc: bool) -> None:
        if not toc:  # напр. РЕФЕРАТ: з нової сторінки, але без запису в змісті
            p = self.doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.first_line_indent = Cm(0)
            p.paragraph_format.page_break_before = True
            p.paragraph_format.space_after = Pt(18)
            r = p.add_run(text.upper())
            r.bold = True
            return
        p = self.doc.add_paragraph(style="Heading 1")
        self.add_inline(p, text.upper() if not numbered else text.split(" ", 1)[0] + " " +
                        text.split(" ", 1)[1].upper())
        if numbered:
            self._chapter = text.split()[0]
            self._fig_n = self._tab_n = 0

    def _op_appendix(self, letter: str, title: str) -> None:
        p = self.doc.add_paragraph(style="Heading 1")
        self.add_inline(p, f"ДОДАТОК {letter}")
        p2 = self.doc.add_paragraph()
        p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p2.paragraph_format.first_line_indent = Cm(0)
        p2.paragraph_format.space_after = Pt(12)
        r = p2.add_run(title)
        r.bold = True
        self._chapter = letter
        self._fig_n = self._tab_n = 0

    def _op_h2(self, text: str) -> None:
        p = self.doc.add_paragraph(style="Heading 2")
        self.add_inline(p, text)

    def _op_h3(self, text: str) -> None:
        p = self.doc.add_paragraph(style="Heading 3")
        self.add_inline(p, text)

    def _op_p(self, text: str, center: bool = False, indent: bool = True, bold: bool = False,
              size: float | None = None, keep_next: bool = False, space_after: float = 0) -> None:
        p = self.doc.add_paragraph()
        if center:
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        if not indent or center:
            p.paragraph_format.first_line_indent = Cm(0)
        if keep_next:
            p.paragraph_format.keep_with_next = True
        if space_after:
            p.paragraph_format.space_after = Pt(space_after)
        self.add_inline(p, text, size)
        if bold:
            for r in p.runs:
                r.bold = True

    def _op_bul(self, items: list[str], numbered: bool) -> None:
        for i, it in enumerate(items, 1):
            p = self.doc.add_paragraph()
            p.paragraph_format.first_line_indent = Cm(1.25)
            marker = f"{i}) " if numbered else "– "
            self.add_inline(p, marker + it)

    def _op_fig(self, label: str, path: Path, caption: str, width_cm: float) -> None:
        self._fig_n += 1
        self.stats["figs"] += 1
        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.first_line_indent = Cm(0)
        p.paragraph_format.keep_with_next = True
        p.paragraph_format.space_before = Pt(6)
        p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
        if path.exists():
            from PIL import Image
            with Image.open(path) as im:
                w, h = im.size
            width = min(width_cm, TEXT_WIDTH_CM)
            # не вище ~22 см, щоб рисунок + підпис вмістились на сторінку
            if width * h / w > 22.0:
                width = 22.0 * w / h
            p.add_run().add_picture(str(path), width=Cm(width))
        else:
            r = p.add_run(f"[ВІДСУТНІЙ РИСУНОК: {path}]")
            r.bold = True
        c = self.doc.add_paragraph(style="Caption")
        c.alignment = WD_ALIGN_PARAGRAPH.CENTER
        self.add_inline(c, f"Рисунок {self.labels['fig:' + label]} – {caption}")

    def _op_tab(self, label: str, caption: str, header: list[str], rows: list[list[Any]],
                widths_cm: list[float] | None, font_pt: float) -> None:
        self._tab_n += 1
        self.stats["tabs"] += 1
        c = self.doc.add_paragraph(style="Caption")
        c.alignment = WD_ALIGN_PARAGRAPH.LEFT
        c.paragraph_format.keep_with_next = True
        c.paragraph_format.space_before = Pt(6)
        c.paragraph_format.space_after = Pt(0)
        self.add_inline(c, f"Таблиця {self.labels['tab:' + label]} – {caption}")
        ncols = len(header)
        t = self.doc.add_table(rows=1, cols=ncols)
        t.style = "Table Grid"
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        t.autofit = False
        if not widths_cm:
            widths_cm = [TEXT_WIDTH_CM / ncols] * ncols
        for i, htext in enumerate(header):
            cell = t.rows[0].cells[i]
            cell.width = Cm(widths_cm[i])
            cp = cell.paragraphs[0]
            cp.style = self.doc.styles["TableText"]
            cp.alignment = WD_ALIGN_PARAGRAPH.CENTER
            self.add_inline(cp, f"**{htext}**", size=font_pt)
            _set_cell_shading(cell, "E7E6E6")
        _set_repeat_header(t.rows[0])
        for row in rows:
            r = t.add_row()
            _keep_row_together(r)
            for i, val in enumerate(row):
                cell = r.cells[i]
                cell.width = Cm(widths_cm[i])
                cp = cell.paragraphs[0]
                cp.style = self.doc.styles["TableText"]
                self.add_inline(cp, str(val), size=font_pt)
        # ширини колонок на рівні сітки (для LibreOffice/Google Docs)
        grid = t._tbl.tblGrid
        for i, gc in enumerate(grid.findall(qn("w:gridCol"))):
            gc.set(qn("w:w"), str(int(Cm(widths_cm[i]).twips)))
        sp = self.doc.add_paragraph()
        sp.paragraph_format.space_after = Pt(0)
        sp.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
        sp.paragraph_format.first_line_indent = Cm(0)

    def _op_code(self, text: str, font_pt: float) -> None:
        lines = text.strip("\n").split("\n")
        # Підпис «Лістинг …» не має залишатись унизу сторінки окремо від коду.
        prev = self.doc.paragraphs[-1] if self.doc.paragraphs else None
        if prev is not None and prev.text.startswith("Лістинг"):
            prev.paragraph_format.keep_with_next = True
            prev.alignment = WD_ALIGN_PARAGRAPH.LEFT  # довгий підпис без розтягування пробілів
        for i, line in enumerate(lines):
            p = self.doc.add_paragraph(style="CodeText")
            if i < len(lines) - 1:
                # короткий лістинг — цілком на одній сторінці; довгий — хоча б перші рядки разом із підписом
                p.paragraph_format.keep_with_next = len(lines) < 25 or i < 4
            r = p.add_run(line if line else " ")
            r.font.name = MONO
            r._r.get_or_add_rPr().get_or_add_rFonts().set(qn("w:hAnsi"), MONO)
            r._r.get_or_add_rPr().get_or_add_rFonts().set(qn("w:cs"), MONO)
            r.font.size = Pt(font_pt)
        sp = self.doc.add_paragraph()
        sp.paragraph_format.first_line_indent = Cm(0)

    def _op_pagebreak(self) -> None:
        p = self.doc.add_paragraph()
        p.add_run().add_break(WD_BREAK.PAGE)

    def _op_raw(self, fn: Callable[["Builder"], None]) -> None:
        fn(self)

    # -------------------------------------------------------------- спец-блоки
    def toc(self) -> None:
        # «ЗМІСТ» — не Heading (щоб не потрапив у сам зміст), але оформлений як заголовок
        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.first_line_indent = Cm(0)
        p.paragraph_format.space_after = Pt(18)
        p.paragraph_format.page_break_before = True
        r = p.add_run("ЗМІСТ")
        r.bold = True
        tp = self.doc.add_paragraph()
        tp.paragraph_format.first_line_indent = Cm(0)
        _add_field(tp, 'TOC \\o "1-2" \\h \\z \\u', "Оновіть зміст (F9 / ПКМ → Оновити поле).")

    def save(self, path: str | Path) -> None:
        self.doc.save(str(path))
