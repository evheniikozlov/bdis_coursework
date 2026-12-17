#!/usr/bin/env bash
# =============================================================================
# status.sh — зведення стану кластера MongoDB на один екран.
#
# Використання:
#   scripts/demo/status.sh            # один раз
#   watch -n 2 scripts/demo/status.sh # постійно оновлювати
#
# Показує: для кожного replica set — члени та їхні стани (з погляду першого
# доступного члена), PRIMARY; для кожної шарди — кількість документів
# podcasts.episodes; стан контейнерів-серверів та роутерів.
# Працює й тоді, коли частина серверів лежить.
# =============================================================================
set -euo pipefail

DOCKER="${DOCKER:-docker}"

echo "=== Сервери (контейнери) ==="
for x in a b c d; do
    st=$($DOCKER inspect -f '{{.State.Status}}' "bdis_mongo_node_${x}" 2>/dev/null || echo "відсутній")
    printf "  mongo-node-%s  %s\n" "$x" "$st"
done
for m in 1 2; do
    st=$($DOCKER inspect -f '{{.State.Status}}' "bdis_mongos_${m}" 2>/dev/null || echo "відсутній")
    printf "  mongos-%s      %s\n" "$m" "$st"
done

# Знайти живий контейнер для запуску mongosh (будь-який сервер або роутер)
RUNNER=""
for c in bdis_mongos_1 bdis_mongos_2 bdis_mongo_node_a bdis_mongo_node_b bdis_mongo_node_c bdis_mongo_node_d; do
    if [[ "$($DOCKER inspect -f '{{.State.Running}}' "$c" 2>/dev/null || true)" == "true" ]]; then
        RUNNER="$c"
        break
    fi
done
if [[ -z "$RUNNER" ]]; then
    echo "Немає жодного запущеного контейнера MongoDB" >&2
    exit 1
fi

$DOCKER exec "$RUNNER" mongosh --quiet --nodb --eval '
const RS = {
  shard1RS: ["mongo-node-a:27101", "mongo-node-b:27101", "mongo-node-d:27101"],
  shard2RS: ["mongo-node-a:27102", "mongo-node-b:27102", "mongo-node-c:27102"],
  shard3RS: ["mongo-node-a:27103", "mongo-node-c:27103", "mongo-node-d:27103"],
  configRS: ["mongo-node-b:27019", "mongo-node-c:27019", "mongo-node-d:27019"],
};
function conn(h) {
  try {
    const c = new Mongo(`mongodb://${h}/?directConnection=true&serverSelectionTimeoutMS=700`);
    const ok = c.getDB("admin").runCommand({ ping: 1 });
    return c;
  } catch (e) { return null; }
}
function status(c) {
  try { const s = c.getDB("admin").runCommand({ replSetGetStatus: 1 }); return s; } catch (e) { return null; }
}
function count(c) {
  try {
    const r = c.getDB("podcasts").runCommand({ count: "episodes" });
    return r.n;
  } catch (e) { return "?"; }
}
print("\n=== Replica sets ===");
for (const [name, hosts] of Object.entries(RS)) {
  const states = {};
  const conns = {};
  for (const h of hosts) {
    const c = conn(h);
    conns[h] = c;
    const s = c ? status(c) : null;
    const me = s ? s.members.find((m) => m.self) : null;
    states[h] = me ? me.stateStr : "DOWN";
  }
  const primary = hosts.find((h) => states[h] === "PRIMARY") || "НЕМАЄ (запис неможливий!)";
  const up = hosts.filter((h) => states[h] !== "DOWN").length;
  let docs = "";
  if (name !== "configRS") {
    const src = hosts.find((h) => states[h] === "PRIMARY") || hosts.find((h) => conns[h]);
    docs = src ? `docs=${count(conns[src])}` : "docs=?";
  }
  print(`  ${name.padEnd(9)} PRIMARY=${primary.padEnd(20)} up=${up}/3 ${up >= 2 ? "більшість OK" : "НЕМАЄ БІЛЬШОСТІ"}  ${docs}`);
  print("            " + hosts.map((h) => `${h}=${states[h]}`).join("  "));
}
'
echo
echo "Підказка: точна кількість через mongos —"
echo "  docker exec bdis_mongos_1 mongosh --quiet --eval 'db.getSiblingDB(\"podcasts\").episodes.countDocuments({})'"
