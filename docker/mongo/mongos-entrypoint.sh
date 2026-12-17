#!/usr/bin/env bash
# =============================================================================
# Обгортка роутера mongos.
# Чекає, поки config replica set (configRS) ініціалізований і має PRIMARY
# (це робить контейнер mongo-init), потім exec-ає mongos.
#
# Змінні:
#   MONGOS_CONFIGDB — рядок --configdb (configRS/host:port,host:port,...)
# =============================================================================
set -euo pipefail

CONFIGDB="${MONGOS_CONFIGDB:-configRS/mongo-node-b:27019,mongo-node-c:27019,mongo-node-d:27019}"
RS_NAME="${CONFIGDB%%/*}"
HOSTS="${CONFIGDB#*/}"
URI="mongodb://${HOSTS}/?replicaSet=${RS_NAME}&serverSelectionTimeoutMS=2000"

echo "[$(hostname)] чекаю PRIMARY у $RS_NAME ($HOSTS)..."
until mongosh --quiet --nodb --eval "
  const c = new Mongo('$URI');
  const h = c.getDB('admin').runCommand({hello: 1});
  if (!h.primary) { throw new Error('немає primary'); }
" >/dev/null 2>&1; do
    sleep 2
done

echo "[$(hostname)] $RS_NAME готовий — стартую mongos"
exec mongos \
    --configdb "$CONFIGDB" \
    --port 27017 \
    --bind_ip_all \
    --setParameter mongosShutdownTimeoutMillisForSignaledShutdown=1000
