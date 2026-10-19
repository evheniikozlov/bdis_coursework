#!/usr/bin/env python3
"""
Генератор синтетичного JSONL-корпусу подкастів.

Запуск:
    python generate_corpus.py --episodes 50000 --out corpus.jsonl
"""

from __future__ import annotations

import argparse
import json
import logging
import random
import sys
from datetime import date, timedelta
from typing import Any

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Дані: теми, шаблони, імена
# ---------------------------------------------------------------------------

TOPICS: dict[str, list[str]] = {
    "ml": [
        "нейромережі", "трансформери", "градієнтний спуск", "датасет",
        "перенавчання", "ембединги", "класифікатор", "функція втрат",
        "машинне навчання", "інференс",
    ],
    "startups": [
        "венчурний капітал", "раунд інвестицій", "юніт-економіка",
        "піввот", "продукт-маркет фіт", "стартап", "засновник",
        "MVP", "рантвей", "трекшн",
    ],
    "history": [
        "індустріалізація", "архівні документи", "історіографія",
        "першоджерела", "хронологія", "радянський період",
        "колективізація", "статистика перепису",
    ],
    "science": [
        "квантова механіка", "чорні діри", "еволюція", "нейрони",
        "гіпотеза", "експеримент", "спостереження", "теорія відносності",
    ],
    "cinema": [
        "режисер", "монтаж", "сценарій", "оператор-постановник",
        "прем'єра", "кінофестиваль", "довгий кадр", "звукорежисура",
    ],
}

FILLER: list[str] = [
    "сьогодні", "також", "розмова", "гість", "детально", "питання",
    "думка", "приклад", "історія", "підхід", "досвід", "команда",
    "проєкт", "рішення", "ідея", "практика", "висновок", "контекст",
]

TITLE_TEMPLATES: list[str] = [
    "Все про {kw}",
    "{kw}: розбір по суті",
    "Як влаштовано {kw}",
    "Випуск про {kw} та {kw2}",
    "{kw} простими словами",
    "Розмова про {kw}",
    "{kw} і {kw2}: що варто знати",
    "Глибоке занурення: {kw}",
    "{kw} — міфи та реальність",
    "Практичний гайд: {kw}",
    "{kw}: з чого почати",
]

DESC_OPENINGS: list[str] = [
    "Тема цього випуску — {kw}.",
    "Головний сюжет розмови: {kw} та {kw2}.",
    "Цей епізод присвячений темі «{kw}».",
    "У фокусі — {kw} і все, що навколо неї.",
    "Розбираємо велику тему: {kw}.",
]

DESC_BODY: list[str] = [
    "Ключові поняття випуску: {kw}, {kw2}, {fill}.",
    "Окремий блок — про {kw} і чому це важливо.",
    "Обговорюємо: {kw}, {kw2} та практичні приклади.",
    "Другий розділ — {kw}: розбір, {fill} і поширені помилки.",
    "Торкаємось і суміжних питань: {kw2}, {fill}.",
    "Багато уваги приділяємо темі {kw2}.",
    "Практична частина — як {kw} працює на реальних кейсах.",
    "Розділи випуску: вступ, {kw}, {kw2}, підсумки.",
]

DESC_GUEST: list[str] = [
    "Гість епізоду — {guest}, з ним говоримо про {kw}.",
    "До розмови долучається {guest}.",
    "У студії — {guest}; головна тема бесіди: {kw}.",
]

DESC_CLOSINGS: list[str] = [
    "Насамкінець — відповіді на питання та підсумки по темі {kw}.",
    "У фіналі повертаємось до {kw} й підбиваємо підсумки.",
    "Таймкоди, лінки та джерела — в описі.",
    "Слухайте до кінця: {fill} і головні висновки.",
]

FIRST_NAMES: list[str] = [
    "Олег", "Ірина", "Максим", "Наталя", "Андрій", "Софія",
    "Дмитро", "Олена", "Богдан", "Марія", "Сергій", "Юлія",
    "Тарас", "Катерина", "Ігор", "Вікторія", "Роман", "Оксана",
    "Артем", "Анна", "Володимир", "Тетяна", "Павло", "Дарина",
    "Микола", "Христина", "Василь", "Аліна", "Юрій", "Людмила",
    "Денис", "Ольга", "Віктор", "Галина", "Степан", "Зоряна",
]

