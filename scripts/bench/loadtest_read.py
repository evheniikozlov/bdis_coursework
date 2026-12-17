#!/usr/bin/env python3
"""Ступінчасте open-loop навантаження на ЧИТАННЯ (опційно — під час запису).

Що вимірює: для кожного кроку RPS (за замовчуванням 10,25,50,100,200,400,800 по 20 с)
подає рівно стільки запитів/с (незалежно від швидкості відповідей) і рахує
досягнутий RPS, p50/p95/p99/max, частку помилок — загалом і по типах запитів:
  search  — POST /search (2-слівні запити зі словника корпусу corpus.jsonl, 20 % повторів)
  episode — GET /episodes/{id} (id вибрані заздалегідь через GET /episodes)
  list    — GET /episodes з фільтрами (тема / тривалість / рік)
  graph   — GET /graph/top-guests, /recommendations/by-topic/{show}, /recommendations/by-guest/{ep}
«Коліно» (knee) — перший крок, де p95 > 100 мс або помилок > 1 %.

Режими:
  --mode read                       генератор зупинено
  --mode read-during-write --write-speed 500   спершу запускає генератор (500 або 2000 зап/с)
  --cache mixed|cold|warm           mixed = --repeat-ratio повторів (0.2);
                                    cold = лише унікальні запити (кожен пошук → ES);
                                    warm = лише повтори невеликого прогрітого набору (→ Redis)

Вихід: report/data/loadtest_read_<tag>.csv (по кроках і типах) + .json (підсумок, knee).
  tag = read | read-during-write-500 | ... (+ _cold / _warm, якщо cache != mixed)

Приклади:
  .venv/bin/python scripts/bench/loadtest_read.py --mode read
  .venv/bin/python scripts/bench/loadtest_read.py --mode read-during-write --write-speed 2000
  .venv/bin/python scripts/bench/loadtest_read.py --mode read --cache cold --steps 10,25,50,100,200
"""

from __future__ import annotations

import argparse
import asyncio
import random
import sys
from collections import defaultdict

import common as C


def build_request_fn(client, mix: dict[str, float], qpool: C.QueryPool, episodes: list[dict],
                     rng: random.Random, warm_set: list[str] | None):
    kinds = list(mix.keys())
    weights = [mix[k] for k in kinds]
    shows = sorted({e["show_id"] for e in episodes if e.get("show_id")}) or ["show_0001"]

    async def make(i: int):
        kind = rng.choices(kinds, weights)[0]
        if kind == "search":
            if warm_set is not None:
                q = rng.choice(warm_set)
            else:
                q, _ = qpool.next()
            body = {"query": q, "page": 1, "page_size": 20}
            return kind, await C.call(client, "POST", "/search", json_body=body)
        if kind == "episode" and episodes:
            eid = rng.choice(episodes)["episode_id"]
            return kind, await C.call(client, "GET", f"/episodes/{eid}")
        if kind == "list" or (kind == "episode" and not episodes):
            params: dict = {"page": rng.randint(1, 5), "page_size": 20}
            r = rng.random()
            if r < 0.5:
                params["topic"] = rng.choice(C.TOPICS)
            if 0.3 < r < 0.8:
                lo = rng.choice([0, 600, 1200, 1800, 2700])
                params["min_duration"] = lo
                params["max_duration"] = lo + rng.choice([900, 1800, 3600])
            if r > 0.7:
                params["year"] = rng.choice([2021, 2022, 2023, 2024, 2025])
            return "list", await C.call(client, "GET", "/episodes", params=params)
        # graph
        g = rng.random()
        if g < 0.34 or not episodes:
            return "graph", await C.call(client, "GET", "/graph/top-guests", params={"limit": 10})
        if g < 0.67:
            return "graph", await C.call(client, "GET", f"/recommendations/by-topic/{rng.choice(shows)}")
        eid = rng.choice(episodes)["episode_id"]
        return "graph", await C.call(client, "GET", f"/recommendations/by-guest/{eid}")

    return make


async def sample_metrics_during(client, stop: asyncio.Event, out: list[dict]) -> None:
    while not stop.is_set():
        m = await C.metrics_live(client, timeout=2)
        if m:
            out.append(C.flat_metrics(m))
        try:
            await asyncio.wait_for(stop.wait(), 1.0)
        except asyncio.TimeoutError:
            pass


