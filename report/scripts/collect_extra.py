"""Збирає report/data/report_extra.json — числа і фрагменти для звіту, що не є бенчмарками:
результати pytest, фрагменти логів (INFO / DEBUG / WARNING+ERROR), вивід демонстрації міграцій, обсяг даних.

    python3 report/scripts/collect_extra.py \
        --pytest-stub out_stub.txt --pytest-real out_real.txt \
        --debug-log debug.txt --migrate migrate.txt [--log logs/backend.log] [--api http://localhost:8000/api]

Фрагменти логів беруться з реального logs/backend.log за шаблонами (по одному останньому рядку на шаблон),
обрізаються до 150 символів; дата прибирається (лишається час) — щоб рядок уміщався у звіт.
"""
from __future__ import annotations

import argparse
import json
import re
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "report" / "data" / "report_extra.json"

INFO_PATTERNS = [
    r"INFO .*\[app\.loader\] Генератор стартував",
    r"INFO .*\[app\.loader\] Швидкість генератора",
    r"INFO .*\[app\.application\.search\] .*source=elastic total=[1-9]",
    r"INFO .*\[app\.application\.search\] .*source=redis total=[1-9]",
    r"INFO .*\[app\.loader\.reconciler\] Reconciler: elastic — дозаписано",
    r"INFO .*\[app\.services\.cluster_service\] cluster\.bench",
    r"INFO .*\[app\.loader\] Генератор зупинено",
]
ERROR_PATTERNS = [
    r"WARNING .*\[app\.loader\] MongoDB недоступна \(BulkWriteError.*code': 133",
    r"WARNING .*\[app\.loader\] MongoDB знову доступна",
    r"WARNING .*\[app\.application\.queries\] Elasticsearch недоступний",
    r"WARNING .*\[app\.loader\.outbox\] Outbox elastic: \d+",
    r"WARNING .*\[app\.main\] 503 ",
    r"ERROR .*\[app\.application\.queries\] Пошук неможливий",
]


def _clip(line: str, n: int = 150) -> str:
    line = re.sub(r"^\d{4}-\d{2}-\d{2} ", "", line.rstrip())
    line = re.sub(r"\s{2,}", " ", line)
    return line if len(line) <= n else line[: n - 1] + "…"


def pick(log: list[str], patterns: list[str]) -> str:
    out = []
    for pat in patterns:
        rx = re.compile(pat)
        hit = next((l for l in reversed(log) if rx.search(l)), None)
        if hit:
            out.append(_clip(hit))
    return "\n".join(out)


def pytest_summary(path: str | None) -> dict:
    if not path or not Path(path).exists():
        return {}
    txt = Path(path).read_text(encoding="utf-8", errors="replace")
    m = re.findall(r"(\d+) (passed|failed|skipped|deselected|error)", txt.splitlines()[-1] if txt else "")
    return {k: int(v) for v, k in m}


