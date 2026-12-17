#!/usr/bin/env bash
# =============================================================================
# restore_server.sh — повернути "сервер" MongoDB після kill_server.sh.
#
# Використання:
#   scripts/demo/restore_server.sh <a|b|c|d> [timeout_sec=180]
#
# Запускає контейнер bdis_mongo_node_<x> і чекає, поки ВСІ його члени
# replica set-ів знову стануть SECONDARY/PRIMARY (тобто наздогнали oplog).
# Друкує час до готовності кожного члена (catch-up time).
# Члени з priority 2 (бажані PRIMARY) після наздоганяння забирають роль PRIMARY назад.
# =============================================================================
set -euo pipefail

DOCKER="${DOCKER:-docker}"
NODE="${1:-}"
TIMEOUT="${2:-180}"

if [[ ! "$NODE" =~ ^[abcd]$ ]]; then
    echo "Використання: $0 <a|b|c|d> [timeout_sec]" >&2
    exit 2
fi

CONTAINER="bdis_mongo_node_${NODE}"
HOST="mongo-node-${NODE}"
declare -A PORTS=(
    [a]="27101 27102 27103"
    [b]="27101 27102 27019"
    [c]="27102 27103 27019"
    [d]="27101 27103 27019"
)

echo "=== Відновлення сервера ${HOST} ==="
now_ms() { echo $(( $(date +%s%N) / 1000000 )); }
fmt() { printf "%d.%d" $(($1 / 1000)) $(($1 % 1000 / 100)); }
t0=$(now_ms)
$DOCKER start "$CONTAINER" >/dev/null
echo ">>> контейнер ${CONTAINER} запущено, чекаю на члени: ${PORTS[$NODE]}"

declare -A DONE=()
while true; do
    elapsed=$(( $(now_ms) - t0 ))
    pending=0
    for port in ${PORTS[$NODE]}; do
        [[ -n "${DONE[$port]:-}" ]] && continue
        state=$($DOCKER exec "$CONTAINER" mongosh --quiet --port "$port" --eval \
            'try { const s = rs.status(); s.members.find(m => m.self).stateStr } catch (e) { "STARTING" }' \
            2>/dev/null | tail -1 || true)
        state="${state:-STARTING}"
        if [[ "$state" == "SECONDARY" || "$state" == "PRIMARY" ]]; then
            DONE[$port]="$state"
            printf "    %s:%s -> %-9s за %s с\n" "$HOST" "$port" "$state" "$(fmt "$elapsed")"
        else
            pending=$((pending + 1))
        fi
    done
    if [[ $pending -eq 0 ]]; then
        break
    fi
    if (( elapsed > TIMEOUT * 1000 )); then
        echo "!!! таймаут ${TIMEOUT} с: не всі члени повернулися" >&2
        exit 1
    fi
    sleep 1
done

printf ">>> Сервер %s повністю в строю за %s с (усі члени наздогнали oplog)\n" "$HOST" \
    "$(fmt $(( $(now_ms) - t0 )))"
echo "    Бажані PRIMARY (priority 2) повернуть собі роль протягом кількох секунд."
echo "    Стан: scripts/demo/status.sh"
