#!/usr/bin/env bash
# =============================================================================
# Контейнер mongo-init (restart: "no"): ідемпотентна ініціалізація кластера.
# Уся логіка — у init-cluster.js; тут лише запуск та фінальний sh.status().
# Повторний запуск вручну:  docker compose run --rm mongo-init
# =============================================================================
set -euo pipefail

echo "=== [mongo-init] ініціалізація кластера MongoDB (4 сервери, 3 шарди × 3 репліки) ==="
mongosh --nodb --quiet /scripts/init-cluster.js

MONGOS_FIRST="${MONGOS_HOSTS:-mongos-1:27017}"
MONGOS_FIRST="${MONGOS_FIRST%%,*}"
echo "=== [mongo-init] sh.status() через ${MONGOS_FIRST} ==="
mongosh "mongodb://${MONGOS_FIRST}" --quiet --eval 'sh.status()'
echo "=== [mongo-init] готово ==="
