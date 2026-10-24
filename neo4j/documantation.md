docker run -d \
  --name neo4j-test-server \
  -p 7474:7474 -p 7687:7687 \
  -e NEO4J_AUTH=neo4j/somepassword \
  neo4j:latest

CREATE (aboba:Person {name: 'Aboba', age: 67})
CREATE (liskin:Clown {name: 'Liskin', age: 52})
CREATE (kpi:University {name: 'KPI'})
CREATE (aboba)-[:WORKS_AT {role: 'Lecturer'}]->(kpi)
CREATE (liskin)-[:WORKS_AT {role: 'Clown'}]->(kpi)

MATCH (p:Person)-[r:WORKS_AT]->(c:University {name: 'KPI'})
RETURN p, r, c

MATCH (p:Person {name: 'Aboba'})
SET p.age = 29, p.city = 'Kyiv'
RETURN p

MATCH (p:Clown {name: 'Liskin'})-[r:WORKS_AT]->(c:University)
DELETE r