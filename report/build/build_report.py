"""Збирає звіт: report/Звіт_БДІС_курсова.docx (+ PDF для перевірки).

    python3 report/build/build_report.py            # python3 з python-docx (conda)
    /usr/bin/python3 report/build/update_toc.py report/Звіт_БДІС_курсова.docx --pdf report/Звіт_БДІС_курсова.pdf

Двопрохідна збірка: перший прохід рахує сторінки (через LibreOffice), другий вписує їх у реферат.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.chdir(HERE)  # шляхи до рисунків — відносно report/build

import content_a as A  # noqa: E402
import content_b as B  # noqa: E402
import content_c as C  # noqa: E402
from engine import Builder  # noqa: E402
from report_numbers import build as build_numbers  # noqa: E402
from title_page import title_page  # noqa: E402

REPORT = HERE.parent
OUT = REPORT / "Звіт_БДІС_курсова.docx"
PDF = REPORT / "Звіт_БДІС_курсова.pdf"
EXTRA = REPORT / "data" / "report_extra.json"  # числа, зібрані поза бенчмарками (тести, логи, міграції)


def ops(N) -> list:
    return (A.front_matter(N) + ["TOC"] + A.abbreviations() + A.task_mapping() + A.introduction()
            + A.chapter1() + A.chapter2() + A.chapter3(N) + B.chapter4(N) + B.chapter5(N)
            + C.chapter6(N) + C.conclusions(N) + C.team() + C.references() + C.appendices(N))


def render(N) -> Builder:
    b = Builder()
    title_page(b, members=["Козлов Євгеній Олександрович", "Васильєв Михайло Олексійович", "Гарбарчук Назар Олександрович", "Зубрій Богдан Ігорович"],
               supervisor="Дмитренко О. А.", year="2026")
    seq = ops(N)
    i = seq.index("TOC")
    b.render(seq[:i])
    b.toc()
    b.render(seq[i + 1:])
    return b


def main() -> None:
    extra = json.loads(EXTRA.read_text(encoding="utf-8")) if EXTRA.exists() else {}
    N = build_numbers(extra)
    N.update({"refs": str(len(C.REFS)), "apps": "3"})
    # прохід 1 — порахувати рисунки/таблиці/сторінки
    b = render(N)
    N["figs"], N["tabs"] = str(b.stats["figs"]), str(b.stats["tabs"])
    N.setdefault("pages", "?")
    b.save(OUT)
    upd = ["/usr/bin/python3", str(HERE / "update_toc.py"), str(OUT)]
    res = subprocess.run(upd, capture_output=True, text=True, env={**os.environ, "TMPDIR": os.environ.get("TMPDIR", "/tmp")})
    m = re.search(r"сторінок: (\d+)", res.stdout)
    if m:
        N["pages"] = m.group(1)
    # прохід 2 — з кількістю сторінок у рефераті
    b = render(N)
    b.save(OUT)
    res = subprocess.run(upd + ["--pdf", str(PDF)], capture_output=True, text=True)
    print(res.stdout.strip() or res.stderr.strip())
    # перевірка: немає невирішених чисел і відсутніх рисунків
    from docx import Document
    text = "\n".join(p.text for p in Document(str(OUT)).paragraphs)
    for t in Document(str(OUT)).tables:
        for row in t.rows:
            text += "\n" + " ".join(c.text for c in row.cells)
    missing = sorted(set(re.findall(r"⟨\?([\w-]+)⟩", text)))
    nofig = re.findall(r"\[ВІДСУТНІЙ РИСУНОК: ([^\]]+)\]", text)
    print(f"рисунків: {N['figs']}, таблиць: {N['tabs']}, сторінок: {N['pages']}")
    if missing:
        print("НЕ ЗАПОВНЕНО:", ", ".join(missing))
    if nofig:
        print("НЕМАЄ РИСУНКІВ:", ", ".join(nofig))


if __name__ == "__main__":
    main()
