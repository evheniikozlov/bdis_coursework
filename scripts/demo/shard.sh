#!/usr/bin/env bash
# =============================================================================
# shard.sh — повне відключення / повернення ОДНІЄЇ шарди MongoDB.
#
# Використання:
#   scripts/demo/shard.sh stop  <1|2|3>    # заморозити всі 3 репліки шарди
#   scripts/demo/shard.sh start <1|2|3>    # розморозити (шарда повертається)
#   scripts/demo/shard.sh status
#
# Чому не docker stop: у топології "4 сервери × 3 RS" кожен сервер містить
# членів кількох шард, тож зупинка контейнерів вимкнула б і сусідні шарди.
# Тут ми надсилаємо SIGSTOP саме процесам mongod цієї шарди на всіх трьох
# серверах: для решти кластера (mongos, інші шарди, бекенд) це виглядає як
# повна мережева недоступність шарди — з'єднання висять, відповіді немає,
# PRIMARY немає. Інші шарди й config-сервери працюють як раніше.
# SIGCONT повертає процеси в той самий стан — шарда "повертається з мережі".
# =============================================================================
set -euo pipefail

DOCKER="${DOCKER:-docker}"
ACTION="${1:-status}"
N="${2:-}"

# де живуть члени кожної шарди (див. docker/mongo/init-cluster.js)
declare -A MEMBERS=(
    [1]="a b d"
    [2]="a b c"
    [3]="a c d"
)

signal_shard() {
    local sig="$1" n="$2"
    for node in ${MEMBERS[$n]}; do
        local c="bdis_mongo_node_${node}"
        local pid
        pid=$($DOCKER exec "$c" pgrep -f "^mongod .*--replSet shard${n}RS " || true)
        if [[ -z "$pid" ]]; then
            echo "    ${c}: процес shard${n}RS не знайдено" >&2
            continue
        fi
        local want="T" st=""
        [[ "$sig" == "CONT" ]] && want="S"
        for _ in 1 2 3; do
            $DOCKER exec "$c" kill "-${sig}" "$pid"
            sleep 0.3
            st=$($DOCKER exec "$c" cut -d' ' -f3 "/proc/${pid}/stat" 2>/dev/null || echo "?")
            # T — зупинений; для CONT будь-який стан, крім T
            if [[ "$want" == "T" && "$st" == "T" ]] || [[ "$want" == "S" && "$st" != "T" ]]; then break; fi
        done
        echo "    ${c}: shard${n}RS (pid ${pid}) ← SIG${sig}  (стан процесу: ${st})"
    done
}

state_of() {
    local n="$1" node="$2"
    local c="bdis_mongo_node_${node}"
    local pid st
    pid=$($DOCKER exec "$c" pgrep -f "^mongod .*--replSet shard${n}RS " 2>/dev/null || true)
    [[ -z "$pid" ]] && { echo "нема"; return; }
    st=$($DOCKER exec "$c" sh -c "awk '{print \$3}' /proc/${pid}/stat" 2>/dev/null || echo "?")
    [[ "$st" == "T" ]] && echo "ВИМКНЕНО" || echo "працює"
}

case "$ACTION" in
    stop)
        [[ "$N" =~ ^[123]$ ]] || { echo "Використання: $0 stop <1|2|3>" >&2; exit 2; }
        echo "=== Відключаю шарду shard${N}RS (усі 3 репліки: ${MEMBERS[$N]}) $(date +%T) ==="
        signal_shard STOP "$N"
        echo "Шарда недоступна. Очікувано: дві інші шарди пишуть з тією ж швидкістю,"
        echo "документи для shard${N}RS накопичуються в черзі (UI → Кластер → «Черга запису по шардах»)."
        ;;
    start)
        [[ "$N" =~ ^[123]$ ]] || { echo "Використання: $0 start <1|2|3>" >&2; exit 2; }
        echo "=== Повертаю шарду shard${N}RS $(date +%T) ==="
        signal_shard CONT "$N"
        echo "Шарда знову в мережі. Очікувано: черга shard${N}RS дозаписується на неї й спадає до 0."
        ;;
    status)
        for n in 1 2 3; do
            line="shard${n}RS:"
            for node in ${MEMBERS[$n]}; do
                line+="  node-${node}=$(state_of "$n" "$node")"
            done
            echo "$line"
        done
        ;;
    *)
        echo "Використання: $0 <stop|start|status> [1|2|3]" >&2
        exit 2
        ;;
esac