LAST_NAMES: list[str] = [
    "Коваленко", "Шевченко", "Бондаренко", "Ткаченко", "Мельник",
    "Кравчук", "Поліщук", "Савченко", "Гриценко", "Лисенко",
    "Марченко", "Руденко", "Панченко", "Романюк", "Захарченко",
    "Дмитренко", "Іванченко", "Петренко", "Сидоренко", "Литвиненко",
    "Мороз", "Бойко", "Кравченко", "Олійник", "Пономаренко",
    "Ковальчук", "Ткачук", "Шевчук", "Мазур", "Гончар",
    "Кузьменко", "Данилюк", "Гаврилюк", "Наконечний",
]

MIN_DURATION_SEC = 300
MAX_DURATION_SEC = 10800
MEAN_DURATION_SEC = 3600
STD_DURATION_SEC = 1200

PROGRESS_LOG_EVERY = 10_000

# ---------------------------------------------------------------------------
# Генерація сутностей
# ---------------------------------------------------------------------------


def build_people(n: int, rng: random.Random) -> list[dict[str, str]]:
    """Створює пул людей (спільний для ведучих і гостей).

    Пул навмисне менший за кількість епізодів, тож перетини
    виникають самі собою, збагачуючи граф.
    """
    combos = [f"{f} {l}" for f in FIRST_NAMES for l in LAST_NAMES]
    rng.shuffle(combos)
    return [
        {"person_id": f"p_{i:05d}", "name": combos[i % len(combos)]}
        for i in range(n)
    ]


def build_shows(
    n_shows: int,
    people: list[dict[str, str]],
    rng: random.Random,
) -> list[dict[str, Any]]:
    """Створює пул шоу з фіксованими темами та ведучими."""
    topic_keys = list(TOPICS)
    shows: list[dict[str, Any]] = []
    for i in range(n_shows):
        topics = [rng.choice(topic_keys)]
        if rng.random() < 0.25:
            topics.append(rng.choice(topic_keys))
        hosts = rng.sample(people, k=rng.randint(1, 2))
        shows.append({
            "show_id": f"show_{i:04d}",
            "show_title": f"Подкаст «{rng.choice(FILLER).capitalize()}»",
            "topics": sorted(set(topics)),
            "host_ids": [h["person_id"] for h in hosts],
            "host_names": [h["name"] for h in hosts],
        })
    return shows


def _format_template(
    tmpl: str,
    keywords: list[str],
    guest_name: str,
    rng: random.Random,
) -> str:
    """Заповнює шаблон випадковими ключовими словами та fillers."""
    return tmpl.format(
        kw=rng.choice(keywords),
        kw2=rng.choice(keywords),
        fill=rng.choice(FILLER),
        guest=guest_name,
    )


def make_text(
    topics: list[str],
    guest_names: list[str],
    rng: random.Random,
) -> tuple[str, str]:
    """Генерує заголовок та опис епізоду.

    Опис структурований (вступ -> тіло -> гість -> фінал) і згадує
    реальні сутності графа (гостя), тож сніпети в пошуку виглядають
    як справжні нотатки до випуску.
    """
    keywords = [kw for t in topics for kw in TOPICS[t]]
    guest_name = guest_names[0] if guest_names else "гість"

    def fmt(tmpl: str) -> str:
        return _format_template(tmpl, keywords, guest_name, rng)

    title = fmt(rng.choice(TITLE_TEMPLATES)).capitalize()

    parts = [fmt(rng.choice(DESC_OPENINGS))]
    for tmpl in rng.sample(DESC_BODY, k=rng.randint(2, 4)):
        parts.append(fmt(tmpl))
    if guest_names and rng.random() < 0.8:
        parts.append(fmt(rng.choice(DESC_GUEST)))
    parts.append(fmt(rng.choice(DESC_CLOSINGS)))

    return title, " ".join(parts)


