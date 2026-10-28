# Базові CRUD-операції з Neo4j (Cypher)

## 1. Створення (Create)
Створення вузлів (Person, Clown, University) та зв'язків між ними:
```cypher
CREATE (aboba:Person {name: 'Aboba', age: 67})
CREATE (liskin:Clown {name: 'Liskin', age: 52})
CREATE (kpi:University {name: 'KPI'})
CREATE (aboba)-[:WORKS_AT {role: 'Lecturer'}]->(kpi)
CREATE (liskin)-[:WORKS_AT {role: 'Clown'}]->(kpi)
```

## 2. Читання (Read)
```cypher
MATCH (p:Person)-[r:WORKS_AT]->(c:University {name: 'KPI'})
RETURN p, r, c
```

## 3. Оновлення (Update)
```cypher
MATCH (p:Person {name: 'Aboba'})
SET p.age = 29, p.city = 'Kyiv'
RETURN p
```

## 4. Видалення (Delete)
```cypher
MATCH (p:Clown {name: 'Liskin'})-[r:WORKS_AT]->(c:University)
DELETE r

MATCH (n)
DETACH DELETE n
```