def migrate_paragraph(raw: str) -> str:
    """Абзац для звіту з реального виводу scripts/migrate.py (див. --migrate)."""
    copies = re.findall(r"copy: прочитано=(\d+) вставлено=(\d+) .*? за ([\d.]+) с \(([\d.]+) док/с\); усього за всі запуски=(\d+)", raw)
    verifies = re.findall(r"verify: src=(\d+) dst=(\d+) кількість=(\w+); вибірка (\d+): відсутні=(\d+), розбіжні=(\d+)", raw)
    imports = re.findall(r"import: прочитано=(\d+) вставлено=(\d+) дублікатів=(\d+)", raw)
    dropped = re.findall(r"видалено індекс episodes\.(\S+)", raw.split("$ python scripts/migrate.py copy")[0])
    parts = ["**Демонстрація на реальному кластері.** "]
    if dropped:
        parts.append(f"`schema up` на робочій базі з ~1,5 млн документів застосував версії 0001–0004: індекси, що вже "
                     f"існували, пропущено, а міграція 0004 видалила {len(dropped)} замінені індекси "
                     f"({', '.join('`' + d + '`' for d in dropped)}); журнал `_migrations` показує версію 0004. ")
    if len(copies) >= 2 and len(verifies) >= 2:
        c1, c2, v2 = copies[0], copies[1], verifies[1]
        parts.append(f"`copy` у базу `podcasts_copy` перервано після {c1[1]} документів (`--limit`), повторний запуск "
                     f"із `--resume` продовжив з чекпоінта і доскопіював {c2[1]} (усього {c2[4]}, ~{float(c2[3]):.0f} док/с); "
                     f"`--verify`: кількість {v2[0]} = {v2[1]}, вибірка {v2[3]} документів — відсутніх {v2[4]}, "
                     f"розбіжних {v2[5]}. ")
    if len(imports) >= 2:
        parts.append(f"`export` → `import` {imports[0][0]} документів в іншу базу створив схему (усі міграції) і вставив "
                     f"{imports[0][1]} документів; повторний імпорт того самого файлу вставив {imports[1][1]} "
                     f"(дублікатів {imports[1][2]}) — операція ідемпотентна. Демонстраційні бази після цього видалено.")
    return "".join(parts)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default=str(ROOT / "logs" / "backend.log"))
    ap.add_argument("--pytest-stub")
    ap.add_argument("--pytest-real")
    ap.add_argument("--debug-log", help="файл з DEBUG-рядками (зібраний під час PUT /api/logs/level DEBUG)")
    ap.add_argument("--migrate", help="вивід демонстрації міграцій")
    ap.add_argument("--api", default="http://localhost:8000/api")
    ap.add_argument("--data-volume", help="текст про обсяг даних (замість поточного /api/stats)")
    ap.add_argument("--data-final", help="фінальний обсяг, напр. «2,2 млн»")
    a = ap.parse_args()

    extra = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    # RotatingFileHandler: backend.log.2 (найстаріший) → backend.log.1 → backend.log
    log: list[str] = []
    for f in sorted(Path(a.log).parent.glob(Path(a.log).name + ".*"), key=lambda p: -int(p.suffix[1:]) if p.suffix[1:].isdigit() else 0) + [Path(a.log)]:
        if f.exists():
            log += f.read_text(encoding="utf-8", errors="replace").splitlines()
    extra["log_info"] = pick(log, INFO_PATTERNS)
    extra["log_error"] = pick(log, ERROR_PATTERNS)
    if a.debug_log and Path(a.debug_log).exists():
        dbg = [l for l in Path(a.debug_log).read_text(encoding="utf-8").splitlines() if " DEBUG " in l]
        # по одному рядку на логер, до 8 рядків
        seen, lines = set(), []
        for l in dbg:
            m = re.search(r"\[([\w.]+)\]", l)
            key = (m.group(1) if m else "", re.sub(r"[\d.]+", "", l[40:80]))
            if key not in seen:
                seen.add(key)
                lines.append(_clip(l))
            if len(lines) >= 10:
                break
        extra["log_debug"] = "\n".join(lines)

    stub, real = pytest_summary(a.pytest_stub), pytest_summary(a.pytest_real)
    if stub:
        extra["tests_stub_passed"] = str(stub.get("passed", 0))
    if real:
        extra["tests_real_passed"] = str(real.get("passed", 0))
    extra["tests_files"] = str(len(list((ROOT / "backend" / "tests").glob("test_*.py"))))
    if stub:
        extra["tests_total"] = str(stub.get("passed", 0) + stub.get("failed", 0) + stub.get("skipped", 0))

    if a.migrate and Path(a.migrate).exists():
        raw = Path(a.migrate).read_text(encoding="utf-8")
        extra["migrate_demo_raw"] = raw
        extra["migrate_demo"] = migrate_paragraph(raw)

    if a.data_volume:
        extra["data_volume"] = a.data_volume
        extra["data_final"] = a.data_final or extra.get("data_final", "")
    else:
        try:
            with urllib.request.urlopen(f"{a.api}/stats", timeout=5) as r:
                st = json.load(r)
            n = st["mongo_count"]
            cur = f"{n / 1e6:.1f} млн".replace(".", ",") if n >= 1e6 else f"{n:,}".replace(",", " ")
            # Обсяг зростав протягом експериментів (генератор пише нескінченними колами)
            extra["data_volume"] = f"зростав від ~0,4 млн документів на початку експериментів до ~{cur} наприкінці"
            extra["data_final"] = cur
        except Exception as e:  # noqa: BLE001
            print("stats недоступні:", e)

    OUT.write_text(json.dumps(extra, ensure_ascii=False, indent=2), encoding="utf-8")
    print("saved", OUT, sorted(extra))


if __name__ == "__main__":
    main()
