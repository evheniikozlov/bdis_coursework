# BDIS Coursework — Elasticsearch

Цей проєкт демонструє роботу з повнотекстовим пошуковим рушієм та NoSQL базою даних **Elasticsearch**: запуск у Docker, генерацію тестового корпусу даних та виконання базових CRUD-операцій через Python API.

## Структура проєкту

* `docker-compose.yml` — конфігурація для підняття Elasticsearch
* `.env.example` — шаблон змінних оточення[cite: 1]
* `elasticsearch/` — документація, інструкції та Jupyter Notebook з прикладами[cite: 1]
* `data_generation/` — скрипти для генерації та масового завантаження даних[cite: 1]

## Швидкий запуск

1. Створіть файл локальних змінних:
   ```bash
   cp .env.example .env