async def main(args) -> int:
    rng = random.Random(args.seed)
    steps = C.parse_list(args.steps)
    step_s = args.step_seconds
    if args.quick:
        steps = steps[:4] if args.steps == DEFAULT_STEPS else steps
        step_s = min(step_s, 5)
    mix = C.parse_mix(args.mix)

    tag = args.tag or (args.mode if args.mode == "read" else f"{args.mode}-{args.write_speed}")
    if not args.tag and args.cache != "mixed":
        tag += f"_{args.cache}"

    client = C.make_client(args.base, timeout=args.timeout)
    ctl = C.make_client(args.base, timeout=10, max_conn=10)  # окремий клієнт для керування/метрик
    await C.check_api(ctl)

    vocab = C.load_vocabulary()
    repeat = {"mixed": args.repeat_ratio, "cold": 0.0, "warm": 1.0}[args.cache]
    qpool = C.QueryPool(vocab, repeat_ratio=repeat, seed=args.seed)
    C.log(f"словник: {len(vocab)} слів; режим кешу {args.cache} (повтори {repeat:.0%})")

    episodes = await C.sample_episode_ids(ctl, n=500)
    C.log(f"вибрано {len(episodes)} id епізодів для GET /episodes/{{id}}")
    if not episodes:
        C.log("УВАГА: GET /episodes повернув порожньо — 'episode' запити замінено на 'list'")

    warm_set = None
    if args.cache == "warm":
        warm_set = [qpool.fresh() for _ in range(args.warm_queries)]
        C.log(f"прогрів кешу: {len(warm_set)} запитів")
        for q in warm_set:
            await C.call(ctl, "POST", "/search", json_body={"query": q, "page": 1, "page_size": 20})

    started_gen = False
    if args.mode == "read-during-write":
        C.log(f"старт генератора: {args.write_speed} зап/с, прогрів {args.write_warmup} с")
        await C.gen_start(ctl, args.write_speed)
        started_gen = True
        await asyncio.sleep(args.write_warmup)
    else:
        st = await C.gen_status(ctl)
        if st.get("running"):
            if args.stop_generator:
                C.log("генератор працював — зупиняю (--mode read)")
                await C.gen_stop(ctl)
                await C.wait_generator_stopped(ctl, 60)
            else:
                C.log("УВАГА: генератор працює, а режим read (додайте --stop-generator)")

    make = build_request_fn(client, mix, qpool, episodes, rng, warm_set)
    rows: list[dict] = []
    step_summaries: list[dict] = []
    knee = None
    consecutive_bad = 0
    try:
        for si, rps in enumerate(steps, 1):
            C.log(f"крок {si}/{len(steps)}: {rps} RPS × {step_s} с")
            mstop = asyncio.Event()
            msamples: list[dict] = []
            mtask = asyncio.create_task(sample_metrics_during(ctl, mstop, msamples))
            samples, meta = await C.run_open_loop(rps, step_s, make, max_inflight=args.max_inflight,
                                                  grace=args.timeout)
            mstop.set()
            await mtask

            by_kind: dict[str, list] = defaultdict(list)
            for s in samples:
                by_kind[s.kind].append(s)
            # пошук додатково розбиваємо за джерелом (redis / elastic / mongo-fallback)
            for s in by_kind.get("search", []):
                if s.ok and s.source:
                    by_kind[f"search:{s.source}"].append(s)

            wr = [m.get("write_rps") for m in msamples if m.get("write_rps") is not None]
            cpu = [m.get("cpu_percent") for m in msamples if m.get("cpu_percent") is not None]
            common_cols = {
                "step": si, "offered_rps": rps, "duration_s": step_s,
                "write_speed": args.write_speed if started_gen else 0,
                "write_rps_actual": C.rnd(C.mean(wr), 1),
                "backend_cpu": C.rnd(C.mean(cpu), 1),
            }
            tot = C.summarize_samples(samples, step_s)
            tot.update(meta)
            row = {**common_cols, "kind": "all", **tot}
            rows.append(row)
            step_summaries.append(row)
            for k in sorted(by_kind):
                if k in ("overload", "timeout", "unknown"):
                    continue
                rows.append({**common_cols, "kind": k, **C.summarize_samples(by_kind[k], step_s)})

            bad = (tot["p95"] is None or tot["p95"] > args.slo_ms or tot["error_rate"] > args.max_error_rate)
            if bad and knee is None:
                knee = {"step": si, "offered_rps": rps, "p95": tot["p95"], "error_rate": tot["error_rate"]}
                C.log(f"  → KNEE: p95={tot['p95']} мс, помилок {tot['error_rate']:.1%}")
            C.log(f"  achieved {tot['achieved_rps']} rps, p50 {tot['p50']} p95 {tot['p95']} p99 {tot['p99']} мс, "
                  f"err {tot['error_rate']:.1%}, client lag p95 {tot['client_lag_p95']} мс")
            consecutive_bad = consecutive_bad + 1 if bad else 0
            if args.stop_after_knee and consecutive_bad >= args.stop_after_knee:
                C.log(f"зупинка: SLO порушено {consecutive_bad} крок(и) поспіль")
                break
            if tot["error_rate"] > 0.5:
                C.log("зупинка: > 50 % помилок, система не тримає навантаження")
                break
            await asyncio.sleep(args.pause)
    finally:
        if started_gen and not args.keep_generator:
            C.log("зупинка генератора")
            await C.gen_stop(ctl)
        await client.aclose()

    last_ok = None
    for r in step_summaries:
        if r["p95"] is not None and r["p95"] <= args.slo_ms and r["error_rate"] <= args.max_error_rate:
            last_ok = r["offered_rps"]
    summary = {
        "env": C.env_info(args), "tag": tag, "mode": args.mode, "cache": args.cache,
        "repeat_ratio": repeat, "write_speed": args.write_speed if started_gen else 0,
        "mix": mix, "steps": steps, "step_seconds": step_s, "slo_ms": args.slo_ms,
        "max_error_rate": args.max_error_rate, "knee": knee, "max_rps_within_slo": last_ok,
        "slo_10rps_ok": any(r["offered_rps"] >= 10 and r["p95"] is not None and r["p95"] < args.slo_ms
                            and r["error_rate"] <= args.max_error_rate for r in step_summaries),
        "steps_summary": step_summaries,
    }
    out_dir = args.out_dir
    C.write_csv(f"{args.prefix}loadtest_read_{tag}.csv", rows, out_dir)
    C.write_json(f"{args.prefix}loadtest_read_{tag}.json", summary, out_dir)
    C.print_table(step_summaries, ["offered_rps", "achieved_rps", "p50", "p95", "p99", "max", "error_rate",
                                   "client_lag_p95", "write_rps_actual"], title=f"loadtest_read [{tag}]")
    print(f"knee: {knee}   max RPS у межах SLO (p95≤{args.slo_ms} мс): {last_ok}")
    await ctl.aclose()
    return 0


