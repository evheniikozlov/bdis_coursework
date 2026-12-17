// =============================================================================
// Ідемпотентна ініціалізація кластера MongoDB "4 сервери, кільце 3×3".
// Запускається контейнером mongo-init:  mongosh --nodb --quiet /scripts/init-cluster.js
//
//   shard1RS: a:27101, b:27101 (бажаний PRIMARY), d:27101
//   shard2RS: a:27102, b:27102, c:27102 (бажаний PRIMARY)
//   shard3RS: a:27103, c:27103, d:27103 (бажаний PRIMARY)
//   configRS: b:27019, c:27019, d:27019  (configsvr)
//
// Кроки (кожен пропускається, якщо вже виконаний):
//   1) rs.initiate кожного replica set з пріоритетами;
//   2) очікування PRIMARY у кожному RS;
//   3) очікування mongos;
//   4) addShard для кожної шарди;
//   5) enableSharding("podcasts") + індекси + shardCollection(episodes, {show_id: "hashed"}).
// =============================================================================

const DB_NAME = process.env.MONGO_DB || "podcasts";
const MONGOS = (process.env.MONGOS_HOSTS || "mongos-1:27017,mongos-2:27017").split(",");
const ELECTION_TIMEOUT_MS = 5000;

const REPLICA_SETS = [
  {
    id: "configRS",
    configsvr: true,
    members: [
      ["mongo-node-b:27019", 1],
      ["mongo-node-c:27019", 1],
      ["mongo-node-d:27019", 1],
    ],
  },
  {
    id: "shard1RS",
    members: [
      ["mongo-node-a:27101", 1],
      ["mongo-node-b:27101", 2],
      ["mongo-node-d:27101", 1],
    ],
  },
  {
    id: "shard2RS",
    members: [
      ["mongo-node-a:27102", 1],
      ["mongo-node-b:27102", 1],
      ["mongo-node-c:27102", 2],
    ],
  },
  {
    id: "shard3RS",
    members: [
      ["mongo-node-a:27103", 1],
      ["mongo-node-c:27103", 1],
      ["mongo-node-d:27103", 2],
    ],
  },
];

// Індекси колекції episodes. ПОВИННІ збігатися з INDEXES у mongodb_service.py
// (інакше createIndexes дасть IndexOptionsConflict).
// Унікальність: унікальний індекс лише по episode_id заборонений на колекції,
// шардованій по hashed show_id (унікальний індекс має містити ключ шардування
// як префікс). Тому унікальність — по {show_id, episode_id}: епізод завжди
// належить одному шоу, тож це еквівалентно унікальності episode_id.
const EPISODE_INDEXES = [
  { key: { show_id: "hashed" }, name: "show_id_hashed" },
  { key: { show_id: 1, episode_id: 1 }, name: "show_id_1_episode_id_1", unique: true },
  { key: { episode_id: 1 }, name: "episode_id_1" },
  { key: { show_id: 1 }, name: "show_id_1" },
  { key: { topics: 1 }, name: "topics_1" },
  { key: { year: 1 }, name: "year_1" },
  { key: { duration_sec: 1 }, name: "duration_sec_1" },
  // Каталог: правило ESR (Equality → Sort → Range) — тема/рік, сортування за датою,
  // діапазон тривалості перевіряється ще в індексі, без читання документа з диска
  { key: { topics: 1, published: -1, duration_sec: 1 }, name: "topics_1_published_-1_duration_sec_1" },
  { key: { year: 1, published: -1, duration_sec: 1 }, name: "year_1_published_-1_duration_sec_1" },
  { key: { published: -1, duration_sec: 1 }, name: "published_-1_duration_sec_1" },
  // Текстовий (інвертований) індекс MongoDB — деградований повнотекстовий пошук,
  // коли Elasticsearch недоступний (fallback_search через $text).
  // Лише короткі поля (title, show_title): з description індекс важив 180 МБ
  // і знижував запис з 475 до 390 док/с.
  { key: { title: "text", show_title: "text" }, name: "text_title",
    weights: { title: 3, show_title: 1 }, default_language: "english" },
];

function log(msg) {
  print(`[mongo-init] ${new Date().toISOString().substring(11, 19)} ${msg}`);
}

// mongosh кидає виняток на помилку команди — нормалізуємо до {ok: 0, code, errmsg}.
// УВАГА: результат обов'язково присвоювати змінній всередині try — `return db.runCommand()`
// повертає неочікуваний проміс і виняток "вилітає" повз catch (особливість mongosh).
function cmd(db, doc) {
  try {
    const res = db.runCommand(doc);
    return res;
  } catch (e) {
    return { ok: 0, code: e.code, codeName: e.codeName, errmsg: String(e.message || e) };
  }
}

function direct(host) {
  return new Mongo(`mongodb://${host}/?directConnection=true&serverSelectionTimeoutMS=2000`);
}

function tryDirect(host) {
  try {
    const c = direct(host);
    c.getDB("admin").runCommand({ ping: 1 });
    return c;
  } catch (e) {
    return null;
  }
}

function waitFor(desc, fn, timeoutSec = 300) {
  const start = Date.now();
  let last = 0;
  while (true) {
    let res = null;
    try {
      res = fn();
    } catch (e) {
      res = null;
    }
    if (res) return res;
    const el = (Date.now() - start) / 1000;
    if (el > timeoutSec) throw new Error(`таймаут очікування: ${desc}`);
    if (el - last >= 10) {
      log(`  ...чекаю: ${desc} (${Math.round(el)} с)`);
      last = el;
    }
    sleep(1000);
  }
}

