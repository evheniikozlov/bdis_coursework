# Docker — розгортання Redis

## Структура

```
bdis_coursework/
├── docker-compose.yml   # опис сервісу Redis
└── .env                 # змінні середовища (не комітиться)
```

## Передумови

- Docker та Docker Compose встановлені на машині.
- Створений файл `.env` у корені проєкту зі змінною:

```
REDIS_PASSWORD=<пароль>
```

Файл `.env` додано до `.gitignore` і не потрапляє в репозиторій. Шаблон лежить у `.env.example`.

## docker-compose.yml

| Параметр | Значення | Пояснення |
|---|---|---|
| `image` | `redis:7` | Офіційний образ Redis 7. Dockerfile не потрібен |
| `container_name` | `bdis_redis` | Фіксоване ім'я контейнера |
| `restart` | `unless-stopped` | Автоматичний перезапуск після збоїв або перезавантаження хосту |
| `ports` | `6379:6379` | Стандартний порт Redis, прокинутий на хост |
| `command` | `redis-server --requirepass ... --appendonly yes` | Запуск Redis з паролем та увімкненим збереженням на диск |
| `volumes` | `redis_data:/data` | Named volume для збереження даних між перезапусками |

### Як працює command

За замовчуванням образ `redis` запускається без пароля. Тому ми перевизначаємо команду запуску: `--requirepass` вмикає автентифікацію, а значення `${REDIS_PASSWORD}` Docker Compose підставляє з `.env`. Параметр `--appendonly yes` вмикає AOF: Redis дописує кожну команду запису у файл у `/data`, тож дані переживають перезапуск контейнера (без цього Redis зберігає лише періодичні знімки).

### Як працює volume

`/data` — директорія всередині контейнера, куди Redis пише файли збереження. Named volume `redis_data` зберігається на хості й переживає `docker compose down`. Дані зникають лише при явному видаленні volume (`docker compose down -v`).

## Команди

```bash
# Запуск контейнера у фоні
docker compose up -d

# Перегляд логів
docker compose logs redis

# Логи в реальному часі
docker compose logs -f redis

# Перевірка, що Redis відповідає (має повернути PONG)
docker compose exec redis redis-cli -a <пароль> ping

# Інтерактивний shell Redis
docker compose exec redis redis-cli -a <пароль>

# Зупинка (дані залишаються)
docker compose down

# Зупинка + видалення volume (повне скидання)
docker compose down -v
```
