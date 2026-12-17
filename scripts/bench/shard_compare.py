#!/usr/bin/env python3
"""Порівняння швидкості запису тих самих даних в 1 шард vs 3 шарди.

Викликає POST /analytics/shard-write-bench {"n": N, "batch": B}: бекенд пише N однакових
документів у колекцію bench_single (нешардована → лежить на одному primary-шарді) та
у bench_sharded (шардована hashed-ключем → рівномірно на 3 шарди) і повертає docs/s.
Для кожного N (1000, 5000, 20000) — --repeats повторів (3); рахуємо mean/stdev docs/s,
прискорення (speedup) та розподіл документів по шардах.

Вихід: shard_compare.csv (зведення по N), shard_compare_runs.csv (кожен прогін), shard_compare.json.

Приклад:  .venv/bin/python scripts/bench/shard_compare.py --sizes 1000,5000,20000 --repeats 3
"""

from __future__ import annotations

import argparse
import asyncio
import sys

import common as C


async def main(args) -> int:
    sizes = C.parse_list(args.sizes)
    repeats = args.repeats
    if args.quick:
        sizes, repeats = [s for s in sizes if s <= 5000] or sizes[:1], min(repeats, 2)
    ctl = C.make_client(args.base, timeout=args.timeout, max_conn=4)
    await C.check_api(ctl)
    st = await C.gen_status(ctl)
    if st.get("running"):
        C.log("УВАГА: генератор працює — результати будуть занижені (конкуренція за диск/CPU). "
              "Зупиняю генератор.")
        await C.gen_stop(ctl)
        await C.wait_generator_stopped(ctl, 60)

    runs = []
    for n in sizes:
        for rep in range(1, repeats + 1):
            C.log(f"n={n}, повтор {rep}/{repeats} ...")
            r = await C.call(ctl, "POST", "/analytics/shard-write-bench", json_body={"n": n, "batch": args.batch})
            if not r.ok or not isinstance(r.data, dict):
                C.log(f"  помилка: HTTP {r.status} {r.error or r.data}")
                runs.append({"n": n, "repeat": rep, "error": f"HTTP {r.status}"})
                continue
            d = r.data
            single, sharded = d.get("single") or {}, d.get("sharded") or {}
            row = {
                "n": n, "repeat": rep, "batch": args.batch,
                "single_docs_per_sec": single.get("docs_per_sec"), "single_took_ms": single.get("took_ms"),
                "single_shards": single.get("shards"),
                "sharded_docs_per_sec": sharded.get("docs_per_sec"), "sharded_took_ms": sharded.get("took_ms"),
                "sharded_shards": sharded.get("shards"),
                "speedup": d.get("speedup"), "distribution": d.get("distribution"),
                "client_ms": C.rnd(r.ms, 1),
            }
            runs.append(row)
            C.log(f"  1 шард {row['single_docs_per_sec']} docs/s · 3 шарди {row['sharded_docs_per_sec']} docs/s "
                  f"· ×{row['speedup']}")
            await asyncio.sleep(args.pause)

    summary_rows = []
    for n in sizes:
        rr = [r for r in runs if r["n"] == n and "error" not in r]
        if not rr:
            continue
        dist_tot: dict[str, float] = {}
        for r in rr:
            for k, v in (r.get("distribution") or {}).items():
                dist_tot[k] = dist_tot.get(k, 0) + v / len(rr)
        s1 = [r["single_docs_per_sec"] for r in rr]
        s3 = [r["sharded_docs_per_sec"] for r in rr]
        m1, m3 = C.mean(s1), C.mean(s3)
        tot = sum(dist_tot.values()) or 1
        summary_rows.append({
            "n": n, "runs": len(rr),
            "single_mean": C.rnd(m1, 1), "single_stdev": C.rnd(C.stdev(s1), 1),
            "sharded_mean": C.rnd(m3, 1), "sharded_stdev": C.rnd(C.stdev(s3), 1),
            "speedup": C.rnd(m3 / m1, 2) if m1 and m3 else None,
            "speedup_api_mean": C.rnd(C.mean(r.get("speedup") for r in rr), 2),
            "distribution": {k: round(v) for k, v in sorted(dist_tot.items())},
            "distribution_pct": {k: round(v / tot * 100, 1) for k, v in sorted(dist_tot.items())},
        })
    C.write_csv(f"{args.prefix}shard_compare_runs.csv", runs, args.out_dir)
    C.write_csv(f"{args.prefix}shard_compare.csv", summary_rows, args.out_dir)
    C.write_json(f"{args.prefix}shard_compare.json", {"env": C.env_info(args), "batch": args.batch,
                                                       "summary": summary_rows, "runs": runs}, args.out_dir)
    C.print_table(summary_rows, ["n", "runs", "single_mean", "single_stdev", "sharded_mean", "sharded_stdev",
                                 "speedup", "distribution_pct"], title="1 шард vs 3 шарди (docs/s)")
    await ctl.aclose()
    return 0


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    C.add_common_args(ap)
    ap.add_argument("--sizes", default="1000,5000,20000")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--batch", type=int, default=500)
    ap.add_argument("--pause", type=float, default=2.0)
    ap.add_argument("--timeout", type=float, default=900.0, help="таймаут одного виклику, с")
    ap.add_argument("--prefix", default="")
    return ap.parse_args(argv)


if __name__ == "__main__":
    sys.exit(C.run(main(parse_args())))
