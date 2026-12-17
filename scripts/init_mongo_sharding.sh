#!/bin/bash
# Повторна (ручна) ініціалізація MongoDB-кластера.
#
# Зазвичай не потрібна: контейнер mongo-init запускається автоматично при
# `docker compose up` (бекенд стартує лише після його успішного завершення).
# Ініціалізація ідемпотентна (docker/mongo/init-cluster.js): вже виконані кроки
# (rs.initiate, addShard, shardCollection, індекси) пропускаються.
#
# Використання: bash scripts/init_mongo_sharding.sh
set -euo pipefail

cd "$(dirname "$0")/.."
DOCKER="${DOCKER:-docker}"

echo "=== Повторний запуск mongo-init ==="
$DOCKER compose run --rm mongo-init