def _clamp(value: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, value))


def make_episode(
    idx: int,
    shows: list[dict[str, Any]],
    people: list[dict[str, str]],
    start: date,
    span_days: int,
    rng: random.Random,
) -> dict[str, Any]:
    """Генерує один епізод подкасту."""
    show = rng.choice(shows)
    topics = show["topics"]

    n_guests = rng.choices([0, 1, 2, 3], weights=[15, 45, 30, 10])[0]
    guests = rng.sample(people, k=n_guests) if n_guests else []

    title, desc = make_text(topics, [g["name"] for g in guests], rng)

    published = start + timedelta(days=rng.randint(0, span_days))
    duration = _clamp(
        int(rng.gauss(MEAN_DURATION_SEC, STD_DURATION_SEC)),
        MIN_DURATION_SEC,
        MAX_DURATION_SEC,
    )

    return {
        "episode_id": f"ep_{idx:07d}",
        "show_id": show["show_id"],
        "show_title": show["show_title"],
        "title": title,
        "description": desc,
        "topics": topics,
        "host_ids": show["host_ids"],
        "guest_ids": [g["person_id"] for g in guests],
        "guest_names": [g["name"] for g in guests],
        "published": published.isoformat(),
        "year": published.year,
        "duration_sec": duration,
        "language": rng.choices(["uk", "en"], weights=[80, 20])[0],
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Генератор JSONL-корпусу подкастів")
    ap.add_argument("--episodes", type=int, default=50_000)
    ap.add_argument("--shows", type=int, default=200)
    ap.add_argument(
        "--people", type=int, default=800,
        help="пул людей; менше за episodes -> більше перетинів у графі",
    )
    ap.add_argument("--start-date", default="2023-01-01")
    ap.add_argument(
        "--days", type=int, default=1000,
        help="діапазон дат публікації від start-date",
    )
    ap.add_argument(
        "--seed", type=int, default=42,
        help="фіксований seed -> відтворюваний корпус",
    )
    ap.add_argument("--out", default="corpus.jsonl")
    ap.add_argument("--log-file", default=None, help="файл для логів (за замовчуванням stderr)")
    return ap.parse_args(argv)


def validate_args(args: argparse.Namespace) -> None:
    if args.episodes <= 0:
        raise ValueError(f"--episodes має бути > 0, отримано {args.episodes}")
    if args.shows <= 0:
        raise ValueError(f"--shows має бути > 0, отримано {args.shows}")
    if args.people < args.shows * 2:
        raise ValueError(
            f"--people ({args.people}) замалий для {args.shows} шоу "
            f"(потрібно мінімум {args.shows * 2})"
        )
    if args.days <= 0:
        raise ValueError(f"--days має бути > 0, отримано {args.days}")


def generate(args: argparse.Namespace) -> None:
    validate_args(args)

    rng = random.Random(args.seed)
    people = build_people(args.people, rng)
    shows = build_shows(args.shows, people, rng)
    start = date.fromisoformat(args.start_date)

    log.info(
        "Генерація %d епізодів (%d шоу, %d людей) -> %s",
        args.episodes, args.shows, args.people, args.out,
    )

    with open(args.out, "w", encoding="utf-8", buffering=1 << 20) as f:
        for i in range(args.episodes):
            ep = make_episode(i, shows, people, start, args.days, rng)
            f.write(json.dumps(ep, ensure_ascii=False))
            f.write("\n")

            if (i + 1) % PROGRESS_LOG_EVERY == 0:
                log.info("  %d / %d епізодів записано", i + 1, args.episodes)

    avg_appearances = args.episodes / args.people
    log.info(
        "Готово: %d епізодів -> %s  |  ~%.0f появ на людину",
        args.episodes, args.out, avg_appearances,
    )


def main() -> None:
    args = parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-5s  %(message)s",
        datefmt="%H:%M:%S",
        filename=args.log_file,
    )
    try:
        generate(args)
    except (ValueError, OSError) as exc:
        log.error("%s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
