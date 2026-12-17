#!/usr/bin/env bash
# Знімки екранів UI для звіту (headless Chrome) → report/figures/ui_*.png
#   report/scripts/screenshots.sh [http://localhost:3000]
# Перед запуском бажано ввімкнути запис і тіньове читання (графіки «живі»):
#   curl -XPOST localhost:8000/api/generator/start; curl -XPOST localhost:8000/api/shadow -d '{"rps":20}' -H 'content-type: application/json'
set -euo pipefail
BASE="${1:-http://localhost:3000}"
OUT="$(cd "$(dirname "$0")/.." && pwd)/figures"
PROFILE="$(mktemp -d)"
trap 'rm -rf "$PROFILE"' EXIT

shot() {  # shot <name> <hash> [wait_ms] [height]
  local name="$1" hash="$2" wait="${3:-6000}" h="${4:-1100}"
  # --virtual-time-budget: Chrome «прокручує» таймери (опитування API раз на 1–5 с) і чекає мережу,
  # тож на знімку вже є дані й графіки. SSE-потік логів ніколи не завершується і може тримати
  # віртуальний час — тому зовнішній timeout як запобіжник.
  timeout 60 google-chrome --headless=new --disable-gpu --hide-scrollbars --no-first-run \
    --user-data-dir="$PROFILE" --window-size=1440,"$h" --virtual-time-budget="$wait" \
    --screenshot="$OUT/ui_$name.png" "$BASE/?theme=light#$hash" >/dev/null 2>&1 || true
  echo "ui_$name.png"
}

shot overview  "overview" 9000 1300
shot cluster   "cluster" 7000 1250
shot search    "search/machine learning model" 6000 1150
shot catalog   "catalog/episode/ep_0000100" 6000 1250
shot person    "catalog/person/p_00006" 6000 1250
shot graph     "graph" 7000 1150
shot analytics "analytics" 9000 1250
shot logs      "logs" 6000 1100
