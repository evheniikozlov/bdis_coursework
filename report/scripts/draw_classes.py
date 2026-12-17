"""Діаграма класів (UML, спрощена) з ручним розміщенням шарів — для сторінки A4.

    .venv/bin/python report/scripts/draw_classes.py  → report/figures/diag_classes.png

Шари згори донизу: Presentation → Application (CQRS) + Loader → Ports → Adapters → Core/DTO.
Відповідає реальним класам у backend/app (імена методів — з коду).
"""
from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch, Rectangle

plt.rcParams["font.family"] = "DejaVu Sans"
OUT = Path(__file__).resolve().parents[1] / "figures" / "diag_classes.png"

W, H = 100.0, 128.0
LINE = 1.55  # висота рядка тексту в одиницях осей
FS = 7.2

fig, ax = plt.subplots(figsize=(11.0, 12.6))
ax.set_xlim(0, W)
ax.set_ylim(12.5, H)
ax.axis("off")

boxes: dict[str, tuple[float, float, float, float]] = {}


def layer(x, y, w, h, title, fc, ec):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.3,rounding_size=1.2",
                                fc=fc, ec=ec, lw=1.2, zorder=0))
    ax.text(x + 0.8, y + h - 0.6, title, ha="left", va="top", fontsize=8.5, fontweight="bold", color=ec)


def uml(key, x, y_top, w, name, attrs=(), methods=(), stereo=None, fc="white"):
    """UML-клас: назва / атрибути / методи. y_top — верхній край."""
    head = 1 + (1 if stereo else 0)
    rows = head + len(attrs) + len(methods)
    h = rows * LINE + 1.0 + (0.5 if attrs else 0) + (0.5 if methods else 0)
    y = y_top - h
    ax.add_patch(Rectangle((x, y), w, h, fc=fc, ec="#222222", lw=0.9, zorder=2))
    cy = y_top - 0.55
    if stereo:
        ax.text(x + w / 2, cy, f"«{stereo}»", ha="center", va="top", fontsize=FS - 0.6, style="italic", zorder=3)
        cy -= LINE
    ax.text(x + w / 2, cy, name, ha="center", va="top", fontsize=FS + 0.4, fontweight="bold", zorder=3)
    cy -= LINE + 0.25
    for block in (attrs, methods):
        if not block:
            continue
        ax.plot([x, x + w], [cy + 0.2, cy + 0.2], color="#222222", lw=0.6, zorder=3)
        cy -= 0.3
        for line in block:
            ax.text(x + 0.6, cy, line, ha="left", va="top", fontsize=FS, family="DejaVu Sans Mono", zorder=3)
            cy -= LINE
    boxes[key] = (x, y, w, h)
    return y


def anchor(key, side):
    x, y, w, h = boxes[key]
    return {"top": (x + w / 2, y + h), "bottom": (x + w / 2, y), "left": (x, y + h / 2),
            "right": (x + w, y + h / 2), "q_low": (x + w, y + 2.0)}[side]


def arrow(a, sa, b, sb, label=None, style="-|>", ls="-", color="#333333", rad=0.0, lx=0.0, ly=0.0, hollow=False):
    p1, p2 = anchor(a, sa), anchor(b, sb)
    arr = FancyArrowPatch(p1, p2, arrowstyle=style, mutation_scale=11, lw=0.9, color=color, linestyle=ls,
                          connectionstyle=f"arc3,rad={rad}", zorder=1,
                          fc="white" if hollow else color)
    ax.add_patch(arr)
    if label:
        mx, my = (p1[0] + p2[0]) / 2 + lx, (p1[1] + p2[1]) / 2 + ly
        ax.text(mx, my, label, fontsize=6.6, ha="center", va="center", color=color,
                bbox=dict(fc="white", ec="none", pad=0.4), zorder=4)


