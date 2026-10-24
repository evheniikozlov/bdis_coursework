# Docker — розгортання MongoDB

## Структура

```
bdis_coursework/
├── docker-compose.yml   # опис сервісу MongoDB
└── .env                 # змінні середовища (не комітиться)
```

## Передумови

- Docker та Docker Compose встановлені на машині.
- Створений файл `.env` у корені проєкту із змінними:

```
MONGO_ROOT_USERNAME=<логін>
MONGO_ROOT_PASSWORD=<пароль>
```

Файл `.env` додано до `.gitignore` і не потрапляє в репозиторій.

## docker-compose.yml

| Параметр | Значення | Пояснення |
|---|---|---|
| `image` | `mongo:7` | Офіційний образ MongoDB 7. Dockerfile не потрібен |
| `container_name` | `bdis_mongo` | Фіксоване ім'я контейнера |
| `restart` | `unless-stopped` | Автоматичний перезапуск після збоїв або перезавантаження хосту |
| `ports` | `27017:27017` | Стандартний порт MongoDB, прокинутий на хост |
| `environment` | `MONGO_INITDB_ROOT_*` | Логін/пароль root-користувача, зчитуються з `.env` |
| `volumes` | `mongo_data:/data/db` | Named volume для збереження даних між перезапусками |

### Як працює environment

Docker Compose автоматично підставляє значення з `.env` у конструкції `${ЗМІННА}`. Образ `mongo` при першому запуску читає змінні `MONGO_INITDB_ROOT_USERNAME` та `MONGO_INITDB_ROOT_PASSWORD` і створює адміністратора з цими credentials.

### Як працює volume

`/data/db` — директорія всередині контейнера, де MongoDB зберігає файли бази даних. Named volume `mongo_data` зберігається на хості й переживає `docker compose down`. Дані зникають лише при явному видаленні volume (`docker compose down -v`).

## Команди

```bash
# Запуск контейнера у фоні
docker compose up -d

# Перегляд логів
docker compose logs mongo

# Логи в реальному часі
docker compose logs -f mongo

# Інтерактивний shell MongoDB
docker compose exec mongo mongosh -u <логін> -p <пароль>

# Зупинка (дані залишаються)
docker compose down

# Зупинка + видалення volume (повне скидання)
docker compose down -v
```
