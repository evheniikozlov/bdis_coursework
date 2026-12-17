#!/usr/bin/env bash
# Запускає всі бенчмарки по черзі й будує графіки.
#
#   scripts/bench/run_all.sh                 # повний прогін (~60 хв)
#   scripts/bench/run_all.sh --quick         # швидка перевірка (~12 хв), короткі кроки
#   scripts/bench/run_all.sh --no-failover   # без зупинки контейнерів
#   scripts/bench/run_all.sh --only "read write"   # лише вибрані групи:
#        shard | write | read | cache | longrun | failover | plot
#   BASE=http://localhost:8000/api scripts/bench/run_all.sh
#   (dev) OUT_DIR=report/data/mock PREFIX=mock_ FAILOVER_EXTRA="--no-docker --fault-hook /__mock/fault --count-source api" \
#         BASE=http://localhost:8200/api scripts/bench/run_all.sh --quick     # прогін на dev_mock.py
#
# Кожен скрипт пише CSV/JSON у report/data/, лог — у report/data/bench_logs/<name>.log.
# Помилка одного скрипта не зупиняє решту (підсумок — наприкінці).
set -u

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PY="$ROOT/.venv/bin/python"
B="$ROOT/scripts/bench"
BASE="${BASE:-http://localhost:8000/api}"
OUT_DIR="${OUT_DIR:-}"
PREFIX="${PREFIX:-}"
FAILOVER_EXTRA="${FAILOVER_EXTRA:-}"
LOGS="$ROOT/${OUT_DIR:-report/data}/bench_logs"
[[ "$OUT_DIR" == /* ]] && LOGS="$OUT_DIR/bench_logs"
QUICK=""
FAILOVER=1
ONLY="shard write read cache longrun failover plot"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --quick) QUICK="--quick" ;;
    --no-failover) FAILOVER=0 ;;
    --only) ONLY="$2"; shift ;;
    --base) BASE="$2"; shift ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "невідомий аргумент: $1"; exit 2 ;;
  esac
  shift
done

mkdir -p "$LOGS"
declare -a RESULTS=()
want() { [[ " $ONLY " == *" $1 "* ]]; }

run() {  # run <name> <script> [args...]
  local name="$1"; shift
  local t0=$SECONDS
  echo
  echo "=================== $name ==================="
  # Попередній етап міг перевантажити бекенд (сходинки до 800 RPS) — чекаємо, доки він розбере
  # чергу і /health відповідатиме швидко (до 60 с), інакше наступний етап падає на перевірці API.
  if [[ "$name" != plot ]]; then
    for _ in $(seq 1 30); do curl -sf -m 2 "$BASE/health" >/dev/null && break; sleep 2; done
  fi
  local extra=()
  if [[ -n "$OUT_DIR" && "$name" != plot ]]; then extra=(--out-dir "$OUT_DIR" --prefix "$PREFIX"); fi
  if [[ -n "$OUT_DIR" && "$name" == plot ]]; then extra=(--data-dir "$OUT_DIR" --fig-dir "$OUT_DIR" --prefix "$PREFIX"); fi
  "$PY" "$@" "${extra[@]}" 2>&1 | tee "$LOGS/$name.log"
  local rc=${PIPESTATUS[0]}
  RESULTS+=("$(printf '%-28s rc=%s  %4ss' "$name" "$rc" "$((SECONDS - t0))")")
}

if ! curl -sf "$BASE/health" >/dev/null; then
  echo "API недоступне: $BASE/health — запустіть стек або передайте --base"; exit 2
fi
echo "BASE=$BASE  QUICK=${QUICK:-ні}  групи: $ONLY  failover: $FAILOVER"
T_ALL=$SECONDS

# 1. Запис в 1 шард vs 3 шарди (≈3–6 хв; --quick ≈1 хв)
want shard && run shard_compare "$B/shard_compare.py" --base "$BASE" $QUICK

# 2. Розгортка швидкості генератора 10…5000 (≈4 хв; --quick ≈1 хв)
want write && run write_sweep "$B/write_sweep.py" --base "$BASE" $QUICK

# 3. Навантаження на читання (кожен ≈2–3 хв; --quick ≈30 с)
if want read; then
  run read_mixed        "$B/loadtest_read.py" --base "$BASE" --mode read --stop-generator $QUICK
  run read_cold         "$B/loadtest_read.py" --base "$BASE" --mode read --cache cold $QUICK
  run read_warm         "$B/loadtest_read.py" --base "$BASE" --mode read --cache warm $QUICK
  run read_write_500    "$B/loadtest_read.py" --base "$BASE" --mode read-during-write --write-speed 500 $QUICK
  run read_write_2000   "$B/loadtest_read.py" --base "$BASE" --mode read-during-write --write-speed 2000 $QUICK
fi

# 4. Redis vs ES vs Mongo + оновлення кешу при 500/с (≈2 хв)
want cache && run redis_vs_es "$B/redis_vs_es.py" --base "$BASE" $QUICK

# 5. Довгий запис 10 хв @2000 + пауза 60 с + перезапуск 120 с (≈14 хв; --quick ≈1.5 хв)
want longrun && run write_longrun "$B/write_sweep.py" --base "$BASE" --duration-test 600 --speed 2000 $QUICK

# 6. Відмови (кожна ≈2–4 хв). Потрібен docker (через sg docker).
if want failover && [[ $FAILOVER == 1 ]]; then
  run failover_mongo_b       "$B/failover_test.py" --base "$BASE" --node b $QUICK $FAILOVER_EXTRA
  run failover_mongo_b_hard  "$B/failover_test.py" --base "$BASE" --node b --hard $QUICK $FAILOVER_EXTRA
  run failover_mongo_bc_hard "$B/failover_test.py" --base "$BASE" --two --hard $QUICK $FAILOVER_EXTRA
  run failover_elastic       "$B/failover_test.py" --base "$BASE" --component elastic --auto-resync $QUICK $FAILOVER_EXTRA
  run failover_neo4j         "$B/failover_test.py" --base "$BASE" --component neo4j --auto-resync $QUICK $FAILOVER_EXTRA
  run failover_redis         "$B/failover_test.py" --base "$BASE" --component redis $QUICK $FAILOVER_EXTRA
fi

# 7. Графіки
want plot && run plot "$B/plot.py"

echo
echo "=================== ПІДСУМОК ($(( (SECONDS - T_ALL) / 60 )) хв) ==================="
printf '%s\n' "${RESULTS[@]}"
echo
echo "Дані:     ${OUT_DIR:-$ROOT/report/data}/   (CSV/JSON)"
echo "Графіки:  ${OUT_DIR:-$ROOT/report/figures}/bench_*.png"
echo "Логи:     $LOGS/"
