#!/usr/bin/env python3
"""Redis demo: підключення, імпорт корпусу, CRUD, закриття з'єднання.

Модель даних:
  episode:<episode_id>      HASH  - поля епізоду (списки зберігаються як JSON-рядки)
  show:<show_id>:episodes   SET   - id епізодів шоу
  person:<person_id>:guest  SET   - id епізодів, де людина була гостем
"""
import argparse
import json

import redis


def connect(host: str, port: int) -> redis.Redis:
    r = redis.Redis(host=host, port=port, decode_responses=True)
    r.ping()
    print(f"[+] Підключено до Redis {host}:{port}")
    return r


def episode_to_hash(ep: dict) -> dict:
    return {
        k: json.dumps(v, ensure_ascii=False) if isinstance(v, list) else v
        for k, v in ep.items()
    }


def import_corpus(r: redis.Redis, path: str, batch: int = 1000) -> int:
    count = 0
    pipe = r.pipeline(transaction=False)
    with open(path, encoding="utf-8") as f:
        for line in f:
            ep = json.loads(line)
            eid = ep["episode_id"]
            pipe.hset(f"episode:{eid}", mapping=episode_to_hash(ep))
            pipe.sadd(f"show:{ep['show_id']}:episodes", eid)
            for pid in ep["guest_ids"]:
                pipe.sadd(f"person:{pid}:guest", eid)
            count += 1
            if count % batch == 0:
                pipe.execute()
    pipe.execute()
    print(f"[+] Імпортовано епізодів: {count}")
    return count


def create_episode(r: redis.Redis, ep: dict) -> None:
    eid = ep["episode_id"]
    r.hset(f"episode:{eid}", mapping=episode_to_hash(ep))
    r.sadd(f"show:{ep['show_id']}:episodes", eid)
    for pid in ep["guest_ids"]:
        r.sadd(f"person:{pid}:guest", eid)


def read_episode(r: redis.Redis, eid: str) -> dict | None:
    data = r.hgetall(f"episode:{eid}")
    return data or None


def update_episode(r: redis.Redis, eid: str, **fields) -> None:
    r.hset(f"episode:{eid}", mapping=fields)


def delete_episode(r: redis.Redis, eid: str) -> None:
    ep = read_episode(r, eid)
    if not ep:
        return
    r.srem(f"show:{ep['show_id']}:episodes", eid)
    for pid in json.loads(ep["guest_ids"]):
        r.srem(f"person:{pid}:guest", eid)
    r.delete(f"episode:{eid}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="localhost")
    ap.add_argument("--port", type=int, default=6379)
    ap.add_argument("--file", default="data/corpus.jsonl")
    ap.add_argument("--flush", action="store_true", help="очистити БД перед імпортом")
    args = ap.parse_args()

    r = connect(args.host, args.port)
    try:
        if args.flush:
            r.flushdb()
        import_corpus(r, args.file)

        new_ep = {
            "episode_id": "ep_TEST001", "show_id": "show_TEST",
            "show_title": "Тестове шоу", "title": "Тестовий епізод",
            "description": "Створено в CRUD-демо", "topics": ["ml"],
            "host_ids": ["p_00001"], "guest_ids": ["p_00002"],
            "guest_names": ["Тест Тестович"], "published": "2025-01-01",
            "year": 2025, "duration_sec": 1800, "language": "uk",
        }
        create_episode(r, new_ep)
        print("[C] Створено:", read_episode(r, "ep_TEST001")["title"])

        print("[R] Прочитано:", read_episode(r, "ep_TEST001"))
        print("[R] Епізодів у show_TEST:", r.scard("show:show_TEST:episodes"))

        update_episode(r, "ep_TEST001", title="Оновлений заголовок", duration_sec=2400)
        print("[U] Після оновлення:", r.hmget("episode:ep_TEST001", "title", "duration_sec"))

        delete_episode(r, "ep_TEST001")
        print("[D] Існує після видалення?", bool(r.exists("episode:ep_TEST001")))
    finally:
        r.close()
        print("[+] З'єднання закрито")


if __name__ == "__main__":
    main()
