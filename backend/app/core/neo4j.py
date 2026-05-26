from typing import Any

from neo4j import AsyncDriver, AsyncGraphDatabase
from neo4j.exceptions import ClientError, Neo4jError

from app.core.config import settings

_driver: AsyncDriver | None = None


NEO4J_CONSTRAINTS = (
    "CREATE CONSTRAINT thing_name_unique IF NOT EXISTS FOR (n:Thing) REQUIRE n.thing_name IS UNIQUE",
    "CREATE CONSTRAINT class_pg_id_unique IF NOT EXISTS FOR (n:Class) REQUIRE n.pg_id IS UNIQUE",
    "CREATE CONSTRAINT subject_pg_id_unique IF NOT EXISTS FOR (n:Subject) REQUIRE n.pg_id IS UNIQUE",
    "CREATE CONSTRAINT topic_pg_id_unique IF NOT EXISTS FOR (n:Topic) REQUIRE n.pg_id IS UNIQUE",
    "CREATE CONSTRAINT concept_pg_id_unique IF NOT EXISTS FOR (n:Concept) REQUIRE n.pg_id IS UNIQUE",
    "CREATE CONSTRAINT document_pg_id_unique IF NOT EXISTS FOR (n:Document) REQUIRE n.pg_id IS UNIQUE",
    "CREATE CONSTRAINT keyword_slug_unique IF NOT EXISTS FOR (n:Keyword) REQUIRE n.keyword_slug IS UNIQUE",
)

# Cleanup old graph artifacts from previous designs.
# Neo4j now stores only PostgreSQL pg_id + display fields.
# MongoDB ObjectId remains in PostgreSQL.mongo_id, not in Neo4j.
# Document.keysearch property is disabled; Keyword node graph is kept.
NEO4J_CLEANUP_QUERIES = (
    "MATCH (:Document)-[r:COVERS_CONCEPT]->(:Concept) DELETE r",
    "MATCH (:Document)-[r:BELONGS_TO_TOPIC]->(:Topic) DELETE r",
    "MATCH (n) REMOVE n.mongo_id",
    "MATCH (d:Document) REMOVE d.keysearch",
)

NEO4J_DROP_SCHEMA_QUERIES: tuple[str, ...] = ()


def get_neo4j_driver() -> AsyncDriver:
    global _driver
    if _driver is None:
        _driver = AsyncGraphDatabase.driver(
            settings.NEO4J_URI,
            auth=(settings.NEO4J_USER, settings.NEO4J_PASSWORD),
        )
    return _driver


async def close_neo4j_driver() -> None:
    global _driver
    if _driver is not None:
        await _driver.close()
        _driver = None


async def _try_create_database() -> None:
    """Create Neo4j database when supported.

    Neo4j Community usually only uses the default `neo4j` database. In that case,
    CREATE DATABASE is unsupported or unnecessary, so this function silently skips.
    """
    if settings.NEO4J_DATABASE == "neo4j":
        return
    driver = get_neo4j_driver()
    try:
        async with driver.session(database="system") as session:
            result = await session.run(
                "SHOW DATABASES YIELD name WHERE name = $name RETURN name",
                name=settings.NEO4J_DATABASE,
            )
            if await result.single():
                return
            await session.run(f"CREATE DATABASE `{settings.NEO4J_DATABASE}` IF NOT EXISTS")
    except (ClientError, Neo4jError):
        # Community edition or insufficient privilege. The default database can still be used.
        return


async def ensure_neo4j_ready() -> None:
    await _try_create_database()
    driver = get_neo4j_driver()
    async with driver.session(database=settings.NEO4J_DATABASE) as session:
        for query in NEO4J_CONSTRAINTS:
            await session.run(query)
        for query in NEO4J_DROP_SCHEMA_QUERIES:
            try:
                await session.run(query)
            except (ClientError, Neo4jError):
                # Older Neo4j versions or missing privileges can skip schema cleanup.
                pass
        for query in NEO4J_CLEANUP_QUERIES:
            await session.run(query)
        await session.run("MERGE (:Thing {thing_name: 'STEM'})")


async def neo4j_health() -> dict[str, Any]:
    try:
        await ensure_neo4j_ready()
        driver = get_neo4j_driver()
        async with driver.session(database=settings.NEO4J_DATABASE) as session:
            result = await session.run("RETURN 1 AS ok")
            record = await result.single()
        return {"ok": bool(record and record["ok"] == 1), "database": settings.NEO4J_DATABASE}
    except Exception as exc:  # pragma: no cover - health response path
        return {"ok": False, "database": settings.NEO4J_DATABASE, "error": str(exc)}