DEFAULT_STEPS = "10,25,50,100,200,400,800"


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    C.add_common_args(ap)
    ap.add_argument("--mode", choices=["read", "read-during-write"], default="read")
    ap.add_argument("--write-speed", type=int, default=500, help="швидкість генератора для read-during-write")
    ap.add_argument("--write-warmup", type=float, default=5.0, help="с після старту генератора до вимірів")
    ap.add_argument("--keep-generator", action="store_true", help="не зупиняти генератор після тесту")
    ap.add_argument("--stop-generator", action="store_true", help="у режимі read зупинити генератор, якщо працює")
    ap.add_argument("--cache", choices=["mixed", "cold", "warm"], default="mixed")
    ap.add_argument("--repeat-ratio", type=float, default=0.2, help="частка повторних запитів для cache=mixed")
    ap.add_argument("--warm-queries", type=int, default=50, help="розмір прогрітого набору для cache=warm")
    ap.add_argument("--steps", default=DEFAULT_STEPS, help="кроки RPS через кому")
    ap.add_argument("--step-seconds", type=float, default=20.0)
    ap.add_argument("--pause", type=float, default=2.0, help="пауза між кроками, с")
    ap.add_argument("--mix", default="search=0.5,episode=0.2,list=0.15,graph=0.15")
    ap.add_argument("--slo-ms", type=float, default=100.0)
    ap.add_argument("--max-error-rate", type=float, default=0.01)
    ap.add_argument("--stop-after-knee", type=int, default=2,
                    help="зупинити після N кроків поза SLO (0 = пройти всі кроки)")
    ap.add_argument("--timeout", type=float, default=10.0, help="таймаут одного запиту, с")
    ap.add_argument("--max-inflight", type=int, default=4000)
    ap.add_argument("--seed", type=int, default=None, help="seed (за замовчуванням випадковий → холодні запити)")
    ap.add_argument("--tag", default=None, help="суфікс імені вихідного файлу")
    ap.add_argument("--prefix", default="", help="префікс імені файлів (напр. mock_)")
    return ap.parse_args(argv)


if __name__ == "__main__":
    sys.exit(C.run(main(parse_args())))
