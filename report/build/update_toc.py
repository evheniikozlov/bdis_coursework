"""Оновлює зміст (TOC) і поля у .docx через LibreOffice UNO та експортує PDF.

    /usr/bin/python3 report/build/update_toc.py report/Звіт.docx [--pdf out.pdf]

python-docx не вміє рахувати сторінки, тому поле TOC після генерації порожнє. Тут документ
відкривається в LibreOffice (headless), усі покажчики оновлюються (номери сторінок
проставляються), і файл зберігається назад у форматі Word 2007-365. Поле TOC лишається полем —
Word за потреби оновить його сам (F9).
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import uno  # /usr/bin/python3 (python3-uno)
from com.sun.star.beans import PropertyValue  # type: ignore


def prop(name, value):
    p = PropertyValue()
    p.Name, p.Value = name, value
    return p


def main() -> None:
    src = Path(sys.argv[1]).resolve()
    pdf = None
    if "--pdf" in sys.argv:
        pdf = Path(sys.argv[sys.argv.index("--pdf") + 1]).resolve()
    pipe = f"bdis_report_{os.getpid()}"
    profile = Path(os.environ.get("TMPDIR", "/tmp")) / f"lo_profile_{os.getpid()}"
    proc = subprocess.Popen([
        "soffice", "--headless", "--invisible", "--nologo", "--norestore",
        f"-env:UserInstallation=file://{profile}",
        f"--accept=pipe,name={pipe};urp;StarOffice.ComponentContext",
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        local = uno.getComponentContext()
        resolver = local.ServiceManager.createInstanceWithContext("com.sun.star.bridge.UnoUrlResolver", local)
        ctx = None
        for _ in range(60):
            try:
                ctx = resolver.resolve(f"uno:pipe,name={pipe};urp;StarOffice.ComponentContext")
                break
            except Exception:
                time.sleep(0.5)
        if ctx is None:
            raise SystemExit("LibreOffice не запустився")
        desktop = ctx.ServiceManager.createInstanceWithContext("com.sun.star.frame.Desktop", ctx)
        doc = desktop.loadComponentFromURL(uno.systemPathToFileUrl(str(src)), "_blank", 0,
                                           (prop("Hidden", True),))
        # два проходи: після першого оновлення змісту номери сторінок можуть зсунутись
        for _ in range(2):
            idx = doc.getDocumentIndexes()
            for i in range(idx.getCount()):
                idx.getByIndex(i).update()
            doc.getTextFields().refresh()
        doc.storeToURL(uno.systemPathToFileUrl(str(src)),
                       (prop("FilterName", "MS Word 2007 XML"), prop("Overwrite", True)))
        if pdf:
            doc.storeToURL(uno.systemPathToFileUrl(str(pdf)), (prop("FilterName", "writer_pdf_Export"),))
        pages = doc.getCurrentController().getPropertyValue("PageCount")
        print(f"оновлено: {src.name}; сторінок: {pages}")
        doc.close(True)
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    main()
