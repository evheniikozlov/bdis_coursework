"""Elasticsearch сервіс — реалізує Назар.

Використовує elasticsearch[async] для повнотекстового пошуку.
Індексує: title, description, transcript.
Фічі: multi-match, highlighting, faceted aggregation, suggest.
"""

from elasticsearch import AsyncElasticsearch, helpers
from app.config import settings
from app.models.search import SearchRequest, SearchResponse, SearchHit, Suggestion

class ElasticService:
    def __init__(self):
        self.client = AsyncElasticsearch(settings.elastic_url)
        self.index = "podcasts_episodes"

    async def startup(self) -> None:
        # Підняти watermark щоб ES не блокував шарди на заповненому диску
        await self.client.cluster.put_settings(persistent={
            "cluster.routing.allocation.disk.watermark.low": "90%",
            "cluster.routing.allocation.disk.watermark.high": "95%",
            "cluster.routing.allocation.disk.watermark.flood_stage": "97%",
        })

        mapping = {
            "settings": {
                "number_of_replicas": 0,         # single node — репліки не потрібні
            },
            "mappings": {
                "properties": {
                    "episode_id": {"type": "keyword"},
                    "show_id": {"type": "keyword"},
                    "show_title": {"type": "text", "analyzer": "standard"},
                    "title": {"type": "text", "analyzer": "standard"},
                    "description": {"type": "text", "analyzer": "standard"},
                    "transcript": {"type": "text", "analyzer": "standard"},
                    "guest_names": {"type": "text"},
                    "topics": {"type": "keyword"},
                    "year": {"type": "integer"},
                    "duration_sec": {"type": "integer"},
                    "published": {"type": "date", "format": "yyyy-MM-dd"}
                }
            }
        }
        if not await self.client.indices.exists(index=self.index):
            await self.client.indices.create(index=self.index, body=mapping)

    async def shutdown(self) -> None:
        await self.client.close()

    async def index_episode(self, episode: dict) -> None:
        guest_names = episode.get("guest_names", [])
        if isinstance(guest_names, list):
            guest_names_str = " ".join(guest_names)
        else:
            guest_names_str = str(guest_names)

        doc = {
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
            "published": episode.get("published", "")
        }
        await self.client.index(index=self.index, id=doc["episode_id"], document=doc)

    async def bulk_index_episodes(self, episodes: list[dict]) -> int:
        actions = []
        for episode in episodes:
            guest_names = episode.get("guest_names", [])
            guest_names_str = " ".join(guest_names) if isinstance(guest_names, list) else str(guest_names)
            
            doc = {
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
                "published": episode.get("published", "")
            }
            actions.append({
                "_index": self.index,
                "_id": doc["episode_id"],
                "_source": doc
            })
        
        success, _ = await helpers.async_bulk(self.client, actions, raise_on_error=False)
        return success

    async def search(self, request: SearchRequest) -> SearchResponse:
        filters = []
        if request.topic:
            filters.append({"term": {"topics": request.topic}})
        if request.year:
            filters.append({"term": {"year": request.year}})
        if request.min_duration or request.max_duration:
            duration_range: dict = {}
            if request.min_duration:
                duration_range["gte"] = request.min_duration
            if request.max_duration:
                duration_range["lte"] = request.max_duration
            filters.append({"range": {"duration_sec": duration_range}})

        body = {
            "query": {
                "bool": {
                    "must": [{
                        "multi_match": {
                            "query": request.query,
                            "fields": ["title^3", "description^2", "transcript", "show_title", "guest_names"],
                            "fuzziness": "AUTO"
                        }
                    }],
                    "filter": filters
                }
            },
            "highlight": {
                "fields": {
                    "title": {},
                    "description": {"fragment_size": 150},
                    "transcript": {"fragment_size": 200}
                }
            },
            "aggs": {
                "topics": {"terms": {"field": "topics"}},
                "years": {"terms": {"field": "year"}}
            },
            "from": (request.page - 1) * request.page_size,
            "size": request.page_size
        }

        res = await self.client.search(index=self.index, body=body)
        
        hits = []
        for hit in res["hits"]["hits"]:
            source = hit["_source"]
            highlights = {
                field: [frag for frag in fragments]
                for field, fragments in hit.get("highlight", {}).items()
            }
            hits.append(SearchHit(
                episode_id=source.get("episode_id", ""),
                show_title=source.get("show_title", ""),
                title=source.get("title", ""),
                topics=source.get("topics", []),
                published=source.get("published", ""),
                duration_sec=source.get("duration_sec", 0),
                score=hit.get("_score", 0.0),
                highlights=highlights
            ))

        total = res["hits"]["total"]["value"]

        # Формування фасетів з агрегацій
        facets = {}
        aggs = res.get("aggregations", {})
        if "topics" in aggs:
            facets["topics"] = {bucket["key"]: bucket["doc_count"] for bucket in aggs["topics"]["buckets"]}
        if "years" in aggs:
            facets["years"] = {str(bucket["key"]): bucket["doc_count"] for bucket in aggs["years"]["buckets"]}

        return SearchResponse(
            hits=hits,
            total=total,
            page=request.page,
            page_size=request.page_size,
            facets=facets
        )

    async def suggest(self, prefix: str, field: str = "title") -> list[Suggestion]:
        body = {
            "query": {"prefix": {field: {"value": prefix.lower()}}},
            "size": 5,
            "_source": [field]
        }
        res = await self.client.search(index=self.index, body=body)
        suggestions = []
        seen = set()
        for hit in res["hits"]["hits"]:
            text = hit["_source"].get(field, "")
            if text and text not in seen:
                seen.add(text)
                suggestions.append(Suggestion(text=text, score=hit.get("_score", 0.0)))
        return suggestions

    async def total_indexed(self) -> int:
        try:
            result = await self.client.count(index=self.index)
            return result["count"]
        except Exception:
            return 0

    async def drop_all(self) -> None:
        if await self.client.indices.exists(index=self.index):
            await self.client.indices.delete(index=self.index)
        await self.startup()