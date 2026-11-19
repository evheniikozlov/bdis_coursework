#!/bin/bash
# Генерація тестового корпусу та завантаження в БД.
set -e

echo "=== Generating test corpus ==="
cd "$(dirname "$0")/.."

if [ ! -f data_generation/text_pool_test.jsonl ]; then
    echo "Building text pool from Wikipedia..."
    python data_generation/fetch_test_articles.py
fi

if [ ! -f data_generation/test_output.jsonl ]; then
    echo "Generating enriched corpus..."
    python data_generation/generate_corpus.py \
        --episodes 10000 \
        --shows 50 \
        --people 200 \
        --text-pool data_generation/text_pool_test.jsonl \
        --out data_generation/test_output.jsonl
fi

echo "=== Starting data loader via API ==="
curl -s -X POST http://localhost:8000/api/generator/start
echo ""
echo "Data loading started. Monitor at http://localhost:8000/api/stats"
