"""Нормалізація запитів для ключа кешу: порядок слів, регістр, пунктуація,
українські відмінкові закінчення, стоп-слова."""

from __future__ import annotations

import pytest

from app.application.cache import search_cache_key
from app.core.text import normalize_query, stem, tokenize
from app.models.search import SearchRequest


@pytest.mark.parametrize(
    "a,b",
    [
        ("Машинне навчання", "навчання машинного"),
        ("Машинне навчання", "МАШИННИМ НАВЧАННЯМ!!!"),
        ("Історія України", "історії та україни"),
        ("нейронні мережі", "нейронних мереж"),  # мереж/мережі → мереж
        ("Green Energy", "energy, green"),
        ("machine learning", "Learning machines"),
        ("комп’ютерний зір", "комп'ютерний зір"),  # різні апострофи
        ("комп'ютерного зору", "комп`ютерному зору"),  # (чергування зір/зору стемер не покриває)
    ],
)
def test_equivalent_queries_share_key(a, b):
    assert normalize_query(a) == normalize_query(b)


def test_examples_from_contract():
    assert normalize_query("Машинне навчання") == "машин навчан"
    assert normalize_query("Machine LEARNING, deep") == "deep learn machin"


def test_word_order_and_case():
    assert normalize_query("Python Podcast") == normalize_query("podcast PYTHON") == "podcast python"


def test_punctuation_stripped():
    assert normalize_query("«BERT» — що це?!") == "bert"


def test_stop_words_removed():
    assert normalize_query("історія та наука і кіно") == normalize_query("кіно наука історія")
    assert normalize_query("the history of science") == normalize_query("science history")


def test_only_stop_words_not_empty():
    assert normalize_query("the") == "the"
    assert normalize_query("the") != normalize_query("a")


def test_dedupe():
    assert normalize_query("наука науки наукою") == "наук"


def test_short_stems_kept():
    # основа >= 3 символів: короткі слова не обрізаються
    assert stem("ім'я") == "ім'я"
    assert stem("мама") == "мам"
    assert stem("bus") == "bus"
    assert stem("class") == "class"


def test_tokenize_keeps_inner_apostrophe():
    assert tokenize("'комп’ютер' і т.д.") == ["комп'ютер", "і", "т", "д"]


def test_empty_query():
    assert normalize_query("   ") == ""
    assert normalize_query("!!!") == ""


def test_cache_key_format():
    req = SearchRequest(query="Машинне навчання", topic="ml")
    assert search_cache_key(12, req) == "search:v12:машин навчан|ml||||1|20"
    req2 = SearchRequest(query="навчання машинного", topic="ml")
    assert search_cache_key(12, req2) == search_cache_key(12, req)
    assert search_cache_key(13, req2) != search_cache_key(12, req)
    assert search_cache_key(1, SearchRequest(query="x", page=2, year=2024, min_duration=60, max_duration=600)) == \
        "search:v1:x||2024|60|600|2|20"
