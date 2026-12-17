"""Elasticsearch сервіс — повнотекстовий пошук (Назар).

Індексує: title, description, transcript (+ show_title, guest_names).
Фічі: multi-match з fuzziness, highlighting, фасети (topics, years), suggest.

Нові документи стають видимими для пошуку через ~2 с: refresh_interval=2s,
bulk виконується з refresh=False — ми не форсуємо refresh на кожен батч
(дорого), але й не вимикаємо його (-1), інакше кеш оновлювався б, а
результати пошуку — ні. 2 с < інтервалу епохи кешу (5 с), тож після
інвалідації кешу пошук уже бачить нові документи.

Translog durability=async (fsync раз на 5 с замість кожного bulk): на
одному ноутбуці всі БД ділять один диск, і fsync на кожен bulk ES був
головним споживачем I/O. Ризик — втрата ≤5 с індексації при падінні ES;
це прийнятно, бо ES — похідне сховище: джерело правди MongoDB, а
відновлення робить outbox/resync.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from elasticsearch import AsyncElasticsearch, BadRequestError, NotFoundError, helpers

from app.config import settings
from app.core.errors import PartialBulkError
from app.models.search import SearchHit, SearchRequest, SearchResponse, Suggestion
from app.services.base import ElasticServiceBase

log = logging.getLogger(__name__)

INDEX_NAME = "podcasts_episodes"

INDEX_SETTINGS: dict[str, Any] = {
    # Один вузол ES: 1 primary shard достатньо для нашого обсягу, а репліки
    # нікуди розмістити (репліка не може жити на тому ж вузлі, що й primary) —
    # з replicas>=1 індекс був би вічно "yellow" через unassigned shards.
    "number_of_shards": 1,
    "number_of_replicas": 0,
    "refresh_interval": "2s",
    # Stored fields (_source з транскриптом) стискаються DEFLATE замість LZ4:
    # більше CPU, але менше байтів на диск — на нашому I/O-обмеженому стенді вигідно
    "codec": "best_compression",
    "translog": {"durability": "async", "sync_interval": "5s"},
    "analysis": {
        "analyzer": {
            # Без плагінів: standard-токенізатор + lowercase + asciifolding
            # (зводить діакритику латиниці; кирилицю не чіпає).
            "uk_folding": {
                "type": "custom",
                "tokenizer": "standard",
                "filter": ["lowercase", "asciifolding"],
            }
        }
    },
}

SEARCH_TIMEOUT_SEC = 2.0

INDEX_MAPPINGS: dict[str, Any] = {
    "properties": {
        "episode_id": {"type": "keyword"},
        "show_id": {"type": "keyword"},
        "show_title": {"type": "text", "analyzer": "uk_folding"},
        "title": {"type": "text", "analyzer": "uk_folding"},
        # index_options=offsets: позиції символів зберігаються в індексі, тож
        # підсвічування (unified highlighter) бере їх із postings і не
        # переаналізовує ~15 КБ транскрипту для кожного знайденого документа.
        "description": {"type": "text", "analyzer": "uk_folding", "index_options": "offsets"},
        "transcript": {"type": "text", "analyzer": "uk_folding", "index_options": "offsets"},
        "guest_names": {"type": "text", "analyzer": "uk_folding"},
        "topics": {"type": "keyword"},
        "year": {"type": "integer"},
        "duration_sec": {"type": "integer"},
        "published": {"type": "date", "format": "yyyy-MM-dd"},
    }
}

# Абсолютні пороги вільного місця замість відсоткових: на великому диску
# 90% зайнятості — це ще десятки ГБ вільних, а ES вже блокує індекс
# (read_only_allow_delete). Значення = скільки місця має лишатися вільним.
DISK_WATERMARKS = {
    "cluster.routing.allocation.disk.watermark.low": "4gb",
    "cluster.routing.allocation.disk.watermark.high": "2gb",
    "cluster.routing.allocation.disk.watermark.flood_stage": "1gb",
}


def to_es_doc(episode: dict[str, Any]) -> dict[str, Any]:
    guest_names = episode.get("guest_names", [])
    guest_names_str = " ".join(guest_names) if isinstance(guest_names, list) else str(guest_names or "")
    published = episode.get("published") or None
    return {
        "episode_id": episode.get("episode_id"),
        "show_id": episode.get("show_id", ""),
        "show_title": episode.get("show_title", ""),
        "title": episode.get("title", ""),
        "description": episode.get("description", ""),
        "transcript": episode.get("transcript", ""),
        "guest_names": guest_names_str,
        "topics": episode.get("topics", []),
        "year": episode.get("year"),
        "duration_sec": episode.get("duration_sec", 0),
        "published": str(published)[:10] if published else None,
    }



# Сортування видачі пошуку (SearchRequest.sort)
SORTS = {
    "newest": ("published", "desc"),
    "oldest": ("published", "asc"),
    "longest": ("duration_sec", "desc"),
    "shortest": ("duration_sec", "asc"),
}

class ElasticService(ElasticServiceBase):
    def __init__(self) -> None:
        self.client = AsyncElasticsearch(
            settings.elastic_url,
            request_timeout=10,
            max_retries=1,
            retry_on_timeout=False,
        )
        self.index = INDEX_NAME
        self._last_status = ""

    # --- Lifecycle ---

    async def startup(self) -> None:
        # 1) Зв'язок (кидає ConnectionError, якщо ES ще не піднявся —
        #    dependencies повторить startup пізніше)
        await self.client.info()
        # 2) Пороги диску — best effort (може бути заборонено правами)
        try:
            await self.client.cluster.put_settings(persistent=DISK_WATERMARKS)
        except Exception as e:
            log.warning("Не вдалося встановити disk watermarks: %s", e)
        # 3) Індекс (гонка створення з іншим процесом — не помилка)
        await self._ensure_index()
        log.info("ElasticService started (%s, index=%s)", settings.elastic_url, self.index)

    async def _ensure_index(self) -> None:
        if await self.client.indices.exists(index=self.index):
            # Динамічні налаштування застосовуємо і до вже існуючого індексу
            try:
                await self.client.indices.put_settings(
                    index=self.index,
                    settings={"refresh_interval": INDEX_SETTINGS["refresh_interval"],
                              "translog": INDEX_SETTINGS["translog"]},
                )
            except Exception as e:
                log.warning("Не вдалося оновити налаштування індексу: %s", e)
            return
        try:
            await self.client.indices.create(index=self.index, settings=INDEX_SETTINGS, mappings=INDEX_MAPPINGS)
        except BadRequestError as e:
            if "resource_already_exists_exception" not in str(e):
                raise

    async def shutdown(self) -> None:
        await self.client.close()

    async def ping(self) -> float:
        t0 = time.perf_counter()
        health = await self.client.options(request_timeout=2).cluster.health()
        self._last_status = str(health.get("status", ""))
        return round((time.perf_counter() - t0) * 1000, 2)

    async def cluster_status(self) -> str:
        return self._last_status

    # --- Запис ---

    async def index_episode(self, episode: dict[str, Any]) -> None:
        t0 = time.perf_counter()
        doc = to_es_doc(episode)
        await self.client.index(index=self.index, id=doc["episode_id"], document=doc)
        log.debug("elastic.index %.1fms id=%s", (time.perf_counter() - t0) * 1000, doc["episode_id"])

    async def bulk_index_episodes(self, episodes: list[dict[str, Any]]) -> int:
        """Bulk-індексація. Мережеві помилки — виняток; часткові збої
        окремих документів — PartialBulkError(failed_ids) (щоб покласти їх в outbox)."""
        if not episodes:
            return 0
        t0 = time.perf_counter()
        actions = []
        for episode in episodes:
            doc = to_es_doc(episode)
            actions.append({"_index": self.index, "_id": doc["episode_id"], "_source": doc})

        success, errors = await helpers.async_bulk(
            self.client, actions, raise_on_error=False, refresh=False, chunk_size=500
        )
        ms = (time.perf_counter() - t0) * 1000
        log.debug("elastic.bulk_index %.1fms batch=%d ok=%d", ms, len(episodes), success)
        if errors:
            failed = []
            for err in errors:
                info = next(iter(err.values()), {}) if isinstance(err, dict) else {}
                if info.get("_id"):
                    failed.append(str(info["_id"]))
            log.warning("elastic.bulk_index: %d з %d документів не записано", len(failed) or len(errors), len(episodes))
            raise PartialBulkError(failed or [str(e.get("episode_id")) for e in episodes])
        return success

    async def delete_episode(self, episode_id: str) -> bool:
        t0 = time.perf_counter()
        try:
            await self.client.delete(index=self.index, id=episode_id)
            deleted = True
        except NotFoundError:
            deleted = False
        log.debug("elastic.delete %.1fms id=%s", (time.perf_counter() - t0) * 1000, episode_id)
        return deleted

    async def refresh(self) -> None:
        await self.client.indices.refresh(index=self.index)

    # --- Пошук ---

    async def count_filtered(self, topic: str | None = None, year: int | None = None,
                             min_duration: int | None = None, max_duration: int | None = None) -> int:
        """Точна кількість епізодів за фільтрами каталогу (лише filter-контекст, без скорингу:
        мілісекунди на мільйонах документів). Каталог бере total звідси, а не з count у MongoDB,
        який на шардованій колекції читає документи з диска (секунди) — CQRS read model."""
        filters: list[dict[str, Any]] = []
        if topic:
            filters.append({"term": {"topics": topic}})
        if year:
            filters.append({"term": {"year": year}})
        rng = {k: v for k, v in (("gte", min_duration), ("lte", max_duration)) if v}
        if rng:
            filters.append({"range": {"duration_sec": rng}})
        res = await self.client.options(request_timeout=SEARCH_TIMEOUT_SEC).count(
            index=self.index, body={"query": {"bool": {"filter": filters}}})
        return int(res["count"])

    async def search(self, request: SearchRequest) -> SearchResponse:
        t0 = time.perf_counter()
        filters: list[dict[str, Any]] = []
        if request.topic:
            filters.append({"term": {"topics": request.topic}})
        if request.year:
            filters.append({"term": {"year": request.year}})
        if request.min_duration or request.max_duration:
            duration_range: dict[str, int] = {}
            if request.min_duration:
                duration_range["gte"] = request.min_duration
            if request.max_duration:
                duration_range["lte"] = request.max_duration
            filters.append({"range": {"duration_sec": duration_range}})

        body = {
            "query": {
                "bool": {
                    # Нечіткий пошук (fuzziness) — лише по коротких полях: на
                    # транскриптах (~15 КБ) розширення термів з помилками
                    # роздувало запит до сотень мс. Транскрипт — точний match.
                    "should": [
                        {"multi_match": {
                            "query": request.query,
                            "fields": ["title^3", "description^2", "show_title", "guest_names"],
                            "fuzziness": "AUTO",
                            "prefix_length": 2,
                            "max_expansions": 20,
                            # AND: документ має містити всі слова запиту —
                            # релевантніше і в рази менше кандидатів для скорингу
                            "operator": "and",
                        }},
                        {"match": {"transcript": {"query": request.query, "operator": "and"}}},
                    ],
                    "minimum_should_match": 1,
                    "filter": filters,
                }
            },
            "highlight": {
                # Підсвічування — окремим ТОЧНИМ запитом (без fuzziness). Підсвічувач
                # розгортає нечіткі терми заново для кожного з 20 хітів; профілювання
                # на 1,5 млн документів: повний запит p50 115 мс, без fuzzy-підсвічування
                # 25 мс (на 0,4 млн: ~150 → ~30 мс для транскрипту). Підсвічуються слова
                # запиту як є — для користувача різниця непомітна.
                "highlight_query": {"multi_match": {
                    "query": request.query,
                    "fields": ["title", "description", "transcript"],
                }},
                "fields": {
                    "title": {},
                    "description": {"fragment_size": 150},
                    "transcript": {"fragment_size": 200, "number_of_fragments": 2},
                },
            },
            "aggs": {
                "topics": {"terms": {"field": "topics"}},
                "years": {"terms": {"field": "year"}},
            },
            "_source": ["episode_id", "show_title", "title", "topics", "published", "duration_sec"],
            # Точний total: фасети (aggs topics/years) і так проходять УСІ збіги, тож обмеження
            # лічби (раніше 10 000) нічого не економило (виміряно: 40 мс з точним total проти 67 мс
            # з обмеженням), але ховало різницю між фільтрами — «≤ 40 хв» і «40–50 хв» показували
            # однакові «10 000+» і однакову кількість сторінок
            "track_total_hits": True,
            "from": (request.page - 1) * request.page_size,
            "size": request.page_size,
        }
        if request.sort != "relevance":
            # явне сортування: ES не рахує _score для порядку; при рівних значеннях — за релевантністю
            field, order = SORTS[request.sort]
            body["sort"] = [{field: {"order": order}}, "_score"]

        # Короткий таймаут саме для пошуку (bulk лишається з 10 с): коли ES
        # зависає (напр. graceful shutdown — з'єднання приймає, але не відповідає),
        # користувач за 2 с отримує fallback з MongoDB, а breaker відкривається.
        res = await self.client.options(request_timeout=SEARCH_TIMEOUT_SEC).search(index=self.index, body=body)

        hits = []
        for hit in res["hits"]["hits"]:
            source = hit["_source"]
            hits.append(SearchHit(
                episode_id=source.get("episode_id", ""),
                show_title=source.get("show_title", ""),
                title=source.get("title", ""),
                topics=source.get("topics", []),
                published=source.get("published") or "",
                duration_sec=source.get("duration_sec") or 0,
                score=hit.get("_score") or 0.0,
                highlights={f: list(frags) for f, frags in hit.get("highlight", {}).items()},
            ))

        facets: dict[str, dict[str, int]] = {}
        aggs = res.get("aggregations", {})
        if "topics" in aggs:
            facets["topics"] = {b["key"]: b["doc_count"] for b in aggs["topics"]["buckets"]}
        if "years" in aggs:
            facets["years"] = {str(b["key"]): b["doc_count"] for b in aggs["years"]["buckets"]}

        log.debug("elastic.search %.1fms q=%r total=%d", (time.perf_counter() - t0) * 1000,
                  request.query, res["hits"]["total"]["value"])
        return SearchResponse(
            hits=hits,
            total=res["hits"]["total"]["value"],
            page=request.page,
            page_size=request.page_size,
            facets=facets,
            source="elastic",
        )

    async def suggest(self, prefix: str, field: str = "title") -> list[Suggestion]:
        if field not in ("title", "show_title", "description", "guest_names"):
            field = "title"
        body = {
            "query": {"match_phrase_prefix": {field: {"query": prefix}}},
            "size": 5,
            "_source": [field],
        }
        res = await self.client.options(request_timeout=SEARCH_TIMEOUT_SEC).search(index=self.index, body=body)
        suggestions = []
        seen = set()
        for hit in res["hits"]["hits"]:
            text = hit["_source"].get(field, "")
            if text and text not in seen:
                seen.add(text)
                suggestions.append(Suggestion(text=text, score=hit.get("_score") or 0.0))
        return suggestions

    async def total_indexed(self) -> int:
        try:
            result = await self.client.count(index=self.index)
            return result["count"]
        except NotFoundError:
            return 0

    async def drop_all(self) -> None:
        if await self.client.indices.exists(index=self.index):
            await self.client.indices.delete(index=self.index)
        await self._ensure_index()
