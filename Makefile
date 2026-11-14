.PHONY: up down logs seed test dev

# Docker
up:
	docker compose up -d

down:
	docker compose down

logs:
	docker compose logs -f

# MongoDB sharding init (run once after first `make up`)
init-shards:
	bash scripts/init_mongo_sharding.sh

# Seed data
seed:
	bash scripts/seed_data.sh

# Run backend locally with stubs (no Docker needed)
dev:
	cd backend && USE_STUBS=true uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

# Tests
test:
	cd backend && python -m pytest tests/ -v

# Install dependencies
install:
	pip install -r requirements.txt
