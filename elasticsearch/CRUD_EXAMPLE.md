# Приклади CRUD-операцій в Elasticsearch (REST API)

## 1. Create (Створення документа)
```http
POST /coursework_corpus/_doc/1
{
  "title": "Вступ до Elasticsearch",
  "content": "Опис роботи з повнотекстовим пошуковим рушієм.",
  "views": 100
}

GET /coursework_corpus/_doc/1

POST /coursework_corpus/_search
{
  "query": {
    "match": {
      "content": "пошуковим"
    }
  }
}

POST /coursework_corpus/_update/1
{
  "doc": {
    "views": 150
  }
}

DELETE /coursework_corpus/_doc/1