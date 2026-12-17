#!/usr/bin/env python3
"""Відмова вузла / компонента під навантаженням і перевірка, що дані НЕ втрачено.

Сценарій (за замовчуванням — сервер mongo-node-b):
  1. генератор зупинено, outbox порожній → фіксуємо лічильники (Mongo/ES/Neo4j, total_loaded);
  2. запускаємо запис (генератор --write-speed 500) і читання (тіньовий читач POST /shadow 20 rps
     + власний зонд --probe-rps 5: search / list / episode, щоб точно рахувати статуси відповідей);
  3. baseline --baseline-seconds (15);
  4. `docker stop bdis_mongo_node_b` (--hard → docker kill; --two → b і c; --nodes a,d — довільно);
  5. --down-seconds (30) щосекунди пишемо: /generator/status, /cluster/topology (primary кожного RS),
     /metrics/live (write rps, read p95, outbox), /health/deep;
  6. `docker start ...`; чекаємо, поки всі члени RS здорові та lag ≤ --max-lag (catch-up);
  7. ще --post-seconds (20) запису, потім стоп генератора, дренаж outbox (--auto-resync, якщо
     needs_resync), зупинка тіньового читача;
  8. перевірка: Mongo count (motor → mongodb://localhost:27017, podcasts.episodes) приріс рівно на
     стільки, скільки генератор записав (total_loaded); ES _count == Mongo; Neo4j episodes (/stats) == Mongo.
     → PASS / FAIL.

Метрики: час до нового PRIMARY по кожному RS, тривалість паузи запису, помилки читання під час
відмови, час наздоганяння (catch-up) вузла, що повернувся.

--component redis|elastic|neo4j — зупиняє bdis_redis / bdis_elasticsearch / bdis_neo4j замість
Mongo-вузла; перевіряє деградацію: жодного 5xx на search/catalog, outbox росте й потім дренується.

Вихід: failover_<scenario>.csv (таймлайн по секундах), failover_<scenario>_probes.csv (кожен зонд),
       failover_<scenario>.json (підсумок і вердикт).  scenario = mongo_b | mongo_b_hard | mongo_bc | elastic | ...

Без docker (перевірка скрипта): --no-docker [--fault-hook URL] — замість docker робить POST на URL.

Приклади:
  .venv/bin/python scripts/bench/failover_test.py                 # м'яка зупинка node-b
  .venv/bin/python scripts/bench/failover_test.py --hard --two    # kill b і c (shard2RS втрачає більшість)
  .venv/bin/python scripts/bench/failover_test.py --component elastic
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections import defaultdict

import common as C

COMPONENT_CONTAINERS = {"redis": "bdis_redis", "elastic": "bdis_elasticsearch", "neo4j": "bdis_neo4j"}
HEALTHY_STATES = {"PRIMARY", "SECONDARY", "ARBITER"}


# --------------------------------------------------------------------------- #
# Підрахунок документів
# --------------------------------------------------------------------------- #

async def count_all(args, ctl) -> dict:
    out: dict = {"mongo": None, "elastic": None, "neo4j": None, "source": {}}
    stats = await C.get_json(ctl, "/stats", timeout=60) or {}
    if args.count_source == "direct":
        try:
            from motor.motor_asyncio import AsyncIOMotorClient
            mc = AsyncIOMotorClient(args.mongo_uri, serverSelectionTimeoutMS=5000)
            out["mongo"] = await mc[C.MONGO_DB][C.MONGO_COLL].count_documents({})
            out["source"]["mongo"] = "motor count_documents"
            mc.close()
        except Exception as e:  # noqa: BLE001
            C.log(f"  motor недоступний ({e}) → /stats.mongo_count")
        try:
            async with C.make_client(args.es_url, timeout=30, max_conn=2) as es:
                await C.call(es, "POST", f"/{C.ES_INDEX}/_refresh")
                r = await C.call(es, "GET", f"/{C.ES_INDEX}/_count")
                if not r.ok:
                    raise RuntimeError(r.error or f"HTTP {r.status}")
                out["elastic"] = r.data["count"]
                out["source"]["elastic"] = "ES _count"
        except Exception as e:  # noqa: BLE001
            C.log(f"  ES напряму недоступний ({e}) → /stats.elastic_count")
    if out["mongo"] is None:
        out["mongo"] = stats.get("mongo_count")
        out["source"]["mongo"] = "/stats"
    if out["elastic"] is None:
        out["elastic"] = stats.get("elastic_count")
        out["source"]["elastic"] = "/stats"
    nodes = stats.get("neo4j_nodes") or {}
    for k, v in nodes.items():
        if k.lower().startswith("episode"):
            out["neo4j"] = v
    out["source"]["neo4j"] = "/stats.neo4j_nodes"
    return out


# --------------------------------------------------------------------------- #
# Таймлайн
# --------------------------------------------------------------------------- #

def topo_summary(topo: dict | None, down_servers: list[str]) -> dict:
    if not topo:
        return {"topo_ok": False}
    prim = {}
    writable = 0
    for rs in topo.get("replica_sets") or []:
        prim[rs.get("name")] = rs.get("primary")
        writable += 1 if rs.get("writable") else 0
    unhealthy = []
    lag_max = 0.0
    for srv in topo.get("servers") or []:
        for m in srv.get("members") or []:
            if m.get("health") != 1 or m.get("state") not in HEALTHY_STATES:
                unhealthy.append(m.get("host"))
            if m.get("lag_sec") is not None:
                lag_max = max(lag_max, float(m.get("lag_sec") or 0))
    return {"topo_ok": True, "primaries": prim, "rs_writable": writable,
            "rs_total": len(topo.get("replica_sets") or []), "members_unhealthy": len(unhealthy),
            "unhealthy": unhealthy, "lag_max_sec": lag_max,
            "servers_up": {s.get("name"): s.get("up") for s in topo.get("servers") or []}}


class Run:
    def __init__(self, args):
        self.args = args
        self.t0 = C.now()
        self.phase = "baseline"
        self.timeline: list[dict] = []
        self.probes: list[dict] = []
        self.events: list[dict] = []
        self.stop = asyncio.Event()

    def t(self) -> float:
        return round(C.now() - self.t0, 2)

    def event(self, name: str, **kw) -> None:
        e = {"t_sec": self.t(), "event": name, **kw}
        self.events.append(e)
        C.log(f"[t={e['t_sec']:.1f}s] {name} {kw if kw else ''}")

    async def sampler(self, ctl, down_servers: list[str]) -> None:
        while not self.stop.is_set():
            tick = C.now()
            st, m, topo, hd = await asyncio.gather(
                C.get_json(ctl, "/generator/status", timeout=2),
                C.metrics_live(ctl, timeout=2),
                C.get_json(ctl, "/cluster/topology", timeout=3) if self.args.component is None
                else asyncio.sleep(0, None),
                C.get_json(ctl, "/health/deep", timeout=3))
            st = st or {}
            row = {"t_sec": self.t(), "phase": self.phase,
                   "gen_running": st.get("running"), "total_loaded": st.get("total_loaded"),
                   "gen_paused_reason": st.get("paused_reason"), "gen_error": st.get("error"),
                   **C.flat_metrics(m)}
            if self.args.component is None:
                ts = topo_summary(topo, down_servers)
                row.update({k: v for k, v in ts.items() if k not in ("unhealthy", "servers_up")})
                row["unhealthy"] = ",".join(ts.get("unhealthy") or [])
            comps = (hd or {}).get("components") or {}
            row["health_overall"] = (hd or {}).get("overall")
            for c in ("mongo", "elastic", "neo4j", "redis"):
                row[f"{c}_up"] = (comps.get(c) or {}).get("up")
            self.timeline.append(row)
            await asyncio.sleep(max(0.0, 1.0 - (C.now() - tick)))

    async def prober(self, ctl, episodes: list[dict], qpool: C.QueryPool) -> None:
        """Власний зонд читання: --probe-rps запитів/с (search / list / episode по черзі)."""
        i = 0
        interval = 1.0 / max(0.1, self.args.probe_rps)
        tasks = set()

        async def one(kind, method, path, body=None, params=None):
            ts = self.t()
            phase = self.phase
            r = await C.call(ctl, method, path, json_body=body, params=params, timeout=self.args.probe_timeout)
            d = r.data if isinstance(r.data, dict) else {}
            self.probes.append({"t_sec": ts, "phase": phase, "kind": kind, "status": r.status,
                                "latency_ms": C.rnd(r.ms), "source": d.get("source"),
                                "degraded": d.get("degraded"), "error": r.error or (d.get("detail") if not r.ok else None),
                                "component": d.get("component")})

        while not self.stop.is_set():
            k = i % 3
            if k == 0:
                q, _ = qpool.next()
                coro = one("search", "POST", "/search", body={"query": q, "page": 1, "page_size": 20})
            elif k == 1 or not episodes:
                coro = one("list", "GET", "/episodes", params={"topic": C.TOPICS[i % 5], "page": 1, "page_size": 20})
            else:
                coro = one("episode", "GET", f"/episodes/{episodes[i % len(episodes)]['episode_id']}")
            t = asyncio.create_task(coro)
            tasks.add(t)
            t.add_done_callback(tasks.discard)
            i += 1
            await asyncio.sleep(interval)
        if tasks:
            await asyncio.wait(tasks, timeout=self.args.probe_timeout + 1)


# --------------------------------------------------------------------------- #
# Fault injection
# --------------------------------------------------------------------------- #

async def inject(args, run: Run, ctl, containers: list[str], action: str) -> None:
    if args.no_docker:
        if args.fault_hook:
            for c in containers:
                r = await C.call(ctl, "POST", args.fault_hook, json_body={"target": c, "action": action})
                run.event(f"hook {action}", container=c, status=r.status)
        else:
            run.event(f"(no-docker) пропущено docker {action}", containers=containers)
        return
    cmd = {"stop": "stop -t 10", "kill": "kill", "start": "start"}[action]
    results = await asyncio.gather(*(C.docker_async(f"{cmd} {c}") for c in containers))
    for c, (rc, outp) in zip(containers, results):
        run.event(f"docker {action}", container=c, rc=rc, out=outp[-200:])


# --------------------------------------------------------------------------- #
# Аналіз
# --------------------------------------------------------------------------- #

def analyze(args, run: Run, t_fault, t_restore, t_healthy, baseline_prims: dict,
            down_servers: list[str]) -> dict:
    tl = run.timeline
    res: dict = {}
    # 1) час до нового PRIMARY
    if args.component is None:
        fo = {}
        for rs, p in baseline_prims.items():
            on_down = p and any(p.startswith(s) for s in down_servers)
            if not on_down:
                fo[rs] = {"primary_before": p, "failover_s": None, "note": "primary не на вимкненому вузлі"}
                continue
            new_p, t_new = None, None
            for r in tl:
                if r["t_sec"] < t_fault:
                    continue
                cur = (r.get("primaries") or {}).get(rs)
                if cur and not any(cur.startswith(s) for s in down_servers):
                    new_p, t_new = cur, r["t_sec"]
                    break
            fo[rs] = {"primary_before": p, "primary_after": new_p,
                      "failover_s": C.rnd(t_new - t_fault, 1) if t_new is not None else None,
                      "note": "" if t_new is not None else "нового PRIMARY не обрано (немає більшості?)"}
        res["failover"] = fo
    # 2) паузи запису (за приростом total_loaded / total_written)
    key = "total_loaded" if any(r.get("total_loaded") for r in tl) else "total_written"
    pts = [(r["t_sec"], r.get(key)) for r in tl if r.get(key) is not None and r["phase"] in
           ("baseline", "outage", "recovery", "post")]
    zero, longest, cur, cur_start, longest_start = 0.0, 0.0, 0.0, None, None
    for (ta, va), (tb, vb) in zip(pts, pts[1:]):
        if tb < t_fault:
            continue
        if vb <= va:
            zero += tb - ta
            if cur == 0:
                cur_start = ta
            cur += tb - ta
            if cur > longest:
                longest, longest_start = cur, cur_start
        else:
            cur = 0
    res["write_pause_total_s"] = C.rnd(zero, 1)
    res["write_pause_longest_s"] = C.rnd(longest, 1)
    res["write_pause_longest_from_t"] = longest_start
    res["write_counter_field"] = key
    # швидкість запису по фазах
    by_phase = defaultdict(list)
    for r in tl:
        if r.get("write_rps") is not None:
            by_phase[r["phase"]].append(r["write_rps"])
    res["write_rps_by_phase"] = {k: C.rnd(C.mean(v), 1) for k, v in by_phase.items()}
    # 3) читання: зонди по фазах
    pr = {}
    for ph in ("baseline", "outage", "recovery", "post", "drain"):
        ps = [p for p in run.probes if p["phase"] == ph]
        if not ps:
            continue
        lat = [p["latency_ms"] for p in ps if 200 <= p["status"] < 400]
        pr[ph] = {"n": len(ps), "errors": sum(1 for p in ps if not (200 <= p["status"] < 400)),
                  "5xx": sum(1 for p in ps if p["status"] >= 500),
                  "net_errors": sum(1 for p in ps if p["status"] == 0),
                  "p50_ms": C.rnd(C.percentile(lat, 50)), "p95_ms": C.rnd(C.percentile(lat, 95)),
                  "by_kind_5xx": {k: sum(1 for p in ps if p["kind"] == k and (p["status"] >= 500 or p["status"] == 0))
                                  for k in ("search", "list", "episode")},
                  "degraded": sum(1 for p in ps if p.get("degraded")),
                  "sources": dict(sorted({s: sum(1 for p in ps if p.get("source") == s)
                                          for s in {p.get("source") for p in ps if p.get("source")}}.items()))}
    res["reads"] = pr
    win = [p for p in run.probes if t_fault <= p["t_sec"] <= (t_healthy or t_restore or 1e18)]
    res["read_errors_during_outage"] = sum(1 for p in win if not (200 <= p["status"] < 400))
    res["read_requests_during_outage"] = len(win)
    # 4) catch-up
    res["t_fault"] = t_fault
    res["t_restore"] = t_restore
    res["t_healthy"] = t_healthy
    res["outage_s"] = C.rnd(t_restore - t_fault, 1) if t_restore else None
    res["catch_up_s"] = C.rnd(t_healthy - t_restore, 1) if t_healthy and t_restore else None
    # 5) outbox
    for c in ("elastic", "neo4j"):
        vals = [r.get(f"outbox_{c}") or 0 for r in tl]
        res[f"outbox_{c}_max"] = max(vals) if vals else None
        res[f"outbox_{c}_final"] = vals[-1] if vals else None
    return res


# --------------------------------------------------------------------------- #

async def main(args) -> int:
    if args.two:
        args.nodes = "b,c"
    nodes = C.parse_list(args.nodes or args.node, str)
    if args.component:
        containers = [COMPONENT_CONTAINERS[args.component]]
        scenario = args.component
        down_servers: list[str] = []
    else:
        containers = [f"{args.container_prefix}{n}" for n in nodes]
        scenario = "mongo_" + "".join(nodes)
        down_servers = [f"mongo-node-{n}" for n in nodes]
    if args.hard:
        scenario += "_hard"
    scenario = args.scenario or scenario
    if args.quick:
        args.baseline_seconds = min(args.baseline_seconds, 5)
        args.down_seconds = min(args.down_seconds, 10)
        args.post_seconds = min(args.post_seconds, 5)
    C.log(f"сценарій {scenario}: контейнери {containers}, запис {args.write_speed}/с, тінь {args.shadow_rps} rps")

    ctl = C.make_client(args.base, timeout=10, max_conn=50)
    probe_client = C.make_client(args.base, timeout=args.probe_timeout, max_conn=50)
    await C.check_api(ctl)

    # 1. чистий старт
    if (await C.gen_status(ctl)).get("running"):
        C.log("генератор працює — зупиняю")
        await C.gen_stop(ctl)
        await C.wait_generator_stopped(ctl, 60)
    await C.wait_outbox_drained(ctl, 120)
    before = await count_all(args, ctl)
    st_pre = await C.gen_status(ctl)
    C.log(f"до тесту: {before}; generator total_loaded={st_pre.get('total_loaded')}")
    episodes = await C.sample_episode_ids(ctl, n=200)
    qpool = C.QueryPool(C.load_vocabulary(), repeat_ratio=0.2, seed=args.seed)

    run = Run(args)
    fault_active = False
    t_fault = t_restore = t_healthy = None
    verdict: dict = {}
    sampler = prober = None
    baseline_prims: dict = {}
    loaded_base = 0
    try:
        await C.shadow_set(ctl, args.shadow_rps, 0.2)
        await C.gen_start(ctl, args.write_speed)
        st0 = await C.gen_status(ctl)
        pre_total = st_pre.get("total_loaded") or 0
        loaded_base = pre_total if (st0.get("total_loaded") or 0) >= pre_total else 0
        run.event("старт запису/читання", loaded_base=loaded_base)
        sampler = asyncio.create_task(run.sampler(ctl, down_servers))
        prober = asyncio.create_task(run.prober(probe_client, episodes, qpool))

        await asyncio.sleep(args.baseline_seconds)
        for r in reversed(run.timeline):
            if r.get("primaries"):
                baseline_prims = dict(r["primaries"])
                break

        # 2. відмова
        run.phase = "outage"
        t_fault = run.t()
        fault_active = True
        run.event("FAULT", action="kill" if args.hard else "stop", containers=containers)
        await inject(args, run, ctl, containers, "kill" if args.hard else "stop")
        await asyncio.sleep(max(0.0, args.down_seconds - (run.t() - t_fault)))

        # 3. повернення
        run.phase = "recovery"
        t_restore = run.t()
        run.event("RESTORE", containers=containers)
        await inject(args, run, ctl, containers, "start")
        fault_active = False

        async def healthy() -> bool:
            if args.component:
                hd = await C.get_json(ctl, "/health/deep", timeout=3) or {}
                return bool(((hd.get("components") or {}).get(args.component) or {}).get("up"))
            topo = await C.get_json(ctl, "/cluster/topology", timeout=3)
            ts = topo_summary(topo, down_servers)
            return (ts.get("topo_ok") and ts.get("members_unhealthy") == 0
                    and ts.get("rs_writable") == ts.get("rs_total") and ts.get("lag_max_sec", 0) <= args.max_lag)
        if await C.wait_until(healthy, args.recovery_timeout, 1.0, "усі члени здорові"):
            t_healthy = run.t()
            run.event("HEALTHY", catch_up_s=round(t_healthy - t_restore, 1))

        # 4. ще трохи запису, потім стоп і дренаж
        run.phase = "post"
        await asyncio.sleep(args.post_seconds)
        run.phase = "drain"
        run.event("стоп генератора")
        await C.gen_stop(ctl)
        await C.wait_generator_stopped(ctl, 120)
        await C.shadow_set(ctl, 0)
        drained = await C.wait_outbox_drained(ctl, args.drain_timeout)
        ob = await C.get_json(ctl, "/admin/outbox", timeout=5) or {}
        resync = [c for c in ("elastic", "neo4j") if (ob.get(c) or {}).get("needs_resync")]
        if resync:
            run.event("needs_resync", components=resync)
            if args.auto_resync:
                for c in resync:
                    await C.post_json(ctl, f"/admin/resync/{c}", timeout=10)

                async def resync_done() -> bool:
                    s = await C.get_json(ctl, "/admin/resync", timeout=5) or {}
                    return all(not (s.get(c) or {}).get("running") for c in resync)
                await asyncio.sleep(2)
                await C.wait_until(resync_done, args.drain_timeout, 2.0, "resync")
                run.event("resync завершено")
        run.event("outbox дреновано" if drained else "outbox НЕ дреновано (таймаут)")
        await asyncio.sleep(2)
    finally:
        if fault_active and not args.leave_down:
            C.log("АВАРІЙНЕ відновлення: повертаю контейнери")
            await inject(args, run, ctl, containers, "start")
        run.stop.set()
        for t in (sampler, prober):
            if t:
                try:
                    await asyncio.wait_for(t, 15)
                except Exception:  # noqa: BLE001
                    t.cancel()
        try:
            await C.shadow_set(ctl, 0)
            await C.gen_stop(ctl)
        except Exception:  # noqa: BLE001
            pass

    # 5. перевірка
    st_end = await C.gen_status(ctl)
    after = await count_all(args, ctl)
    loaded_delta = (st_end.get("total_loaded") or 0) - loaded_base
    m_delta = (after["mongo"] or 0) - (before["mongo"] or 0)
    checks = {
        "mongo_delta_eq_loaded": m_delta == loaded_delta,
        "elastic_eq_mongo": after["elastic"] == after["mongo"],
        "neo4j_eq_mongo": after["neo4j"] == after["mongo"],
        "elastic_delta_eq_mongo_delta": (after["elastic"] or 0) - (before["elastic"] or 0) == m_delta,
        "neo4j_delta_eq_mongo_delta": (after["neo4j"] or 0) - (before["neo4j"] or 0) == m_delta,
        "writes_happened": loaded_delta > 0,
    }
    analysis = analyze(args, run, t_fault or 0, t_restore, t_healthy, baseline_prims, down_servers)
    strict = all(checks[k] for k in ("mongo_delta_eq_loaded", "elastic_eq_mongo", "neo4j_eq_mongo", "writes_happened"))
    by_delta = all(checks[k] for k in ("mongo_delta_eq_loaded", "elastic_delta_eq_mongo_delta",
                                       "neo4j_delta_eq_mongo_delta", "writes_happened"))
    if args.component:
        o = analysis["reads"].get("outage", {})
        checks["no_5xx_search_catalog"] = sum((o.get("by_kind_5xx") or {}).values()) == 0
        if args.component in ("elastic", "neo4j"):
            checks["outbox_grew"] = (analysis.get(f"outbox_{args.component}_max") or 0) > 0
            checks["outbox_drained"] = (analysis.get(f"outbox_{args.component}_final") or 0) == 0
        extra_ok = all(checks[k] for k in ("no_5xx_search_catalog", "outbox_grew", "outbox_drained") if k in checks)
        strict, by_delta = strict and extra_ok, by_delta and extra_ok
    verdict = "PASS" if strict else ("PASS_DELTA" if by_delta else "FAIL")
    summary = {
        "env": C.env_info(args), "scenario": scenario, "containers": containers, "hard": args.hard,
        "write_speed": args.write_speed, "shadow_rps": args.shadow_rps, "verdict": verdict,
        "verdict_note": {"PASS": "дані не втрачено, лічильники всіх БД збігаються",
                         "PASS_DELTA": "приріст однаковий в усіх БД, але абсолютні лічильники різнились ще до тесту",
                         "FAIL": "дивіться checks"}[verdict],
        "counts_before": before, "counts_after": after, "loaded_base": loaded_base,
        "loaded_end": st_end.get("total_loaded"), "loaded_delta": loaded_delta, "mongo_delta": m_delta,
        "lost": loaded_delta - m_delta, "checks": checks, "baseline_primaries": baseline_prims,
        **analysis, "events": run.events,
    }
    # агрегати зондів по секундах у таймлайн
    per_sec = defaultdict(list)
    for p in run.probes:
        per_sec[int(p["t_sec"])].append(p)
    for r in run.timeline:
        ps = per_sec.get(int(r["t_sec"]), [])
        lat = [p["latency_ms"] for p in ps if 200 <= p["status"] < 400]
        r["probe_n"] = len(ps)
        r["probe_errors"] = sum(1 for p in ps if not (200 <= p["status"] < 400))
        r["probe_p95_ms"] = C.rnd(C.percentile(lat, 95))
        r["probe_max_ms"] = C.rnd(max(lat) if lat else None)
    C.write_csv(f"{args.prefix}failover_{scenario}.csv", run.timeline, args.out_dir)
    C.write_csv(f"{args.prefix}failover_{scenario}_probes.csv", run.probes, args.out_dir)
    C.write_json(f"{args.prefix}failover_{scenario}.json", summary, args.out_dir)

    print(f"\n== failover {scenario}: {verdict} ==")
    print(f"  до: {before}\n  після: {after}")
    print(f"  записано генератором: {loaded_delta}, приріст Mongo: {m_delta}, втрачено: {loaded_delta - m_delta}")
    for k, v in checks.items():
        print(f"  [{'OK' if v else 'XX'}] {k}")
    if analysis.get("failover"):
        for rs, f in analysis["failover"].items():
            if f["failover_s"] is None and f["note"].startswith("primary не"):
                print(f"  {rs}: {f['primary_before']} (без змін — {f['note']})")
            else:
                print(f"  {rs}: {f['primary_before']} → {f.get('primary_after')} за {f['failover_s']} с {f['note']}")
    print(f"  пауза запису: всього {analysis['write_pause_total_s']} с, найдовша {analysis['write_pause_longest_s']} с")
    print(f"  читання під час відмови: {analysis['read_errors_during_outage']} помилок з "
          f"{analysis['read_requests_during_outage']}")
    print(f"  catch-up після повернення: {analysis['catch_up_s']} с")
    await ctl.aclose()
    await probe_client.aclose()
    return 0 if verdict != "FAIL" else 1


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    C.add_common_args(ap)
    ap.add_argument("--node", default="b", help="літера сервера mongo-node-<x> (a..d)")
    ap.add_argument("--nodes", default=None, help="кілька серверів, напр. b,c")
    ap.add_argument("--two", action="store_true", help="= --nodes b,c")
    ap.add_argument("--hard", action="store_true", help="docker kill замість docker stop")
    ap.add_argument("--component", choices=list(COMPONENT_CONTAINERS), default=None)
    ap.add_argument("--container-prefix", default="bdis_mongo_node_")
    ap.add_argument("--scenario", default=None, help="перевизначити назву сценарію (ім'я файлу)")
    ap.add_argument("--write-speed", type=int, default=500)
    ap.add_argument("--shadow-rps", type=float, default=20)
    ap.add_argument("--probe-rps", type=float, default=5)
    ap.add_argument("--probe-timeout", type=float, default=5.0)
    ap.add_argument("--baseline-seconds", type=float, default=15)
    ap.add_argument("--down-seconds", type=float, default=30)
    ap.add_argument("--post-seconds", type=float, default=20)
    ap.add_argument("--recovery-timeout", type=float, default=300)
    ap.add_argument("--drain-timeout", type=float, default=300)
    ap.add_argument("--max-lag", type=float, default=2.0, help="макс. lag реплік (с), щоб вважати вузол наздогнаним")
    ap.add_argument("--auto-resync", action="store_true", help="запустити /admin/resync, якщо needs_resync")
    ap.add_argument("--count-source", choices=["direct", "api"], default="direct")
    ap.add_argument("--mongo-uri", default=C.DEFAULT_MONGO)
    ap.add_argument("--es-url", default=C.DEFAULT_ES)
    ap.add_argument("--no-docker", action="store_true", help="не викликати docker (для перевірки скрипта)")
    ap.add_argument("--fault-hook", default=None, help="(dev) POST-URL замість docker, напр. /__mock/fault")
    ap.add_argument("--leave-down", action="store_true", help="не повертати контейнер при аварійному виході")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--prefix", default="")
    return ap.parse_args(argv)


if __name__ == "__main__":
    sys.exit(C.run(main(parse_args())))
