"""Нормалізація пошукових запитів для ключа кешу (чисті функції, без I/O).

Конвеєр:
  1. lowercase + уніфікація апострофів (’ ʼ ` ‘ → ')
  2. видалення пунктуації (апостроф усередині слова лишається: "комп'ютер")
  3. видалення стоп-слів (UA + EN; якщо запит складався лише зі стоп-слів —
     вони лишаються, щоб "the" і "a" не злиплися в порожній ключ)
  4. простий стемер (власний, без зовнішніх бібліотек): відкидає одне
     найдовше відмінкове/числове закінчення, основа >= 3 символів;
     для кирилиці додатково спрощує подвоєну приголосну в кінці основи
     (навчанн → навчан, машинн → машин)
  5. дедуплікація + сортування

Приклади (вхід → нормалізований ключ):
  "Машинне навчання"        → "машин навчан"
  "навчання машинного"      → "машин навчан"
  "Машинним  навчанням!!!"  → "машин навчан"
  "Історія України"         → "україн історі"
  "історії та україни"      → "україн історі"
  "Machine LEARNING, deep"  → "deep learn machin"
  "learning machines"       → "learn machin"   (≈ "machine learning" → "learn machin")
  "комп’ютерний зір"        → "зір комп'ютерн"
"""

from __future__ import annotations

import re

_APOSTROPHES = str.maketrans({"’": "'", "ʼ": "'", "`": "'", "‘": "'", "ʹ": "'", "′": "'"})
# Усе, що не літера/цифра/апостроф — роздільник
_NON_WORD = re.compile(r"[^\w']+", re.UNICODE)
_CYRILLIC = re.compile(r"[а-яіїєґ]")

STOP_WORDS_UA = frozenset(
    """
    і й та а але або чи ні не ну же ж би б бо ще вже лише тільки навіть
    в у на з із зі зо до від по про для за під над між через при о об коло без
    що як це цей ця ці цього цієї цих той те ті того тієї тих там тут так
    я ти він вона воно ми ви вони його її їх їм йому мене тебе нас вас себе
    є був була було були буде мій моя моє мої твій свій своя свої який яка яке які
    """.split()
)

STOP_WORDS_EN = frozenset(
    """
    a an the and or but if of in on at to for with by from as is are was were be been
    it its this that these those into about than then so not no do does did
    """.split()
)

STOP_WORDS = STOP_WORDS_UA | STOP_WORDS_EN

# Закінчення від найдовших до найкоротших (перевіряються саме в цьому порядку)
UA_SUFFIXES: tuple[str, ...] = tuple(
    sorted(
        {
            # прикметники / займенникові форми
            "ього", "ьому", "ого", "ому", "ими", "іми", "ій", "ий", "их", "им", "ої", "ою", "ею", "єю",
            # іменники: множина / відмінки
            "ами", "ями", "ові", "еві", "єві", "ів", "їв", "ах", "ях", "ам", "ям", "ом", "ем", "єм",
            # однобуквені закінчення
            "а", "у", "і", "и", "е", "о", "я", "ю", "ь", "є", "ї",
        },
        key=len,
        reverse=True,
    )
)
EN_SUFFIXES: tuple[str, ...] = ("ing", "ies", "ed", "es", "s")

MIN_STEM = 3
_VOWELS_UA = set("аеєиіїоуюя")


def unify(text: str) -> str:
    """lowercase + однаковий апостроф."""
    return text.lower().translate(_APOSTROPHES)


def tokenize(text: str) -> list[str]:
    """Розбиття на слова без пунктуації; апострофи на краях слова відкидаються."""
    out: list[str] = []
    for raw in _NON_WORD.split(unify(text)):
        w = raw.strip("'_")
        if w:
            out.append(w)
    return out


def stem(word: str) -> str:
    """Відкидає одне закінчення (найдовше, що підходить), основа >= MIN_STEM."""
    if len(word) <= MIN_STEM or word.isdigit():
        return word
    if _CYRILLIC.search(word):
        letters = len(word.replace("'", ""))  # апостроф не рахується в довжину основи
        for suf in UA_SUFFIXES:
            if word.endswith(suf) and letters - len(suf) >= MIN_STEM:
                word = word[: -len(suf)]
                break
        # подвоєна приголосна в кінці основи: навчанн → навчан, машинн → машин
        if len(word) > MIN_STEM and word[-1] == word[-2] and word[-1] not in _VOWELS_UA:
            word = word[:-1]
        return word
    # латиниця
    for suf in EN_SUFFIXES:
        if word.endswith(suf) and len(word) - len(suf) >= MIN_STEM:
            if suf == "s" and word.endswith("ss"):
                break  # class, boss — не множина
            word = word[: -len(suf)]
            break
    # learning → learn; machines → machin; machine → machin (кінцева -e)
    if len(word) > MIN_STEM + 1 and word.endswith("e"):
        word = word[:-1]
    return word


def normalize_query(query: str) -> str:
    """Нормалізований ключ запиту (без фільтрів). Див. приклади у docstring модуля."""
    tokens = tokenize(query)
    meaningful = [t for t in tokens if t not in STOP_WORDS]
    if not meaningful:
        meaningful = tokens  # запит лише зі стоп-слів — не викидаємо все
    return " ".join(sorted({stem(t) for t in meaningful}))
