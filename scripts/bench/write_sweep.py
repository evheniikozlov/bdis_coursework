#!/usr/bin/env python3
"""Швидкість ЗАПИСУ: розгортка швидкості генератора + довгий прогін (деградація з часом).

Режим 1 (за замовчуванням) — sweep:
  швидкості 10,50,100,250,500,1000,2000,3000,5000 зап/с, кожна ~20 с.
  Щосекунди читає GET /metrics/live: target vs actual (загалом і по mongo/elastic/neo4j),
  batch_ms, outbox. Actual рахується двома способами: середнє write.actual_rps
  та Δtotal_written/Δt (точніше, не залежить від вікна усереднення бекенду).
  Точка насичення — перша швидкість, де actual < 90 % target.
  Вихід: write_sweep.csv (по кроках), write_sweep_samples.csv (сирі секундні зразки), write_sweep.json.

Режим 2 — довгий прогін (--duration-test 600 --speed 2000):
  run1: N секунд на сталій швидкості, зразок кожні 5 с (rps = Δtotal_written/Δt) →
  чи падає швидкість з часом і коли; pause: генератор зупинено --pause-seconds (60) —
  дивимось, як дренується outbox; run2: перезапуск ще --after-seconds (120) →
  чи повертається швидкість (порівняння run2 зі стартом і кінцем run1).
  Вихід: write_longrun.csv, write_longrun.json.

Обидва режими НЕ видаляють дані (кількість документів росте). --reset очищає БД перед стартом.

Приклади:
  .venv/bin/python scripts/bench/write_sweep.py
  .venv/bin/python scripts/bench/write_sweep.py --duration-test 600 --speed 2000
"""

from __future__ import annotations

import argparse
import asyncio
import sys

import common as C



def find_saturation(steps: list[dict]) -> dict | None:
    ok = [r["actual_rps"] is not None and r["actual_rps"] >= 0.9 * r["target"] for r in steps]
    for i, r in enumerate(steps):
        if not ok[i] and not any(ok[i + 1:]):
            return {"target": r["target"], "actual": r["actual_rps"], "step": i + 1}
    return None

async def wait_writes_flowing(ctl, timeout: float = 30) -> bool:
    """Чекає, поки total_written почне рости (генератор реально пише)."""
    st0 = C.flat_metrics(await C.metrics_live(ctl)).get("total_written") or 0

    async def grows() -> bool:
        return (C.flat_metrics(await C.metrics_live(ctl)).get("total_written") or 0) > st0
    return await C.wait_until(grows, timeout, 0.5, "запис почався")


async def sweep(args, ctl) -> int:
    speeds = C.parse_list(args.speeds)
    step_s, settle = args.step_seconds, args.settle_seconds
    if args.quick:
        speeds = speeds if args.speeds != DEFAULT_SPEEDS else [10, 100, 500, 2000, 5000]
        step_s, settle = min(step_s, 6), min(settle, 2)

    C.log(f"sweep: {speeds}, крок {step_s} с (+{settle} с стабілізація)")
    await C.gen_start(ctl, speeds[0])
    await wait_writes_flowing(ctl)
    steps, raw = [], []
    t_global0 = C.now()
    try:
        for i, sp in enumerate(speeds, 1):
            await C.gen_set_speed(ctl, sp)
            await asyncio.sleep(settle)
            samples: list[dict] = []
            t_step0 = C.now()
            while C.now() - t_step0 < step_s:
                t_tick = C.now()
                m = C.flat_metrics(await C.metrics_live(ctl))
                if m:
                    m.update({"step": i, "target": sp, "t": round(C.now() - t_global0, 2),
                              "t_mono": C.now()})
                    samples.append(m)
                await asyncio.sleep(max(0.0, 1.0 - (C.now() - t_tick)))
            raw += samples
            row = aggregate_step(i, sp, samples)
            steps.append(row)
            C.log(f"  target {sp}: actual {row['actual_rps']} (api {row['actual_rps_api']}), "
                  f"mongo {row['mongo_rps']} es {row['elastic_rps']} neo4j {row['neo4j_rps']}, "
                  f"outbox es/neo {row['outbox_elastic_end']}/{row['outbox_neo4j_end']}")
    finally:
        await C.gen_stop(ctl)
    for r in raw:
        r.pop("t_mono", None)
    # Насичення = перший крок, після якого жоден наступний уже не досягає 90 % цілі. Одиночний «провал»
    # (напр. перший крок 10 зап/с, вікно якого включає старт генератора) насиченням не вважається.
    saturation = find_saturation(steps)
    max_actual = max((r["actual_rps"] or 0) for r in steps) if steps else None
    summary = {"env": C.env_info(args), "speeds": speeds, "step_seconds": step_s,
               "saturation": saturation, "max_actual_rps": max_actual, "steps": steps}
    C.write_csv(f"{args.prefix}write_sweep.csv", steps, args.out_dir)
    C.write_csv(f"{args.prefix}write_sweep_samples.csv", raw, args.out_dir)
    C.write_json(f"{args.prefix}write_sweep.json", summary, args.out_dir)
    C.print_table(steps, ["target", "actual_rps", "ratio", "mongo_rps", "elastic_rps", "neo4j_rps",
                          "mongo_batch_ms", "elastic_batch_ms", "neo4j_batch_ms", "outbox_elastic_end",
                          "outbox_neo4j_end", "backend_cpu"], title="write_sweep")
    print(f"насичення (actual < 90 % target): {saturation}; макс. actual {max_actual} зап/с")
    return 0