# ---------------------------------------------------------------- шари
layer(1, 113, 98, 14, "Presentation — контролери FastAPI (routers/*)", "#eef3fb", "#3b6aa8")
layer(1, 70, 60, 41.5, "Application — CQRS-фасади (application/*)", "#eff8ea", "#4f8a2f")
layer(62.5, 70, 36.5, 41.5, "Loader — фонові задачі asyncio (loader/*)", "#f5eff8", "#7a4f91")
layer(1, 51, 98, 17.5, "Ports — абстрактні інтерфейси (services/base.py)", "#fdf8e6", "#a7861f")
layer(1, 31, 98, 18.5, "Adapters — інфраструктура (services/*)", "#fbeeee", "#a33f3b")
layer(1, 13.5, 98, 16, "Core (наскрізні механізми) і DTO (Pydantic)", "#f4f4f4", "#555555")

# ---------------------------------------------------------------- presentation
uml("routers", 3, 124, 60, "routers/*", stereo="controllers",
    attrs=["search · episodes · people · graph · generator · stats",
           "metrics · logs (SSE) · cluster · analytics · shadow · admin"])
uml("mw", 66, 124, 31, "ObservabilityMiddleware",
    methods=["X-Response-Time, метрики", "ComponentUnavailable → 503"])

# ---------------------------------------------------------------- application
uml("queries", 3, 108.5, 27, "Queries",
    attrs=["- es_breaker: CircuitBreaker"],
    methods=["+ search(req)", "+ recent_queries()", "+ list_episodes(...)", "+ get_episode(id)",
             "+ person(id)", "+ recommend_by_topic()", "+ recommend_by_guest()", "+ top_guests()",
             "+ shortest_path()", "+ system_counts()"])
uml("commands", 32, 108.5, 27.5, "Commands",
    attrs=["- outbox: Outbox"],
    methods=["+ create_episode()", "+ update_episode()", "+ delete_episode()", "+ ingest_primary(b)",
             "+ ingest_secondary(b)", "+ fanout(docs)", "+ bump_epoch()"])
uml("cache", 43, 84.0, 16.5, "cache.py", methods=["+ search_cache_key(", "   epoch, req, norm)"])
uml("provider", 3, 81.0, 27, "ServiceProvider", stereo="interface",
    methods=["+ mongo() / elastic()", "+ neo4j() / redis()", "+ try_get(name)"])

# ---------------------------------------------------------------- loader
uml("gen", 64, 108.5, 33, "GeneratorController",
    methods=["+ start() / stop() / reset()", "+ set_speed(10..5000)", "+ status()"])
uml("loader", 64, 99.0, 16, "DataLoader", attrs=["offset у Redis"], methods=["+ run()"])
uml("speed", 81.5, 99.0, 15.5, "SpeedController", methods=["+ batch_size()", "+ throttle()"])
uml("shadow", 64, 88.5, 16, "ShadowReader", attrs=["≤200 RPS, ≤20%"], methods=["+ next_op()"])
uml("recon", 81.5, 88.5, 15.5, "Reconciler", methods=["+ drain()", "+ start_resync()"])
uml("outbox", 64, 79.0, 33, "Outbox", attrs=["Redis list outbox:{db}, ≤200 000"],
    methods=["+ push() / pop() / requeue()", "+ available() / mark_failed()"])

# ---------------------------------------------------------------- ports
pw = 23
for i, (k, name, ms) in enumerate([
    ("pmongo", "MongoServiceBase", ["+ list_episodes()", "+ bulk_insert_episodes()", "+ get_many() / iter_all()",
                                    "+ fallback_search()"]),
    ("pes", "ElasticServiceBase", ["+ bulk_index_episodes()", "+ search() / suggest()", "+ delete_episode()",
                                   "+ ping()"]),
    ("pneo", "Neo4jServiceBase", ["+ bulk_upsert_graph()", "+ recommend_by_*()", "+ shortest_path()",
                                  "+ top_guests()"]),
    ("predis", "RedisServiceBase", ["+ get_json() / set_json()", "+ get_epoch()/bump_epoch()",
                                    "+ push_recent_query()", "+ outbox_push()/pop()"]),
]):
    uml(k, 2.5 + i * (pw + 1.4), 65.5, pw, name, stereo="port", methods=ms, fc="#fffdf3")

