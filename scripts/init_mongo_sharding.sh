#!/bin/bash
# Ініціалізація MongoDB sharded кластеру.
# Запускати після docker compose up -d коли всі контейнери запущені.

set -e

echo "=== Waiting for MongoDB nodes to be ready ==="
sleep 10

echo "=== Initializing Config Server Replica Set ==="
docker exec bdis_mongo_configsvr mongosh --port 27019 --eval '
rs.initiate({
  _id: "configRS",
  configsvr: true,
  members: [{ _id: 0, host: "mongo-configsvr:27019" }]
})
'
sleep 3

echo "=== Initializing Shard 1 Replica Set ==="
docker exec bdis_mongo_shard1 mongosh --port 27018 --eval '
rs.initiate({
  _id: "shard1RS",
  members: [{ _id: 0, host: "mongo-shard1:27018" }]
})
'

echo "=== Initializing Shard 2 Replica Set ==="
docker exec bdis_mongo_shard2 mongosh --port 27018 --eval '
rs.initiate({
  _id: "shard2RS",
  members: [{ _id: 0, host: "mongo-shard2:27018" }]
})
'

echo "=== Initializing Shard 3 Replica Set ==="
docker exec bdis_mongo_shard3 mongosh --port 27018 --eval '
rs.initiate({
  _id: "shard3RS",
  members: [{ _id: 0, host: "mongo-shard3:27018" }]
})
'

sleep 5

echo "=== Adding Shards to Mongos ==="
docker exec bdis_mongos mongosh --port 27017 --eval '
sh.addShard("shard1RS/mongo-shard1:27018");
sh.addShard("shard2RS/mongo-shard2:27018");
sh.addShard("shard3RS/mongo-shard3:27018");
'

sleep 3

echo "=== Enabling Sharding on Database ==="
docker exec bdis_mongos mongosh --port 27017 --eval '
sh.enableSharding("podcasts");
sh.shardCollection("podcasts.episodes", { show_id: "hashed" });
'

echo "=== Sharding Setup Complete ==="
docker exec bdis_mongos mongosh --port 27017 --eval 'sh.status()'
