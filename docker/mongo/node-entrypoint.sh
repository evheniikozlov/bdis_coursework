#!/usr/bin/env bash
# =============================================================================
# Точка входу контейнера-"сервера" MongoDB (mongo-node-a … mongo-node-d).
#
# Один контейнер імітує один фізичний сервер: у ньому працює КІЛЬКА процесів
# mongod — по одному на кожну роль (член replica set шарди або config-сервера).
# Зупинка контейнера = сервер втратив живлення: усі його члени падають разом.
#
# Ролі задаються змінною середовища:
#   MONGO_ROLES="shard1RS:27101,shard2RS:27102,configRS:27019"
# Роль з іменем configRS запускається з --configsvr, решта — з --shardsvr.
#
# Додатково:
#   MONGO_CACHE_GB  — розмір кешу WiredTiger на один mongod (за замовч. 0.25)
#
# Стиснення zstd (колекції + журнал) замість snappy за замовчуванням: транскрипти
# (~15 КБ кирилиці на документ) стискаються у ~2 рази краще, а система на одному
# ноутбуці впирається саме в обсяг запису на диск (3 репліки × документ + oplog).
#
# Поведінка:
#   * кожен mongod має свій dbpath: /data/db/<rs>  (named volume на сервер);
#   * лог кожного mongod іде в stdout контейнера з префіксом [rs:port];
#   * якщо будь-який mongod завершився — гасимо решту і виходимо з ненульовим
#     кодом (контейнер "помирає" як сервер);
#   * SIGTERM/SIGINT (docker stop) пересилаються всім mongod — коректне
#     завершення без пошкодження даних.
# =============================================================================
set -uo pipefail

: "${MONGO_ROLES:?MONGO_ROLES не задано (напр. shard1RS:27101,configRS:27019)}"
CACHE_GB="${MONGO_CACHE_GB:-0.25}"
NODE="$(hostname)"

pids=()
labels=()

log() { echo "[$NODE] $*"; }

stop_all() {
    local sig="${1:-TERM}"
    for pid in "${pids[@]}"; do
        kill "-$sig" "$pid" 2>/dev/null || true
    done
    for pid in "${pids[@]}"; do
        wait "$pid" 2>/dev/null || true
    done
}

on_signal() {
    log "отримано сигнал зупинки — коректно зупиняю всі mongod (${labels[*]})"
    stop_all TERM
    log "усі mongod зупинені"
    exit 0
}
trap on_signal TERM INT

IFS=',' read -ra roles <<< "$MONGO_ROLES"
for role in "${roles[@]}"; do
    rs="${role%%:*}"
    port="${role##*:}"
    dbpath="/data/db/$rs"
    mkdir -p "$dbpath"
    chown mongodb:mongodb /data/db "$dbpath" 2>/dev/null || true

    if [[ "$rs" == "configRS" ]]; then
        kind="--configsvr"
    else
        kind="--shardsvr"
    fi

    log "старт mongod $kind replSet=$rs port=$port dbpath=$dbpath cache=${CACHE_GB}GB"
    # gosu exec-ає mongod, тож $! — це PID самого mongod (сигнали йдуть напряму)
    # tcmallocAggressiveMemoryDecommit=1: одразу повертати звільнену пам'ять ОС. На одному «сервері»
    # 3 mongod під лімітом 2 ГБ; без цього tcmalloc утримував до ~600 МБ звільненої пам'яті на процес
    # (resident 913 МБ при 383 МБ виділених) і node-a було вбито OOM при 2,2 млн документів.
    gosu mongodb mongod "$kind" \
        --replSet "$rs" \
        --port "$port" \
        --bind_ip_all \
        --dbpath "$dbpath" \
        --wiredTigerCacheSizeGB "$CACHE_GB" \
        --wiredTigerCollectionBlockCompressor zstd \
        --wiredTigerJournalCompressor zstd \
        --quiet \
        --setParameter shutdownTimeoutMillisForSignaledShutdown=5000 \
        --setParameter tcmallocAggressiveMemoryDecommit=1 \
        > >(sed -u "s/^/[$rs:$port] /") 2>&1 &
    pids+=("$!")
    labels+=("$rs:$port")
done

log "запущено ${#pids[@]} mongod: ${labels[*]}"

# Чекаємо, поки будь-який з mongod завершиться (або прийде сигнал -> trap)
wait -n "${pids[@]}"
code=$?

# Сюди потрапляємо лише якщо mongod впав сам (не через docker stop)
log "один із mongod завершився з кодом $code — зупиняю решту, сервер 'падає'"
stop_all TERM
if [[ $code -eq 0 ]]; then
    code=1
fi
exit "$code"
