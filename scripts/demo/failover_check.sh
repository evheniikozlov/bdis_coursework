#!/usr/bin/env bash
# =============================================================================
# failover_check.sh — "нічого не втрачено": вимкнути сервер під час завантаження.
#
# Використання:
#   scripts/demo/failover_check.sh [server=b] [down_sec=20] [speed=500]
#
# Передумови: стек запущений (make up), бекенд на http://localhost:8000.
# Сценарій:
#   1. скидає дані (POST /api/generator/reset), ставить швидкість і стартує генератор;
#   2. через 10 с вимикає сервер mongo-node-<server> (docker stop);
#   3. тримає його вимкненим down_sec секунд (генератор продовжує писати);
#   4. повертає сервер (restore_server.sh) і чекає, поки генератор завершить файл
#      (або 120 с без нових записів), потім ще кілька секунд на догін;
#   5. порівнює ТОЧНУ кількість документів у MongoDB (countDocuments через mongos)
#      з total_loaded генератора => PASS / FAIL.
# Повний бенчмарк (Python) пише інший учасник; тут — проста перевірка.
# =============================================================================
set -euo pipefail

SERVER="${1:-b}"
DOWN_SEC="${2:-20}"
SPEED="${3:-500}"
API="${API:-http://localhost:8000/api}"
DOCKER="${DOCKER:-docker}"
DIR="$(cd "$(dirname "$0")" && pwd)"

exact_count() {
    $DOCKER exec bdis_mongos_1 mongosh --quiet --eval \
        'db.getSiblingDB("podcasts").episodes.countDocuments({})' 2>/dev/null | tail -1
}
gen_field() {  # gen_field <python-вираз над d>
    curl -fsS "$API/generator/status" | python3 -c "import json,sys; d=json.load(sys.stdin); print($1)"
}

echo "=== Failover check: сервер=${SERVER}, вимкнений ${DOWN_SEC} с, швидкість ${SPEED} rec/s ==="
curl -fsS "$API/health" >/dev/null || { echo "Бекенд недоступний на $API" >&2; exit 1; }

echo ">>> 1. Скидаю дані та запускаю генератор"
curl -fsS -X POST "$API/generator/reset" >/dev/null
curl -fsS -X POST "$API/generator/speed" -H 'Content-Type: application/json' -d "{\"speed\": ${SPEED}}" >/dev/null
curl -fsS -X POST "$API/generator/start" >/dev/null
sleep 10
echo "    до збою: у MongoDB $(exact_count) документів"

echo ">>> 2. Вимикаю сервер mongo-node-${SERVER}"
"$DIR/kill_server.sh" "$SERVER" | sed 's/^/    /'
sleep "$DOWN_SEC"
echo "    під час збою: у MongoDB $(exact_count) документів, генератор: $(gen_field 'd.get("total_loaded")')"

echo ">>> 3. Повертаю сервер"
"$DIR/restore_server.sh" "$SERVER" | sed 's/^/    /'

echo ">>> 4. Чекаю завершення генератора (зупинка, якщо 120 с без прогресу)"
last=-1; still=0
while [[ "$(gen_field 'd.get("running")')" == "True" ]]; do
    cur=$(gen_field 'd.get("total_loaded")')
    if [[ "$cur" == "$last" ]]; then still=$((still + 5)); else still=0; last="$cur"; fi
    if (( still >= 120 )); then
        echo "    немає прогресу 120 с — зупиняю генератор"
        curl -fsS -X POST "$API/generator/stop" >/dev/null
        break
    fi
    echo "    генератор: total_loaded=${cur}"
    sleep 5
done
sleep 5

loaded=$(gen_field 'd.get("total_loaded")')
mongo=$(exact_count)
echo ">>> 5. Генератор записав: ${loaded};  у MongoDB (точно): ${mongo}"
if [[ "$loaded" == "$mongo" ]]; then
    echo "PASS: жоден документ не втрачено під час відмови сервера mongo-node-${SERVER}"
else
    echo "FAIL: розбіжність $((loaded - mongo)) документів"
    exit 1
fi
