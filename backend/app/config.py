from __future__ import annotations

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # --- MongoDB (sharded + replicated cluster, доступ через 2 роутери mongos) ---
    mongo_uri: str = "mongodb://localhost:27017"
    mongo_db: str = "podcasts"
    # Write concern для запису: "majority" — запис підтверджено більшістю реплік шарди
    mongo_write_concern: str = "majority"
    mongo_journal: bool = True
    # Read preference для звичайних читань (primary / primaryPreferred / secondaryPreferred / nearest)
    mongo_read_preference: str = "primaryPreferred"
    # Read preference для аналітики та тіньового читача (розвантажує PRIMARY)
    mongo_analytics_read_preference: str = "secondaryPreferred"
    mongo_server_selection_timeout_ms: int = 5000
    # Прямі адреси replica set-ів шард (для топології, map-reduce, порівняння шард).
    # Формат: "shard1RS=host:port,host:port;shard2RS=...;configRS=..."
    mongo_replica_sets: str = (
        "shard1RS=mongo-node-a:27101,mongo-node-b:27101,mongo-node-d:27101;"
        "shard2RS=mongo-node-a:27102,mongo-node-b:27102,mongo-node-c:27102;"
        "shard3RS=mongo-node-a:27103,mongo-node-c:27103,mongo-node-d:27103;"
        "configRS=mongo-node-b:27019,mongo-node-c:27019,mongo-node-d:27019"
    )
    # Роутери mongos (для health-check): "mongos-1:27017,mongos-2:27017"
    mongos_hosts: str = "mongos-1:27017,mongos-2:27017"

    # --- Elasticsearch ---
    elastic_url: str = "http://localhost:9200"

    # --- Neo4j ---
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_username: str = "neo4j"
    neo4j_password: str = "password"

    # --- Redis ---
    redis_url: str = "redis://localhost:6379/0"

    # --- App ---
    use_stubs: bool = True
    log_level: str = "INFO"
    log_config: str = "backend/logging.yaml"
    log_dir: str = "logs"
    cors_origins: str = "http://localhost:3000"

    # --- Кеш пошуку ---
    cache_ttl_sec: int = 60
    # Як часто (не частіше) генератор інвалідовує кеш (bump епохи) під час запису
    cache_epoch_interval_sec: float = 5.0
    recent_queries_limit: int = 50

    # --- Генератор / завантажувач ---
    corpus_path: str = "data_generation/corpus.jsonl"
    default_generator_speed: int = 100
    generator_min_speed: int = 10
    generator_max_speed: int = 5000
    # Нескінченний потік: після кінця файлу — нове коло з суфіксом _g{n}
    generator_infinite: bool = True
    # Для кіл >= 2 транскрипт обрізається до N символів (економія диску)
    generator_lite_transcript_chars: int = 1000
    mongo_retry_max_sec: float = 60.0
    # Черга запису перед MongoDB по шардах (loader/shard_writer.py)
    mongo_shard_write_timeout_ms: int = 5000   # таймаут запису батчу в одну шарду (CSOT)
    mongo_queue_max: int = 20_000              # ліміт черги однієї шарди (документів) — далі рішення адміна
    mongo_queue_drain_chunk: int = 500         # документів за один дозапис із черги
    spool_dir: str = "spool"                   # куди вивантажувати чергу на диск
    spool_min_free_gb: float = 2.0             # мінімум вільного місця, нижче — знову переповнення

    # --- Outbox (черга відкладених записів у ES / Neo4j) ---
    outbox_max_size: int = 200_000

    # --- Тіньовий читач ---
    shadow_max_rps: int = 200
    shadow_max_repeat_ratio: float = 0.2

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}


settings = Settings()
