"""Рендерить текстовий вивід терміналу (напр. pytest -v) у PNG «як у терміналі».

    pytest ... | tee out.txt; python3 report/scripts/term_to_png.py out.txt report/figures/pytest_stub.png [--title "..."] [--max-lines 60]

Рядки з PASSED/passed — зелені, FAILED/ERROR — червоні, SKIPPED — жовті.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--title", default="")
    ap.add_argument("--max-lines", type=int, default=70)
    ap.add_argument("--width", type=int, default=118, help="символів у рядку (довші обрізаються)")
    a = ap.parse_args()

    lines = [ANSI.sub("", l.rstrip("\n")) for l in Path(a.src).read_text(encoding="utf-8").splitlines()]
    if len(lines) > a.max_lines:  # залишаємо початок і підсумок
        head = a.max_lines - 12
        lines = lines[:head] + [f"   … ще {len(lines) - a.max_lines} рядків …"] + lines[-11:]
    if a.title:
        lines = [f"$ {a.title}", ""] + lines
    lines = [l if len(l) <= a.width else l[: a.width - 1] + "…" for l in lines]

    size = 15
    font, bold = ImageFont.truetype(FONT, size), ImageFont.truetype(BOLD, size)
    cw = font.getbbox("M")[2]
    lh = int(size * 1.35)
    pad = 16
    W = pad * 2 + cw * a.width
    H = pad * 2 + lh * len(lines)
    img = Image.new("RGB", (W, H), (30, 30, 34))
    d = ImageDraw.Draw(img)
    for i, l in enumerate(lines):
        color, f = (220, 220, 220), font
        if l.startswith("$ "):
            color, f = (130, 200, 255), bold
        elif re.search(r"\bFAILED\b|\bERROR\b|\bfailed\b|\berror", l):
            color = (255, 110, 110)
        elif re.search(r"\bSKIPPED\b|\bskipped\b", l) and "passed" not in l:
            color = (230, 200, 90)
        elif re.search(r"\bPASSED\b|\bpassed\b", l):
            color = (120, 220, 120)
        if re.match(r"^=+ .* =+$", l):
            f = bold
        d.text((pad, pad + i * lh), l, fill=color, font=f)
    img.save(a.dst)
    print("saved", a.dst, img.size)


if __name__ == "__main__":
    main()
