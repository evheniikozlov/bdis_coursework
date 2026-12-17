#!/usr/bin/env python3
"""Будує графіки для звіту з report/data/* → report/figures/bench_*.png.

Кожен графік будується лише якщо є відповідні дані (інакше — пропуск із повідомленням).
Кольори: MongoDB — зелений, Elasticsearch — жовто-помаранчевий, Neo4j — синій, Redis — червоний.
Червоний/зелений важко розрізнити при дальтонізмі, тому кожна серія має ще й свій маркер/тип лінії,
а назви підписані на осях або в легенді.

  .venv/bin/python scripts/bench/plot.py                       # реальні дані
  .venv/bin/python scripts/bench/plot.py --data-dir report/data/mock --prefix mock_ --fig-dir report/data/mock
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.ticker  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402

sys.path.insert(0, os.path.dirname(__file__))
import common as C  # noqa: E402

DB_COLOR = {"mongo": "#008a17", "elastic": "#e09a00", "neo4j": "#257de0", "redis": "#d62f3a"}
DB_MARK = {"mongo": "o", "elastic": "s", "neo4j": "^", "redis": "D"}
DB_LS = {"mongo": "-", "elastic": "--", "neo4j": "-.", "redis": ":"}
DB_NAME = {"mongo": "MongoDB", "elastic": "Elasticsearch", "neo4j": "Neo4j", "redis": "Redis"}
CAT = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
GREY = "#8a8a8a"
INK = "#222222"
INK2 = "#666666"
SLO_COLOR = "#b3261e"
PCT_COLOR = {"p50": "#9cc3f0", "p95": "#257de0", "p99": "#0b3f80"}
PCT_MARK = {"p50": "o", "p95": "s", "p99": "^"}

plt.rcParams.update({
    "figure.dpi": 150, "savefig.dpi": 150, "font.size": 9.5, "axes.titlesize": 11, "axes.labelsize": 9.5,
    "axes.edgecolor": "#bbbbbb", "axes.labelcolor": INK, "xtick.color": INK2, "ytick.color": INK2,
    "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "grid.color": "#e6e6e6",
    "grid.linewidth": 0.8, "axes.axisbelow": True, "legend.frameon": False, "lines.linewidth": 2,
    "lines.markersize": 5, "font.family": "DejaVu Sans", "figure.facecolor": "white",
})

MADE: list[str] = []
SKIPPED: list[str] = []


class P:
    data: Path
    figs: Path
    prefix: str


def f(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def load_csv(name: str) -> list[dict] | None:
    p = P.data / f"{P.prefix}{name}"
    return C.read_csv(p) if p.exists() else None


def load_json(name: str):
    p = P.data / f"{P.prefix}{name}"
    if not p.exists():
        return None
    with p.open(encoding="utf-8") as fh:
        return json.load(fh)


def save(fig, name: str) -> None:
    out = P.figs / f"{P.prefix}bench_{name}.png"  # префікс (mock_) і для графіків
    fig.savefig(out, bbox_inches="tight")
    plt.close(fig)
    MADE.append(str(out))


def skip(name: str, why: str) -> None:
    SKIPPED.append(f"bench_{name}.png — {why}")


def title(ax, text, sub=None):
    ax.set_title(text, loc="left", color=INK, fontweight="bold", pad=17 if sub else 6)
    if sub:
        ax.text(0, 1.012, sub, transform=ax.transAxes, color=INK2, fontsize=7.8, va="bottom", ha="left")


def mode_label(tag: str) -> str:
    base = tag.replace("_cold", "").replace("_warm", "")
    lab = "лише читання" if base == "read" else base.replace("read-during-write-", "читання під час запису ") + (
        " зап/с" if base.startswith("read-during-write") else "")
    if tag.endswith("_cold"):
        lab += " (холодний кеш)"
    elif tag.endswith("_warm"):
        lab += " (теплий кеш)"
    return lab


def _ticks(ax, xs, both=False):
    xs = sorted({x for x in xs if x})
    if not xs:
        return
    ax.set_xticks(xs)
    ax.set_xticklabels([f"{v:g}" for v in xs], fontsize=7.5)
    if both:
        ax.set_yticks(xs)
        ax.set_yticklabels([f"{v:g}" for v in xs], fontsize=7.5)
    ax.minorticks_off()


def shade(ax, t0, t1, color, label=None, alpha=0.13):
    if t0 is None or t1 is None:
        return
    ax.axvspan(t0, t1, color=color, alpha=alpha, lw=0, label=label)


# --------------------------------------------------------------------------- #
# 1-3. Навантаження на читання
# --------------------------------------------------------------------------- #

def read_modes() -> list[tuple[str, list[dict], dict]]:
    out = []
    for p in sorted(glob.glob(str(P.data / f"{P.prefix}loadtest_read_*.csv"))):
        tag = Path(p).stem[len(P.prefix) + len("loadtest_read_"):]
        rows = C.read_csv(Path(p))
        js = load_json(f"loadtest_read_{tag}.json") or {}
        out.append((tag, rows, js))
    order = lambda t: (t[0].endswith(("_cold", "_warm")), t[0] != "read", t[0])  # noqa: E731
    return sorted(out, key=order)


def plot_read_latency(modes) -> None:
    if not modes:
        return skip("read_latency", "немає loadtest_read_*.csv")
    n = len(modes)
    cols = min(3, n)
    rows_n = (n + cols - 1) // cols
    fig, axes = plt.subplots(rows_n, cols, figsize=(4.3 * cols, 3.4 * rows_n), sharey=True, squeeze=False)
    ymax = 0
    for i, (tag, rows, js) in enumerate(modes):
        ax = axes[i // cols][i % cols]
        tot = [r for r in rows if r["kind"] == "all"]
        x = [f(r["offered_rps"]) for r in tot]
        for p in ("p50", "p95", "p99"):
            y = [f(r[p]) for r in tot]
            ymax = max([ymax] + [v for v in y if v])
            ax.plot(x, y, color=PCT_COLOR[p], marker=PCT_MARK[p], label=p)
        ax.axhline(100, color=SLO_COLOR, ls="--", lw=1.2)
        ax.text(x[0] if x else 10, 104, "SLO 100 мс", color=SLO_COLOR, fontsize=7.5, va="bottom")
        knee = js.get("knee")
        if knee:
            ax.axvline(knee["offered_rps"], color=GREY, ls=":", lw=1.2)
            ax.annotate(f"коліно: {knee['offered_rps']} RPS ", (knee["offered_rps"], 0.03),
                        xycoords=("data", "axes fraction"), fontsize=7.5, color=INK, ha="right", va="bottom",
                        bbox={"boxstyle": "round,pad=0.2", "fc": "white", "ec": "none", "alpha": 0.85})
        errs = [(f(r["offered_rps"]), f(r["error_rate"])) for r in tot if (f(r["error_rate"]) or 0) > 0.01]
        for xe, er in errs:
            ax.annotate(f"{er:.0%} помил.", (xe, 0.12), xycoords=("data", "axes fraction"), fontsize=7,
                        color=SLO_COLOR, ha="center")
        ax.set_xscale("log")
        ax.set_yscale("log")
        ax.set_xticks(x)
        ax.set_xticklabels([f"{v:g}" for v in x], fontsize=7.5)
        ax.minorticks_off()
        ax.set_xlabel("подане навантаження, запитів/с (open-loop)")
        if i % cols == 0:
            ax.set_ylabel("латентність, мс (лог.)")
        title(ax, mode_label(tag))
    for j in range(n, rows_n * cols):
        axes[j // cols][j % cols].set_visible(False)
    axes[0][0].legend(loc="upper left", fontsize=8)
    fig.suptitle("Латентність читання vs навантаження (p50 / p95 / p99)", x=0.01, ha="left", fontweight="bold",
                 color=INK)
    fig.tight_layout()
    save(fig, "read_latency")


def plot_read_rps(modes) -> None:
    if not modes:
        return skip("read_rps", "немає loadtest_read_*.csv")
    fig, ax = plt.subplots(figsize=(6.4, 4.2))
    allx = []
    marks = ["o", "s", "^", "D", "v", "P", "X", "*"]
    for i, (tag, rows, js) in enumerate(modes[:8]):
        tot = [r for r in rows if r["kind"] == "all"]
        x = [f(r["offered_rps"]) for r in tot]
        y = [f(r["achieved_rps"]) for r in tot]
        allx += x
        ax.plot(x, y, color=CAT[i], marker=marks[i], label=mode_label(tag))
    if allx:
        lo, hi = min(allx), max(allx)
        ax.plot([lo, hi], [lo, hi], color=GREY, ls="--", lw=1, label="ідеал (achieved = offered)")
    ax.set_xscale("log")
    ax.set_yscale("log")
    _ticks(ax, allx, both=True)
    ax.set_xlabel("подане навантаження, запитів/с")
    ax.set_ylabel("досягнута пропускна здатність, відповідей/с")
    title(ax, "Досягнутий RPS vs поданий (читання)", "відхилення вниз від діагоналі = система не встигає")
    ax.legend(fontsize=8, loc="upper left")
    fig.tight_layout()
    save(fig, "read_rps")


def plot_read_kinds(modes) -> None:
    if not modes:
        return skip("read_kinds", "немає loadtest_read_*.csv")
    tag, rows, _ = modes[0]
    kinds = ["search", "episode", "list", "graph", "search:redis", "search:elastic"]
    kc = {"search": "#f47230", "episode": DB_COLOR["mongo"], "list": "#00b894", "graph": DB_COLOR["neo4j"],
          "search:redis": DB_COLOR["redis"], "search:elastic": DB_COLOR["elastic"]}
    km = {"search": "o", "episode": "s", "list": "v", "graph": "^", "search:redis": "D", "search:elastic": "P"}
    kl = {"search": "пошук (усі)", "episode": "картка епізоду (Mongo)", "list": "каталог з фільтрами (Mongo)",
          "graph": "графові запити (Neo4j)", "search:redis": "пошук — HIT (Redis)",
          "search:elastic": "пошук — MISS (Elasticsearch)"}
    fig, ax = plt.subplots(figsize=(6.6, 4.2))
    any_ = False
    for k in kinds:
        rr = [r for r in rows if r["kind"] == k and f(r["p95"]) is not None]
        if not rr:
            continue
        any_ = True
        ax.plot([f(r["offered_rps"]) for r in rr], [f(r["p95"]) for r in rr], color=kc[k], marker=km[k],
                ls="--" if ":" in k else "-", lw=1.6, label=kl[k])
    if not any_:
        plt.close(fig)
        return skip("read_kinds", "немає розбивки по типах")
    ax.axhline(100, color=SLO_COLOR, ls="--", lw=1.2, label="SLO 100 мс")
    ax.set_xscale("log")
    ax.set_yscale("log")
    _ticks(ax, [f(r["offered_rps"]) for r in rows if r["kind"] == "all"])
    ax.set_xlabel("подане навантаження, запитів/с")
    ax.set_ylabel("p95, мс (лог.)")
    title(ax, f"p95 за типом запиту — {mode_label(tag)}")
    ax.legend(fontsize=7.5, loc="upper left", bbox_to_anchor=(1.01, 1.0))
    fig.tight_layout()
    save(fig, "read_kinds")


# --------------------------------------------------------------------------- #
# 4-5. Запис
# --------------------------------------------------------------------------- #

def plot_write_sweep() -> None:
    rows = load_csv("write_sweep.csv")
    if not rows:
        return skip("write_sweep", "немає write_sweep.csv")
    js = load_json("write_sweep.json") or {}
    x = [f(r["target"]) for r in rows]
    fig, (ax, ax2) = plt.subplots(1, 2, figsize=(11, 4.2), gridspec_kw={"width_ratios": [1.5, 1]})
    ax.plot(x, x, color=GREY, ls="--", lw=1, label="ціль (target)")
    ax.plot(x, [f(r["actual_rps"]) for r in rows], color=INK, marker="o", lw=2.4, label="генератор, фактично")
    for db in ("mongo", "elastic", "neo4j"):
        ax.plot(x, [f(r.get(f"{db}_rps")) for r in rows], color=DB_COLOR[db], marker=DB_MARK[db], ls=DB_LS[db],
                lw=1.6, label=DB_NAME[db])
    sat = js.get("saturation")
    if sat:
        ax.axvline(sat["target"], color=SLO_COLOR, ls=":", lw=1.2)
        ax.annotate(f"насичення: ціль {sat['target']}, факт {sat['actual']:.0f}", (sat["target"], 0.04),
                    xycoords=("data", "axes fraction"), ha="right", fontsize=8, color=SLO_COLOR)
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xticks(x)
    ax.set_xticklabels([f"{v:g}" for v in x], fontsize=7.5)
    ax.minorticks_off()
    ax.set_xlabel("цільова швидкість генератора, записів/с")
    ax.set_ylabel("фактична швидкість запису, записів/с")
    title(ax, "Швидкість запису: ціль vs факт")
    ax.legend(fontsize=8, loc="upper left")
    for db in ("mongo", "elastic", "neo4j"):
        ax2.plot(x, [f(r.get(f"{db}_batch_ms")) for r in rows], color=DB_COLOR[db], marker=DB_MARK[db],
                 ls=DB_LS[db], lw=1.6, label=DB_NAME[db])
    ax2.set_xscale("log")
    ax2.set_xticks(x)
    ax2.set_xticklabels([f"{v:g}" for v in x], fontsize=7.5)
    ax2.minorticks_off()
    ax2.set_xlabel("цільова швидкість, записів/с")
    ax2.set_ylabel("час запису одного батчу, мс")
    title(ax2, "Час батчу по БД")
    ax2.legend(fontsize=8)
    fig.tight_layout()
    save(fig, "write_sweep")


def plot_write_longrun() -> None:
    rows = load_csv("write_longrun.csv")
    if not rows:
        return skip("write_longrun", "немає write_longrun.csv")
    js = load_json("write_longrun.json") or {}
    t = [f(r["t_sec"]) for r in rows]
    fig, (ax, ax2) = plt.subplots(2, 1, figsize=(10.5, 5.8), sharex=True, gridspec_kw={"height_ratios": [2, 1]})
    phases = [r["phase"] for r in rows]
    for ph, col, lab in (("pause", GREY, "пауза (генератор зупинено)"),):
        ts = [t[i] for i, p in enumerate(phases) if p == ph]
        if ts:
            shade(ax, min(ts), max(ts), col, lab, 0.18)
            shade(ax2, min(ts), max(ts), col, None, 0.18)
    tgt = f(rows[0]["target"]) if rows else None
    if tgt:
        ax.axhline(tgt, color=GREY, ls="--", lw=1, label=f"ціль {tgt:g} записів/с")
    ax.plot(t, [f(r["actual_rps"]) for r in rows], color=INK, lw=2, marker="o", ms=3,
            label="фактично (Δ total_written / Δt)")
    for db in ("mongo", "elastic", "neo4j"):
        ax.plot(t, [f(r.get(f"{db}_rps")) for r in rows], color=DB_COLOR[db], ls=DB_LS[db], lw=1.3,
                label=DB_NAME[db])
    ax.set_ylabel("записів/с")
    ax.set_ylim(bottom=0)
    sub = None
    if js.get("run1_change_pct") is not None:
        w = js.get("window_s")
        sub = (f"середнє за перші {w:g} с: {js['run1_first_window_rps']} → за останні {w:g} с: "
               f"{js['run1_last_window_rps']} записів/с ({js['run1_change_pct']:+}%); після паузи й перезапуску: "
               f"{js.get('run2_first_window_rps')} ({js.get('run2_vs_run1_first_pct'):+}% від старту)")
        if js.get("degradation_starts_at_s"):
            sub += f"; падіння < 90 % з t ≈ {js['degradation_starts_at_s']:.0f} с"
    title(ax, "Тривалий запис: чи падає швидкість з часом", sub)
    ax.legend(fontsize=7.5, loc="upper left", bbox_to_anchor=(1.01, 1.0))
    for db in ("elastic", "neo4j"):
        ax2.plot(t, [f(r.get(f"outbox_{db}")) for r in rows], color=DB_COLOR[db], ls=DB_LS[db], lw=1.6,
                 label=f"outbox {DB_NAME[db]}")
    ax2.set_ylabel("черга (outbox), записів")
    ax2.set_xlabel("час від початку, с")
    ax2.legend(fontsize=7.5, loc="upper left", bbox_to_anchor=(1.01, 1.0))
    fig.tight_layout()
    save(fig, "write_longrun")


def plot_shard_compare() -> None:
    rows = load_csv("shard_compare.csv")
    if not rows:
        return skip("shard_compare", "немає shard_compare.csv")
    fig, ax = plt.subplots(figsize=(7, 4))
    n = len(rows)
    xs = list(range(n))
    w = 0.36
    s1 = [f(r["single_mean"]) for r in rows]
    s3 = [f(r["sharded_mean"]) for r in rows]
    e1 = [f(r["single_stdev"]) or 0 for r in rows]
    e3 = [f(r["sharded_stdev"]) or 0 for r in rows]
    ax.bar([x - w / 2 - 0.01 for x in xs], s1, w, yerr=e1, color="#b7b7b7", label="1 шард (нешардована колекція)",
           capsize=3, error_kw={"lw": 1, "ecolor": INK2})
    ax.bar([x + w / 2 + 0.01 for x in xs], s3, w, yerr=e3, color=DB_COLOR["mongo"], label="3 шарди (hashed ключ)",
           capsize=3, error_kw={"lw": 1, "ecolor": INK2})
    for x, a, b, r in zip(xs, s1, s3, rows):
        if a and b:
            ax.text(x + w / 2, b + (f(r["sharded_stdev"]) or 0) + max(s3) * 0.02, f"×{b / a:.2f}", ha="center",
                    fontsize=8.5, color=INK, fontweight="bold")
    ax.set_xticks(xs)
    ax.set_xticklabels([f"{int(f(r['n'])):,} док.".replace(",", " ") + f"\n({r['runs']} прогони)" for r in rows])
    ax.set_ylabel("швидкість запису, документів/с")
    title(ax, "Ті самі дані: запис в 1 шард vs 3 шарди", "середнє ± ст. відхилення; над стовпцем — прискорення")
    ax.legend(fontsize=8, loc="upper left")
    ax.set_ylim(0, max(s3 + s1) * 1.22)
    ax.grid(axis="x", visible=False)
    fig.tight_layout()
    save(fig, "shard_compare")


# --------------------------------------------------------------------------- #
# 6-7. Redis vs ES, оновлення кешу
# --------------------------------------------------------------------------- #

def path_db(path: str) -> str:
    p = path.lower()
    if "redis" in p or "hit" in p:
        return "redis"
    if "mongo" in p:
        return "mongo"
    if "neo4j" in p:
        return "neo4j"
    return "elastic"


def plot_redis_vs_es() -> None:
    rows = load_csv("redis_vs_es.csv")
    if not rows:
        return skip("redis_vs_es", "немає redis_vs_es.csv")
    rows = [r for r in rows if r.get("layer") in ("client", "direct") and f(r["p50_ms"])]
    order = sorted(rows, key=lambda r: f(r["p50_ms"]))
    fig, ax = plt.subplots(figsize=(7.6, 0.55 * len(order) + 1.4))
    ys = list(range(len(order)))
    for y, r in zip(ys, order):
        db = path_db(r["path"])
        api = r["layer"] == "client"
        ax.barh(y, f(r["p50_ms"]), 0.6, color=DB_COLOR[db], hatch="///" if api else None,
                edgecolor="white", lw=0.5)
        p95 = f(r["p95_ms"])
        if p95:
            ax.plot([f(r["p50_ms"]), p95], [y, y], color=INK, lw=1)
            ax.plot(p95, y, marker="|", color=INK, ms=10, mew=1.5)
        ax.text((p95 or f(r["p50_ms"])) * 1.12, y, f"p50 {f(r['p50_ms']):.2f} · p95 {p95:.2f} мс",
                va="center", fontsize=7.8, color=INK)
    ax.set_yticks(ys)
    ax.set_yticklabels([r["path"] if r["layer"] == "client" else "напряму: " + r["path"] for r in order],
                       fontsize=8)
    ax.set_xscale("log")
    xmax = max(f(r["p95_ms"]) or f(r["p50_ms"]) for r in order)
    ax.set_xlim(min(f(r["p50_ms"]) for r in order) * 0.5, xmax * 8)
    ax.set_xlabel("латентність одного запиту, мс (лог. шкала); стовпець = p50, риска = p95")
    ax.grid(axis="y", visible=False)
    title(ax, "Той самий пошук: Redis-кеш vs Elasticsearch vs MongoDB")
    handles = [Patch(color=DB_COLOR[d], label=DB_NAME[d]) for d in ("redis", "elastic", "mongo")
               if any(path_db(r["path"]) == d for r in order)]
    handles.append(Patch(facecolor="white", edgecolor=INK2, hatch="///", label="через API (HTTP + бекенд)"))
    ax.legend(handles=handles, fontsize=7.5, loc="lower right")
    fig.tight_layout()
    save(fig, "redis_vs_es")


def plot_cache_refresh() -> None:
    files = sorted(glob.glob(str(P.data / f"{P.prefix}cache_refresh_*.csv")))
    if not files:
        return skip("cache_refresh", "немає cache_refresh_*.csv")
    for fp in files:
        speed = Path(fp).stem.split("_")[-1]
        rows = C.read_csv(Path(fp))
        t = [f(r["t_sec"]) for r in rows]
        fig, axes = plt.subplots(3, 1, figsize=(10, 6.2), sharex=True, gridspec_kw={"height_ratios": [2, 1.2, 1]})
        wt = [f(r["t_sec"]) for r in rows if r["phase"] == "writing"]
        for ax in axes:
            if wt:
                shade(ax, min(wt), max(wt) + 1, DB_COLOR["mongo"], None, 0.10)
        ax = axes[0]
        for src, db, lab in (("redis", "redis", "HIT — з Redis"), ("elastic", "elastic", "MISS — з Elasticsearch"),
                             ("mongo-fallback", "mongo", "fallback — з MongoDB")):
            pts = [(f(r["t_sec"]), f(r["latency_ms"])) for r in rows if r["source"] == src]
            if pts:
                ax.scatter(*zip(*pts), color=DB_COLOR[db], marker=DB_MARK[db], s=30, label=lab, zorder=3,
                           edgecolor="white", lw=0.6)
        ax.set_yscale("log")
        ax.set_ylabel("латентність, мс")
        ax.legend(fontsize=7.5, loc="upper left", bbox_to_anchor=(1.01, 1.0))
        ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:g}"))
        ax.yaxis.set_minor_formatter(matplotlib.ticker.NullFormatter())
        title(ax, f"Оновлення кешу під час запису ({speed} записів/с)",
              "зелене тло — генератор працює; кожна точка — той самий запит раз на секунду")
        axes[1].step(t, [f(r["total"]) for r in rows], where="post", color=INK, lw=1.8)
        axes[1].set_ylabel("знайдено\n(total)")
        axes[2].step(t, [f(r["cache_epoch"]) for r in rows], where="post", color=DB_COLOR["redis"], lw=1.8)
        axes[2].set_ylabel("епоха кешу")
        axes[2].set_xlabel("час, с")
        fig.tight_layout()
        save(fig, "cache_refresh" if speed == "500" else f"cache_refresh_{speed}")


# --------------------------------------------------------------------------- #
# 8. Відмова вузла
# --------------------------------------------------------------------------- #

def plot_failover() -> None:
    files = sorted(glob.glob(str(P.data / f"{P.prefix}failover_*.json")))
    if not files:
        return skip("failover_*", "немає failover_*.json")
    for fp in files:
        scen = Path(fp).stem[len(P.prefix) + len("failover_"):]
        js = json.load(open(fp, encoding="utf-8"))
        rows = load_csv(f"failover_{scen}.csv") or []
        if not rows:
            continue
        probes = load_csv(f"failover_{scen}_probes.csv") or []
        comp = not scen.startswith("mongo")
        t = [f(r["t_sec"]) for r in rows]
        fig, axes = plt.subplots(3, 1, figsize=(10.5, 7.2), sharex=True, gridspec_kw={"height_ratios": [1.4, 1.2, 1]})
        tf, tr, th = js.get("t_fault"), js.get("t_restore"), js.get("t_healthy")
        for ax in axes:
            shade(ax, tf, tr, SLO_COLOR, None, 0.12)
            shade(ax, tr, th, "#f2a600", None, 0.12)
        # (1) запис
        ax = axes[0]
        for db in ("mongo", "elastic", "neo4j"):
            ax.plot(t, [f(r.get(f"{db}_rps")) for r in rows], color=DB_COLOR[db], ls=DB_LS[db], lw=1.6,
                    label=DB_NAME[db])
        ax.set_ylabel("запис, записів/с")
        ax.set_ylim(bottom=0)
        ax.legend(fontsize=7.5, loc="upper left", bbox_to_anchor=(1.01, 1.0))
        what = ", ".join(js.get("containers", []))
        verdict = js.get("verdict")
        title(ax, f"Відмова: {what} ({'kill' if js.get('hard') else 'stop'}) — {verdict}",
              f"червоне тло — контейнер вимкнено ({js.get('outage_s')} с); жовте — повернення до "
              f"здорового стану ({js.get('catch_up_s')} с); записано {js.get('loaded_delta')}, "
              f"втрачено {js.get('lost')}")
        # (2) читання: зонди
        ax = axes[1]
        okp = [(f(p["t_sec"]), f(p["latency_ms"])) for p in probes if 200 <= int(p["status"] or 0) < 400]
        bad = [(f(p["t_sec"]), f(p["latency_ms"])) for p in probes if not (200 <= int(p["status"] or 0) < 400)]
        if okp:
            ax.scatter(*zip(*okp), s=7, color=CAT[0], alpha=0.55, label="відповідь зонда (2xx)", lw=0)
        ax.plot(t, [f(r.get("probe_p95_ms")) for r in rows], color=INK, lw=1.4, label="p95 за секунду")
        if bad:
            ax.scatter(*zip(*bad), s=26, color=SLO_COLOR, marker="x", label=f"помилка ({len(bad)})", zorder=4)
        ax.axhline(100, color=SLO_COLOR, ls="--", lw=1)
        ax.set_yscale("log")
        ax.set_ylabel("читання, мс")
        ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"{v:g}"))
        ax.legend(fontsize=7.5, loc="upper left", bbox_to_anchor=(1.01, 1.0))
        # (3) primaries / outbox
        ax = axes[2]
        if comp:
            for db in ("elastic", "neo4j"):
                ax.plot(t, [f(r.get(f"outbox_{db}")) for r in rows], color=DB_COLOR[db], ls=DB_LS[db], lw=1.6,
                        label=f"outbox {DB_NAME[db]}")
            ax.set_ylabel("черга, записів")
            ax.legend(fontsize=7.5, loc="upper left", bbox_to_anchor=(1.01, 1.0))
        else:
            rs_names = []
            for r in rows:
                pr = json.loads(r["primaries"]) if r.get("primaries") else {}
                for k in pr:
                    if k not in rs_names:
                        rs_names.append(k)
            rs_names.sort()
            node_col = {"a": CAT[0], "b": CAT[1], "c": CAT[2], "d": CAT[6]}
            node_mark = {"a": "o", "b": "s", "c": "^", "d": "D"}
            seen = set()
            for yi, rs in enumerate(rs_names):
                for r in rows:
                    pr = json.loads(r["primaries"]) if r.get("primaries") else {}
                    host = pr.get(rs)
                    tt = f(r["t_sec"])
                    if host:
                        node = host.split(":")[0][-1]
                        lab = f"mongo-node-{node}" if node not in seen else None
                        seen.add(node)
                        ax.scatter(tt, yi, color=node_col.get(node, GREY), marker=node_mark.get(node, "o"), s=16,
                                   label=lab, lw=0)
                    else:
                        lab = "немає PRIMARY" if "none" not in seen else None
                        seen.add("none")
                        ax.scatter(tt, yi, color=SLO_COLOR, marker="x", s=18, label=lab)
                fo = (js.get("failover") or {}).get(rs) or {}
                if fo.get("failover_s") is not None:
                    ax.annotate(f"нов. PRIMARY за {fo['failover_s']} с", (tf + fo["failover_s"], yi + 0.25),
                                fontsize=7, color=INK)
            ax.set_yticks(range(len(rs_names)))
            ax.set_yticklabels(rs_names, fontsize=8)
            ax.set_ylim(-0.6, len(rs_names) - 0.1)
            ax.set_ylabel("PRIMARY")
            ax.grid(axis="y", visible=False)
            hs, ls = ax.get_legend_handles_labels()
            order = sorted(range(len(ls)), key=lambda i: ls[i])
            ax.legend([hs[i] for i in order], [ls[i] for i in order], fontsize=7.5, loc="upper left", bbox_to_anchor=(1.01, 1.0))
        ax.set_xlabel("час, с")
        fig.tight_layout()
        save(fig, f"failover_{scen}")


# --------------------------------------------------------------------------- #
# 9-10. Воронка пропускної здатності, теоретичний vs практичний максимум
# --------------------------------------------------------------------------- #

ESTIMATES = {"gen": 2000, "write": 3000, "es": 500, "api": 400, "redis": 30000}


def funnel_values() -> list[dict]:
    tp = {r["path"]: r for r in (load_csv("redis_vs_es_throughput.csv") or [])}
    ws = load_json("write_sweep.json") or {}
    sc = load_csv("shard_compare.csv") or []
    modes = read_modes()

    def tpv(*names):
        for n in names:
            if n in tp and f(tp[n]["practical_ops_s"]):
                return f(tp[n]["practical_ops_s"]), f"redis_vs_es_throughput: {n}"
        return None, None

    out = []
    v = ws.get("max_actual_rps")
    out.append({"key": "gen", "label": "Генератор → запис в усі БД\n(Mongo + ES + Neo4j)",
                "value": v, "src": "write_sweep.json: max actual" if v else None, "db": None})
    v = max((f(r["sharded_mean"]) or 0 for r in sc), default=0) or None
    out.append({"key": "write", "label": "Запис у розподілену БД\n(MongoDB, 3 шарди, bulk)", "value": v,
                "src": "shard_compare.csv: sharded_mean (max)" if v else None, "db": "mongo"})
    v, s = tpv("ES _search (різні)", "API /search MISS → ES")
    if v is None:
        cold = [js for tag, _, js in modes if tag.endswith("_cold")]
        if cold and cold[0].get("max_rps_within_slo"):
            v, s = float(cold[0]["max_rps_within_slo"]), "loadtest cold: max RPS у SLO"
    out.append({"key": "es", "label": "Пошук в Elasticsearch\nбез кешу", "value": v, "src": s, "db": "elastic"})
    v, s = None, None
    for tag, rows, js in modes:
        if tag == "read":
            okr = [f(r["achieved_rps"]) for r in rows if r["kind"] == "all" and f(r["p95"]) is not None
                   and f(r["p95"]) <= 100 and (f(r["error_rate"]) or 0) <= 0.01]
            if okr:
                v, s = max(okr), "loadtest_read_read: max achieved RPS з p95 ≤ 100 мс"
    if v is None:
        v, s = tpv("API /search HIT → Redis")
    out.append({"key": "api", "label": "Backend API\n(змішані запити, 20 % повторів)", "value": v, "src": s,
                "db": None})
    v, s = tpv("redis GET")
    out.append({"key": "redis", "label": "Читання з кешу Redis", "value": v, "src": s, "db": "redis"})
    for o in out:
        if o["value"] is None:
            o["value"], o["src"], o["estimate"] = float(ESTIMATES[o["key"]]), "ОЦІНКА (немає вимірів)", True
        else:
            o["estimate"] = False
    return out


def plot_funnel() -> None:
    vals = funnel_values()
    if all(v["estimate"] for v in vals):
        return skip("funnel", "жодного виміру")
    fig, ax = plt.subplots(figsize=(8.6, 4.4))
    ys = list(range(len(vals)))[::-1]
    measured = [v for v in vals if not v["estimate"]]
    neck = min(measured, key=lambda v: v["value"]) if measured else None
    for y, v in zip(ys, vals):
        if v is neck:
            ax.text(v["value"] * 1.08, y - 0.42, "вузьке місце", va="center", fontsize=7.5, color=SLO_COLOR)
        col = DB_COLOR.get(v["db"], "#555555") if v["db"] else "#555555"
        ax.barh(y, v["value"], 0.62, color=col, alpha=0.35 if v["estimate"] else 1.0,
                hatch="xx" if v["estimate"] else None, edgecolor="white", lw=0.5)
        ax.text(v["value"] * 1.08, y, f"{v['value']:,.0f} оп/с".replace(",", " ") +
                ("  (оцінка)" if v["estimate"] else ""), va="center", fontsize=8.5, color=INK,
                fontweight="bold" if not v["estimate"] else "normal")
    ax.set_yticks(ys)
    ax.set_yticklabels([v["label"] for v in vals], fontsize=8.5)
    ax.set_xscale("log")
    ax.set_xlim(min(v["value"] for v in vals) * 0.5, max(v["value"] for v in vals) * 12)
    ax.set_xlabel("пропускна здатність, операцій/с (лог. шкала)")
    ax.grid(axis="y", visible=False)
    title(ax, "Воронка пропускної здатності: від найвужчого до найширшого",
          "заштриховано/бліде — оцінка, а не вимір" if any(v["estimate"] for v in vals) else None)
    fig.tight_layout()
    save(fig, "funnel")
    print("\nВоронка (джерела значень):")
    for v in vals:
        print(f"  {v['label'].replace(chr(10), ' '):55s} {v['value']:>10.0f}  ← {v['src']}")
    est = [v["label"].replace("\n", " ") for v in vals if v["estimate"]]
    if est:
        print(f"  УВАГА: оцінки (не виміри): {est}")


def plot_search_max() -> None:
    rows = load_csv("redis_vs_es_throughput.csv")
    if not rows:
        return skip("search_max", "немає redis_vs_es_throughput.csv")
    rows = [r for r in rows if f(r["practical_ops_s"])]
    fig, ax = plt.subplots(figsize=(8, 0.75 * len(rows) + 1.5))
    ys = list(range(len(rows)))[::-1]
    h = 0.36
    for y, r in zip(ys, rows):
        db = path_db(r["path"])
        th, pr = f(r["theoretical_ops_s"]), f(r["practical_ops_s"])
        if th:
            ax.barh(y + h / 2, th, h, color="white", edgecolor=DB_COLOR[db], hatch="///", lw=1)
            ax.text(th * 1.08, y + h / 2, f"теор. {th:,.0f}".replace(",", " "), va="center", fontsize=7.5,
                    color=INK2)
        ax.barh(y - h / 2, pr, h, color=DB_COLOR[db])
        ax.text(pr * 1.08, y - h / 2, f"факт {pr:,.0f}".replace(",", " ") +
                (f" ({f(r['efficiency']):.0%})" if f(r.get("efficiency")) else ""), va="center", fontsize=7.5,
                color=INK, fontweight="bold")
    ax.set_yticks(ys)
    ax.set_yticklabels([r["path"] for r in rows], fontsize=8.5)
    ax.set_xscale("log")
    lo = min(f(r["practical_ops_s"]) for r in rows)
    hi = max(f(r["theoretical_ops_s"]) or f(r["practical_ops_s"]) for r in rows)
    ax.set_xlim(lo * 0.4, hi * 3)
    ax.set_xlabel("операцій/с (лог. шкала)")
    ax.grid(axis="y", visible=False)
    conc = rows[0].get("concurrency")
    title(ax, "Максимальна швидкість пошуку: теоретична vs практична",
          f"теор. = {conc} клієнтів × 1000 / p50 одиночного запиту; факт = виміряно при {conc} паралельних клієнтах")
    ax.legend(handles=[Patch(facecolor="white", edgecolor=INK2, hatch="///", label="теоретична"),
                       Patch(color=INK2, label="практична")], fontsize=7.5, loc="lower right")
    fig.tight_layout()
    save(fig, "search_max")


def plot_shard_queue() -> None:
    """Шарда недоступна: швидкість запису кожної шарди і черга недоступної (shard_queue_test.py)."""
    rows, js = load_csv("shard_queue.csv"), load_json("shard_queue.json")
    if not rows or not js:
        return skip("shard_queue", "немає shard_queue.csv — запустіть shard_queue_test.py")
    v = js["shard"]
    t = [f(r["t"]) for r in rows]
    fig, (ax, ax2) = plt.subplots(2, 1, figsize=(10.5, 5.8), sharex=True, gridspec_kw={"height_ratios": [1.6, 1]})
    colors = {"shard1": "#257de0", "shard2": "#2e9e6a", "shard3": "#e07b25"}
    for k, c in colors.items():
        ax.plot(t, [f(r[f"{k}_rps"]) for r in rows], color=c, lw=1.8, label=f"{k}RS")
    ax.plot(t, [f(r["total_rps"]) for r in rows], color=INK2, lw=1, ls="--", label="усього")
    ev = js["events"]
    for a in (ax, ax2):
        shade(a, ev.get("down"), ev.get("up"), SLO_COLOR, alpha=0.08)
    ax.text(ev["down"] + 0.5, ax.get_ylim()[1] * 0.92, f"{v}RS недоступна (усі 3 репліки)", color=SLO_COLOR, fontsize=8)
    ax.set_ylabel("записано, док/с")
    ax.legend(loc="center right", fontsize=8)
    title(ax, f"Відключення {v}RS під записом {js['speed']} док/с",
          f"інші шарди: до {js['rps_before']['shard1']:.0f} і {js['rps_before']['shard2']:.0f} док/с, під час "
          f"{js['rps_during']['shard1']:.0f} і {js['rps_during']['shard2']:.0f} док/с; черга до "
          f"{js['queue_max']:,} док., дозапис за {js['drain_s']} с; Mongo = ES = Neo4j".replace(",", " "))
    ax2.fill_between(t, [f(r[f"{v}_queue"]) for r in rows], color=colors[v], alpha=0.35, lw=0)
    ax2.plot(t, [f(r[f"{v}_queue"]) for r in rows], color=colors[v], lw=1.5, label=f"черга {v}RS (Redis)")
    ax2.set_ylabel("у черзі, док.")
    ax2.set_xlabel("час, с")
    ax2.legend(loc="upper left", fontsize=8)
    save(fig, "shard_queue")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", default=str(C.DATA_DIR))
    ap.add_argument("--fig-dir", default=str(C.FIG_DIR))
    ap.add_argument("--prefix", default="", help="префікс файлів даних (напр. mock_)")
    a = ap.parse_args()
    P.data, P.figs, P.prefix = Path(a.data_dir), Path(a.fig_dir), a.prefix
    P.figs.mkdir(parents=True, exist_ok=True)
    modes = read_modes()
    for fn in (lambda: plot_read_latency(modes), lambda: plot_read_rps(modes), lambda: plot_read_kinds(modes),
               plot_write_sweep, plot_write_longrun, plot_shard_compare, plot_redis_vs_es, plot_cache_refresh,
               plot_failover, plot_funnel, plot_search_max, plot_shard_queue):
        try:
            fn()
        except Exception as e:  # noqa: BLE001 — один зламаний графік не має зупиняти решту
            import traceback
            traceback.print_exc()
            SKIPPED.append(f"{getattr(fn, '__name__', 'plot')}: ПОМИЛКА {e}")
    print("\nСтворено:")
    for m in MADE:
        print("  ", m)
    if SKIPPED:
        print("Пропущено:")
        for s in SKIPPED:
            print("  ", s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