# ---------------------------------------------------------------- adapters
aw = 15.0
adapters = [
    ("amongo", "MongoService", ["motor", "w:majority, j:true", "hashed show_id"], ["+ ensure_schema()"]),
    ("aes", "ElasticService", ["AsyncElasticsearch", "timeout пошуку 2 с"], ["+ refresh()"]),
    ("aneo", "Neo4jService", ["AsyncGraphDatabase", "MERGE (ідемпотентно)"], ["+ shortest_path()"]),
    ("aredis", "RedisService", ["redis.asyncio", "TTL 60 с, епоха"], ["+ get_stats()"]),
    ("astub", "*ServiceStub", ["in-memory", "ін'єкція збоїв"], ["(для тестів)"]),
    ("acluster", "ClusterService", ["прямі з'єднання", "до членів RS"], ["+ topology()", "+ mapreduce()",
                                                                       "+ explain()"]),
]
for i, (k, name, at, ms) in enumerate(adapters):
    uml(k, 2.5 + i * (aw + 1.3), 46.0, aw, name, attrs=at, methods=ms)

# ---------------------------------------------------------------- core / dto
uml("breaker", 3, 26.5, 17, "CircuitBreaker", methods=["+ allow()", "+ record_failure()", "+ record_success()"])
uml("metrics", 21.5, 26.5, 18, "MetricsCollector", attrs=["бакети 1 с, вікно 120 с"],
    methods=["+ record_read/write()", "+ read_summary()"])
uml("logbuf", 41, 26.5, 15.5, "LogBuffer", attrs=["кільце 5000"], methods=["+ subscribe() → SSE"])
uml("text", 58, 26.5, 14, "core/text.py", methods=["+ normalize_query()", "  (стемер UA/EN)"])
uml("dto", 71.0, 26.5, 27.3, "DTO (Pydantic)", stereo="models",
    attrs=["EpisodeCreate→Episode→EpisodeCard", "EpisodeListItem, PaginatedResponse[T]",
           "SearchRequest / SearchResponse", "PersonDetail, ShowDetail, RecentQuery"])

# ---------------------------------------------------------------- зв'язки
C_DEP, C_IMPL, C_LOAD = "#333333", "#a33f3b", "#7a4f91"
arrow("routers", "bottom", "queries", "top", "запити (Query)", rad=0.0, ly=0.5)
arrow("routers", "bottom", "commands", "top", "команди (Command)", ly=0.5)
arrow("routers", "bottom", "gen", "top", "керування", lx=0, ly=0.5)
arrow("queries", "bottom", "provider", "top")
arrow("queries", "bottom", "cache", "top", "ключ кешу", lx=4, ly=0.6)
arrow("commands", "bottom", "provider", "right", rad=-0.1)
arrow("commands", "right", "outbox", "left", "збій ES/Neo4j", rad=-0.15, color=C_LOAD, lx=-2.5, ly=-6)
arrow("gen", "bottom", "loader", "top", color=C_LOAD)
arrow("loader", "right", "speed", "left", color=C_LOAD)
arrow("loader", "left", "commands", "right", "ingest_*", color=C_LOAD, rad=0.1, ly=1.0)
arrow("shadow", "left", "queries", "q_low", "ті самі запити", color=C_LOAD, rad=0.08, lx=6, ly=-1.6)
arrow("recon", "bottom", "outbox", "top", "дренаж", color=C_LOAD, lx=4)
for p in ("pmongo", "pes", "pneo", "predis"):
    arrow("provider", "bottom", p, "top")
for a, p in (("amongo", "pmongo"), ("aes", "pes"), ("aneo", "pneo"), ("aredis", "predis")):
    arrow(a, "top", p, "bottom", style="-|>", ls="--", color=C_IMPL, hollow=True)
for p in ("pmongo", "pes", "pneo", "predis"):
    arrow("astub", "top", p, "bottom", style="-|>", ls=":", color="#c98a87", hollow=True)
ax.text(50, 32.2, "- - ▷  implements (реалізує порт; заглушки реалізують ті самі порти)",
        fontsize=6.8, color=C_IMPL, ha="center")

fig.savefig(OUT, dpi=170, bbox_inches="tight", facecolor="white")
print("saved", OUT)
