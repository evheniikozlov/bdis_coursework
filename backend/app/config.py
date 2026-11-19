from __future__ import annotations

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # MongoDB (mongos router)
    mongo_uri: str = "mongodb://localhost:27017"
    mongo_db: str = "podcasts"

    # Elasticsearch
    elastic_url: str = "http://localhost:9200"

    # Neo4j
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_username: str = "neo4j"
    neo4j_password: str = "password"

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # App
    use_stubs: bool = True
    log_level: str = "INFO"
    cors_origins: str = "http://localhost:3000"

    # Generator
    corpus_path: str = "data_generation/test_output.jsonl"
    default_generator_speed: int = 100

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}


settings = Settings()
