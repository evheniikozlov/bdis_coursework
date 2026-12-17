// Healthcheck контейнера-сервера: пінгує КОЖЕН локальний mongod з MONGO_ROLES.
// Запуск: mongosh --quiet --nodb /scripts/healthcheck.js  (ненульовий код => unhealthy)
const roles = (process.env.MONGO_ROLES || "").split(",").filter(Boolean);
for (const role of roles) {
  const port = role.split(":")[1];
  const conn = new Mongo(
    `mongodb://127.0.0.1:${port}/?directConnection=true&serverSelectionTimeoutMS=2000`
  );
  const res = conn.getDB("admin").runCommand({ ping: 1 });
  if (!res.ok) {
    throw new Error(`mongod ${role} не відповідає на ping`);
  }
  conn.close();
}
