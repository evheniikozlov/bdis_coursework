#!/usr/bin/env bash
# =============================================================================
# kill_server.sh — імітація втрати живлення "сервера" MongoDB.
#
# Використання:
#   scripts/demo/kill_server.sh <a|b|c|d>          # docker stop (коректна зупинка mongod)
#   scripts/demo/kill_server.sh <a|b|c|d> --hard   # docker kill (SIGKILL, як висмикнути кабель)
#
# Кожен сервер mongo-node-X містить кілька членів replica set-ів, тож падають
# УСІ вони одночасно. Кожен RS має 3 члени на 3 різних серверах => після втрати
# одного сервера лишається більшість 2/3 і кластер повністю доступний для запису.
#
# Відновлення: scripts/demo/restore_server.sh <x>
# =============================================================================
set -euo pipefail

DOCKER="${DOCKER:-docker}"
NODE="${1:-}"
MODE="${2:-}"

if [[ ! "$NODE" =~ ^[abcd]$ ]]; then
    echo "Використання: $0 <a|b|c|d> [--hard]" >&2
    exit 2
fi

CONTAINER="bdis_mongo_node_${NODE}"
declare -A ROLES=(
    [a]="shard1RS:27101 shard2RS:27102 shard3RS:27103"
    [b]="shard1RS:27101(P) shard2RS:27102 configRS:27019"
    [c]="shard2RS:27102(P) shard3RS:27103 configRS:27019"
    [d]="shard1RS:27101 shard3RS:27103(P) configRS:27019"
)

echo "=== Сервер mongo-node-${NODE} (${CONTAINER}) ==="
echo "    члени replica set-ів: ${ROLES[$NODE]}   (P — бажаний PRIMARY)"

now_ms() { echo $(( $(date +%s%N) / 1000000 )); }
t0=$(now_ms)
if [[ "$MODE" == "--hard" ]]; then
    echo ">>> docker kill (SIGKILL) — миттєва втрата живлення, без коректного завершення"
    $DOCKER kill "$CONTAINER" >/dev/null
else
    echo ">>> docker stop — сервер вимикається (mongod коректно завершуються)"
    $DOCKER stop "$CONTAINER" >/dev/null
fi
el=$(( $(now_ms) - t0 ))
printf ">>> Сервер mongo-node-%s зупинено за %d.%d с\n" "$NODE" $((el / 1000)) $((el % 1000 / 100))
echo
echo "Що відбувається далі:"
echo "  * replica set-и, де PRIMARY був на цьому сервері, обирають новий PRIMARY (~2-12 с);"
echo "  * mongos та драйвер (retryWrites) автоматично перемикаються на нового PRIMARY;"
echo "  * стан: scripts/demo/status.sh  |  UI: http://localhost:3000  |  API: /api/cluster/topology"
