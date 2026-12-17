"""Сценарій «шарда недоступна → черга → дозапис»: відключає цілу шарду (усі 3 репліки,
`scripts/demo/shard.sh`) під записом і щосекунди знімає швидкість запису кожної шарди та розмір
її черги з `/api/metrics/live`. Результат: data/shard_queue.csv (+ .json з підсумком),
графік — `plot.py` (bench_shard_queue.png).

    python scripts/bench/shard_queue_test.py --speed 300 --shard 3 --before 15 --down 40 --after 30
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "report" / "data"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000/api")
    ap.add_argument("--speed", type=int, default=300)
    ap.add_argument("--shard", type=int, default=3)
    ap.add_argument("--before", type=int, default=15)
    ap.add_argument("--down", type=int, default=40)
    ap.add_argument("--after", type=int, default=30)
    a = ap.parse_args()

    c = httpx.Client(base_url=a.api, timeout=60)
    shard_sh = str(ROOT / "scripts" / "demo" / "shard.sh")
    before_counts = c.get("/stats").json()
    c.post("/generator/speed", json={"speed": a.speed})
    c.post("/generator/start")
    rows: list[dict] = []
    t0 = time.time()
    events: dict[str, float] = {}
    stopped = restarted = False
    total = a.before + a.down + a.after
    try:
        while (t := time.time() - t0) < total:
            if not stopped and t >= a.before:
                subprocess.run([shard_sh, "stop", str(a.shard)], check=True, capture_output=True)
                events["down"] = round(time.time() - t0, 1)
                stopped = True
            if stopped and not restarted and t >= a.before + a.down:
                subprocess.run([shard_sh, "start", str(a.shard)], check=True, capture_output=True)
                events["up"] = round(time.time() - t0, 1)
                restarted = True
            m = c.get("/metrics/live").json()
            row = {"t": round(time.time() - t0, 1), "total_rps": m["write"]["actual_rps"]}
            for s in m["write"]["mongo_queue"]["shards"]:
                n = s["name"].replace("RS", "")
                row[f"{n}_rps"] = s["rps"]
                row[f"{n}_queue"] = s["queue"]["total"]
                row[f"{n}_drained"] = s["drained_rps"]
                row[f"{n}_state"] = s["state"]
            rows.append(row)
            time.sleep(max(0.0, 1.0 - (time.time() - t0 - t) % 1.0))
    finally:
        if stopped and not restarted:
            subprocess.run([shard_sh, "start", str(a.shard)], check=False)
        c.post("/generator/stop")

    time.sleep(8)   # дренаж outbox ES/Neo4j
    after = c.get("/stats").json()
    with open(OUT / "shard_queue.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[-1].keys()))
        w.writeheader()
        w.writerows(rows)
    down_rows = [r for r in rows if events.get("down", 1e9) + 5 <= r["t"] <= events.get("up", 0)]
    up_rows = [r for r in rows if 5 <= r["t"] < events.get("down", 0)]   # без розгону генератора
    live = [k for k in ("shard1", "shard2", "shard3") if k != f"shard{a.shard}"]
    avg = lambda rs, k: round(sum(r[k] for r in rs) / max(1, len(rs)), 1)  # noqa: E731
    victim = f"shard{a.shard}"
    drained_at = next((r["t"] for r in rows if r["t"] > events.get("up", 1e9) and r[f"{victim}_queue"] == 0), None)
    summary = {
        "speed": a.speed, "shard": victim, "events": events,
        "rps_before": {k: avg(up_rows, f"{k}_rps") for k in ("shard1", "shard2", "shard3")},
        "rps_during": {k: avg(down_rows, f"{k}_rps") for k in live},
        "queue_max": max(r[f"{victim}_queue"] for r in rows),
        "drain_s": round(drained_at - events["up"], 1) if drained_at and "up" in events else None,
        "mongo_delta": after["mongo_count"] - before_counts["mongo_count"],
        "mongo": after["mongo_count"], "elastic": after["elastic_count"],
        "neo4j": after["neo4j_nodes"]["episodes"],
    }
    (OUT / "shard_queue.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2))
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