def aggregate_step(i: int, target: int, samples: list[dict]) -> dict:
    def avg(k):
        return C.rnd(C.mean(s.get(k) for s in samples), 1)

    tw = [(s["t_mono"], s.get("total_written")) for s in samples if s.get("total_written") is not None]
    delta_rps = None
    if len(tw) >= 2 and tw[-1][0] > tw[0][0]:
        delta_rps = C.rnd((tw[-1][1] - tw[0][1]) / (tw[-1][0] - tw[0][0]), 1)
    actual_api = avg("write_rps")
    actual = delta_rps if delta_rps is not None else actual_api
    last = samples[-1] if samples else {}
    return {
        "step": i, "target": target, "samples": len(samples),
        "actual_rps": actual, "actual_rps_api": actual_api,
        "ratio": C.rnd(actual / target, 3) if actual is not None else None,
        "mongo_rps": avg("mongo_rps"), "elastic_rps": avg("elastic_rps"), "neo4j_rps": avg("neo4j_rps"),
        "mongo_batch_ms": avg("mongo_batch_ms"), "elastic_batch_ms": avg("elastic_batch_ms"),
        "neo4j_batch_ms": avg("neo4j_batch_ms"),
        "outbox_elastic_end": last.get("outbox_elastic"), "outbox_neo4j_end": last.get("outbox_neo4j"),
        "outbox_elastic_max": max((s.get("outbox_elastic") or 0 for s in samples), default=None),
        "outbox_neo4j_max": max((s.get("outbox_neo4j") or 0 for s in samples), default=None),
        "errors_mongo": last.get("mongo_errors"), "errors_elastic": last.get("elastic_errors"),
        "errors_neo4j": last.get("neo4j_errors"),
        "paused": sum(1 for s in samples if s.get("paused_reason")),
        "backend_cpu": avg("cpu_percent"), "backend_rss_mb": avg("rss_mb"),
    }


