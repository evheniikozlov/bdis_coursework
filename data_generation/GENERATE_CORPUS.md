# Інструкція з генерації корпусу даних

Скрипт `generate_corpus.py` створює тестовий набір документів та масово завантажує їх у базі даних Elasticsearch через `helpers.bulk`.

## Запуск

1. Встановіть залежності:
   ```bash
   pip install elasticsearch