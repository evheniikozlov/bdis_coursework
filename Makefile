.PHONY: up down logs ps init-shards topology status kill-node restore-node failover-check \
        test test-real dev install

DOCKER ?= docker
COMPOSE ?= $(DOCKER) compose
N ?= b
PYTHON ?= $(if $(wildcard .venv/bin/python),$(abspath .venv/bin/python),python)

# Docker
up:
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f

ps:
	$(COMPOSE) ps

# MongoDB: повторний запуск ідемпотентної ініціалізації кластера (RS, шарди, індекси)
init-shards:
	bash scripts/init_mongo_sharding.sh

# MongoDB: sh.status() + зведення по replica set-ах
topology:
	$(DOCKER) exec bdis_mongos_1 mongosh --quiet --eval 'sh.status()'
	DOCKER=$(DOCKER) bash scripts/demo/status.sh

status:
	DOCKER=$(DOCKER) bash scripts/demo/status.sh

# Демонстрація відмовостійкості: make kill-node N=b [HARD=1]; make restore-node N=b
kill-node:
	DOCKER=$(DOCKER) bash scripts/demo/kill_server.sh $(N) $(if $(HARD),--hard,)

restore-node:
	DOCKER=$(DOCKER) bash scripts/demo/restore_server.sh $(N)

failover-check:
	DOCKER=$(DOCKER) bash scripts/demo/failover_check.sh $(N)

# Run backend locally with stubs (no Docker needed)
dev:
	cd backend && USE_STUBS=true uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

# Tests
test:
	cd backend && $(PYTHON) -m pytest tests/ -v

# Тести проти реального кластера (mongos на localhost:27017)
test-real:
	cd backend && $(PYTHON) -m pytest tests/test_mongodb.py tests/test_sharding.py -v

# Install dependencies
install:
	pip install -r requirements.txt