async def longrun(args, ctl) -> int:
    dur, pause, after, every = args.duration_test, args.pause_seconds, args.after_seconds, args.sample_every
    if args.quick:
        dur, pause, after, every = min(dur, 40), min(pause, 10), min(after, 20), min(every, 2)
    C.log(f"довгий прогін: {args.speed} зап/с × {dur} с, пауза {pause} с, повтор {after} с; зразок кожні {every} с")
    rows: list[dict] = []
    t0 = C.now()
    prev: dict = {}

    async def sample(phase: str) -> None:
        m = C.flat_metrics(await C.metrics_live(ctl))
        t = C.now()
        if not m:
            return
        tw = m.get("total_written")
        rps = None
        if prev.get("tw") is not None and tw is not None and t > prev["t"]:
            rps = max(0.0, (tw - prev["tw"]) / (t - prev["t"]))
        prev.update(t=t, tw=tw)
        rows.append({"t_sec": round(t - t0, 1), "phase": phase, "target": args.speed if phase != "pause" else 0,
                     "actual_rps": C.rnd(rps, 1), **{k: m.get(k) for k in (
                         "write_rps", "mongo_rps", "elastic_rps", "neo4j_rps", "mongo_batch_ms",
                         "elastic_batch_ms", "neo4j_batch_ms", "outbox_elastic", "outbox_neo4j",
                         "total_written", "paused_reason", "cpu_percent", "rss_mb")}})

    async def phase_loop(phase: str, seconds: float) -> None:
        # спершу чекаємо інтервал, потім зразок: rps = Δtotal_written за повний інтервал
        tp = C.now()
        k = 0
        while C.now() - tp < seconds - 1e-6:
            k += 1
            await asyncio.sleep(max(0.0, tp + k * every - C.now()))
            await sample(phase)
            r = rows[-1] if rows else {}
            if r.get("phase") == phase:
                C.log(f"  {phase} t={r['t_sec']:>6}s actual {r['actual_rps']} outbox "
                      f"{r.get('outbox_elastic')}/{r.get('outbox_neo4j')}")

    try:
        await C.gen_start(ctl, args.speed)
        await wait_writes_flowing(ctl)
        await sample("run1")  # базова точка
        await phase_loop("run1", dur)
        C.log("зупинка генератора (пауза)")
        await C.gen_stop(ctl)
        await phase_loop("pause", pause)
        C.log("перезапуск генератора")
        await C.gen_start(ctl, args.speed)
        prev.clear()
        await sample("run2")
        await phase_loop("run2", after)
    finally:
        await C.gen_stop(ctl)

    def seg(phase, t_from=None, t_to=None):
        v = [r["actual_rps"] for r in rows if r["phase"] == phase and r["actual_rps"] is not None
             and (t_from is None or r["t_sec"] >= t_from) and (t_to is None or r["t_sec"] <= t_to)]
        return C.rnd(C.mean(v), 1)

    run1 = [r for r in rows if r["phase"] == "run1" and r["actual_rps"] is not None]
    run2 = [r for r in rows if r["phase"] == "run2" and r["actual_rps"] is not None]
    win = min(60.0, dur / 4)
    first = seg("run1", t_to=(run1[0]["t_sec"] + win) if run1 else None)
    last = seg("run1", t_from=(run1[-1]["t_sec"] - win) if run1 else None)
    r2_first = seg("run2", t_to=(run2[0]["t_sec"] + min(win, after / 2)) if run2 else None)
    # момент, коли ковзне середнє (3 зразки) вперше < 90 % від початкового рівня
    degr_t = None
    if first:
        for k in range(2, len(run1)):
            ma = C.mean(r["actual_rps"] for r in run1[k - 2:k + 1])
            if ma is not None and ma < 0.9 * first:
                degr_t = run1[k]["t_sec"]
                break
    summary = {
        "env": C.env_info(args), "speed": args.speed, "duration_s": dur, "pause_s": pause, "after_s": after,
        "window_s": win, "run1_first_window_rps": first, "run1_last_window_rps": last,
        "run1_change_pct": C.rnd((last - first) / first * 100, 1) if first and last else None,
        "degradation_starts_at_s": degr_t,
        "run2_first_window_rps": r2_first,
        "run2_vs_run1_first_pct": C.rnd((r2_first - first) / first * 100, 1) if first and r2_first else None,
        "run2_vs_run1_last_pct": C.rnd((r2_first - last) / last * 100, 1) if last and r2_first else None,
        "outbox_max": max((max(r.get("outbox_elastic") or 0, r.get("outbox_neo4j") or 0) for r in rows), default=0),
    }
    C.write_csv(f"{args.prefix}write_longrun.csv", rows, args.out_dir)
    C.write_json(f"{args.prefix}write_longrun.json", summary, args.out_dir)
    C.print_table([{k: v for k, v in summary.items() if k != "env"}], title="write_longrun")
    return 0


async def main(args) -> int:
    ctl = C.make_client(args.base, timeout=15, max_conn=10)
    await C.check_api(ctl)
    st = await C.gen_status(ctl)
    if st.get("running"):
        C.log("генератор уже працює — зупиняю, щоб почати з чистого стану")
        await C.gen_stop(ctl)
        await C.wait_generator_stopped(ctl, 60)
    if args.reset:
        C.log("POST /generator/reset (видалення всіх даних)")
        await C.post_json(ctl, "/generator/reset", timeout=300)
    try:
        if args.duration_test:
            return await longrun(args, ctl)
        return await sweep(args, ctl)
    finally:
        await ctl.aclose()


DEFAULT_SPEEDS = "10,50,100,250,500,1000,2000,3000,5000"


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    C.add_common_args(ap)
    ap.add_argument("--speeds", default=DEFAULT_SPEEDS)
    ap.add_argument("--step-seconds", type=float, default=20.0)
    ap.add_argument("--settle-seconds", type=float, default=3.0, help="ігнорувати перші N с кожного кроку")
    ap.add_argument("--duration-test", type=float, default=0, help="довгий прогін N секунд (замість sweep)")
    ap.add_argument("--speed", type=int, default=2000, help="швидкість для довгого прогону")
    ap.add_argument("--pause-seconds", type=float, default=60.0)
    ap.add_argument("--after-seconds", type=float, default=120.0)
    ap.add_argument("--sample-every", type=float, default=5.0)
    ap.add_argument("--reset", action="store_true", help="ВИДАЛИТИ всі дані перед тестом")
    ap.add_argument("--prefix", default="")
    return ap.parse_args(argv)


if __name__ == "__main__":
    sys.exit(C.run(main(parse_args())))