// --- 1. Replica sets -------------------------------------------------------
function isInitiated(rsDef) {
  // Достатньо одного живого члена, який знає про конфіг RS
  for (const [host] of rsDef.members) {
    const c = tryDirect(host);
    if (!c) continue;
    const st = cmd(c.getDB("admin"), { replSetGetStatus: 1 });
    if (st.ok) return true;
    if (st.code === 94 /* NotYetInitialized */) continue;
  }
  return false;
}

for (const rsDef of REPLICA_SETS) {
  if (isInitiated(rsDef)) {
    log(`${rsDef.id}: вже ініціалізований — пропускаю`);
    continue;
  }
  // Для rs.initiate потрібні ВСІ члени (quorum check)
  for (const [host] of rsDef.members) {
    waitFor(`${host} доступний`, () => tryDirect(host));
  }
  const cfg = {
    _id: rsDef.id,
    members: rsDef.members.map(([host, prio], i) => ({ _id: i, host: host, priority: prio })),
    settings: { electionTimeoutMillis: ELECTION_TIMEOUT_MS },
  };
  if (rsDef.configsvr) cfg.configsvr = true;
  // Ініціюємо з члена з найвищим пріоритетом (він і стане PRIMARY)
  const seed = rsDef.members.slice().sort((x, y) => y[1] - x[1])[0][0];
  const res = cmd(direct(seed).getDB("admin"), { replSetInitiate: cfg });
  if (!res.ok && res.code !== 23 /* AlreadyInitialized */) {
    throw new Error(`${rsDef.id}: replSetInitiate помилка: ${EJSON.stringify(res)}`);
  }
  log(`${rsDef.id}: rs.initiate OK (seed ${seed})`);
}

// --- 2. PRIMARY у кожному RS ----------------------------------------------
for (const rsDef of REPLICA_SETS) {
  const hosts = rsDef.members.map((m) => m[0]).join(",");
  const primary = waitFor(`PRIMARY у ${rsDef.id}`, () => {
    const c = new Mongo(
      `mongodb://${hosts}/?replicaSet=${rsDef.id}&serverSelectionTimeoutMS=2000`
    );
    const h = c.getDB("admin").runCommand({ hello: 1 });
    return h.primary || null;
  });
  log(`${rsDef.id}: PRIMARY = ${primary}`);
}

// --- 3. mongos --------------------------------------------------------------
const mongosHost = waitFor("mongos", () => {
  for (const h of MONGOS) {
    const c = tryDirect(h);
    if (c) {
      const hello = c.getDB("admin").runCommand({ hello: 1 });
      if (hello.msg === "isdbgrid") return h;
    }
  }
  return null;
});
log(`mongos доступний: ${mongosHost}`);
const mongos = new Mongo(`mongodb://${MONGOS.join(",")}/?serverSelectionTimeoutMS=5000`);
const admin = mongos.getDB("admin");

// --- 4. addShard ------------------------------------------------------------
const existing = new Set(
  (cmd(admin, { listShards: 1 }).shards || []).map((s) => s._id)
);
for (const rsDef of REPLICA_SETS) {
  if (rsDef.configsvr) continue;
  if (existing.has(rsDef.id)) {
    log(`${rsDef.id}: шарда вже додана — пропускаю`);
    continue;
  }
  const conn = `${rsDef.id}/${rsDef.members.map((m) => m[0]).join(",")}`;
  const res = waitFor(`addShard ${rsDef.id}`, () => {
    const r = cmd(admin, { addShard: conn, name: rsDef.id });
    if (!r.ok) {
      log(`  addShard ${rsDef.id}: ${r.errmsg}`);
      return null;
    }
    return r;
  }, 120);
  log(`${rsDef.id}: addShard OK (${res.shardAdded})`);
}

// --- 5. Шардування колекції ------------------------------------------------
let r = cmd(admin, { enableSharding: DB_NAME });
log(`enableSharding(${DB_NAME}): ${r.ok ? "OK" : r.errmsg}`);

const ns = `${DB_NAME}.episodes`;
const meta = mongos.getDB("config").collections.findOne({ _id: ns });
if (meta && !meta.dropped) {
  log(`${ns} вже шардована з ключем ${EJSON.stringify(meta.key)} — пропускаю shardCollection`);
} else {
  // Колекція порожня -> для hashed ключа MongoDB сама робить pre-split
  // (по чанку на шарду), тож дані відразу пишуться на всі 3 шарди.
  r = cmd(admin, { shardCollection: ns, key: { show_id: "hashed" } });
  if (!r.ok) throw new Error(`shardCollection помилка: ${EJSON.stringify(r)}`);
  log(`${ns}: shardCollection({show_id: "hashed"}) OK`);
}

r = cmd(mongos.getDB(DB_NAME), { createIndexes: "episodes", indexes: EPISODE_INDEXES });
if (!r.ok) throw new Error(`createIndexes помилка: ${EJSON.stringify(r)}`);
log(`${ns}: індекси OK (${EPISODE_INDEXES.map((i) => i.name).join(", ")})`);

log("ініціалізацію кластера завершено");
