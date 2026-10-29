from elasticsearch import Elasticsearch, helpers

es = Elasticsearch("http://localhost:9200", request_timeout=30)

def generate_and_insert():
    index_name = "coursework_corpus"
    actions = [
        {
            "_index": index_name,
            "_source": {
                "id": i,
                "title": f"Тестовий документ №{i}",
                "content": f"Це текст документа під номером {i} для перевірки пошуку Elasticsearch.",
                "tags": ["test", "elasticsearch", "coursework"],
                "views": i * 10
            }
        }
        for i in range(1, 101)
    ]
    success, _ = helpers.bulk(es, actions)
    print(f"Успішно завантажено {success} документів до індексу '{index_name}'.")

if __name__ == "__main__":
    try:
        info = es.info()
        print(f"Успішно підключено до кластера: {info['cluster_name']}")
        generate_and_insert()
    except Exception as e:
        print(f"Детальна помилка підключення: {e}")
