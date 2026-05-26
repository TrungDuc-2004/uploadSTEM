import re
import unicodedata
from datetime import date, datetime
from typing import Any

import asyncpg
from neo4j import AsyncDriver

from app.core.config import settings
from app.core.mongo import ensure_database_ready, get_database
from app.core.neo4j import ensure_neo4j_ready, get_neo4j_driver, neo4j_health
from app.core.postgres import ensure_postgres_ready, get_pg_pool, postgres_health
from app.repositories.learning_repository import (
    ClassRepository,
    ConceptRepository,
    DocumentRepository,
    SubjectRepository,
    TopicRepository,
    UserRepository,
)

TYPEDOC_LABELS = {
    "1": "document",
    "2": "image",
    "3": "video",
}

ROLE_LABELS = {
    "1": "admin",
    "2": "user",
    "3": "giáo viên",
    "admin": "admin",
    "user": "user",
    "teacher": "giáo viên",
    "giáo viên": "giáo viên",
}


def _parse_grade(class_doc: dict[str, Any]) -> int:
    raw = str(class_doc.get("map_id") or class_doc.get("name") or "")
    match = re.search(r"\d+", raw)
    if not match:
        raise ValueError(f"Cannot parse class grade from {raw!r}")
    return int(match.group())


def _to_date(value: Any) -> date | None:
    if not value:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _mongo_id(doc: dict[str, Any]) -> str | None:
    """Return MongoDB ObjectId string.

    Repositories serialize MongoDB `_id` into `id`, so this helper checks both.
    This is NOT `map_id`.
    """
    if doc.get("id"):
        return str(doc["id"])
    if doc.get("_id"):
        return str(doc["_id"])
    return None


def _require_mongo_id(doc: dict[str, Any], entity_name: str) -> str:
    mongo_id = _mongo_id(doc)
    if not mongo_id:
        raise ValueError(f"{entity_name} missing MongoDB _id/id; cannot sync to PostgreSQL.mongo_id")
    return mongo_id


def _slugify(value: str) -> str:
    value = unicodedata.normalize("NFKD", value)
    value = value.encode("ascii", "ignore").decode("ascii")
    value = value.lower()
    value = re.sub(r"[^a-z0-9]+", "-", value)
    return value.strip("-") or "keyword"


def _split_keywords(keysearch: str | None) -> list[dict[str, str]]:
    """Split document.keysearch into Neo4j Keyword nodes.

    Preferred input format: "lọc nước, hấp phụ, than hoạt tính".
    Semicolon and newline are also accepted as separators.
    """
    if not keysearch:
        return []
    normalized = re.sub(r"[;\n]+", ",", str(keysearch))
    seen: set[str] = set()
    keywords: list[dict[str, str]] = []
    for raw in normalized.split(","):
        name = raw.strip()
        if not name:
            continue
        slug = _slugify(name)
        if slug in seen:
            continue
        seen.add(slug)
        keywords.append({"keyword_name": name, "keyword_slug": slug})
    return keywords


class SyncService:
    """Sync MongoDB metadata to PostgreSQL and Neo4j.

    MongoDB remains the source of truth for full metadata and Google Drive logical objectKey.
    PostgreSQL receives relational rows and stores MongoDB ObjectId in `mongo_id`.
    Neo4j receives light graph nodes using only PostgreSQL primary keys as `pg_id` and display fields. MongoDB ObjectId is not stored in Neo4j. Document.keysearch is not stored as a Document property; it is split into Keyword nodes.
    """

    def __init__(self) -> None:
        self.classes = ClassRepository()
        self.subjects = SubjectRepository()
        self.topics = TopicRepository()
        self.concepts = ConceptRepository()
        self.documents = DocumentRepository()
        self.users = UserRepository()

    async def ensure_targets_ready(self) -> None:
        await ensure_postgres_ready()
        await ensure_neo4j_ready()

    async def health(self) -> dict[str, Any]:
        return {
            "postgres": await postgres_health(),
            "neo4j": await neo4j_health(),
        }

    async def check_mongo_compatibility(self) -> dict[str, Any]:
        await ensure_database_ready()
        db = get_database()
        collections = set(await db.list_collection_names())
        required = {"classes", "subjects", "topics", "concepts", "documents", "users"}
        missing_collections = sorted(required - collections)

        counts = {name: await db[name].count_documents({}) for name in sorted(required & collections)}
        issues: list[str] = []

        async for class_doc in db.classes.find({}):
            if not class_doc.get("_id"):
                issues.append(f"Class {class_doc.get('map_id')} thiếu MongoDB _id")

        async for subject in db.subjects.find({}):
            if not subject.get("_id"):
                issues.append(f"Subject {subject.get('map_id')} thiếu MongoDB _id")
            if not subject.get("classMapId"):
                issues.append(f"Subject {subject.get('map_id')} thiếu classMapId")
            elif not await db.classes.find_one({"map_id": subject["classMapId"]}):
                issues.append(f"Subject {subject.get('map_id')} tham chiếu classMapId không tồn tại: {subject['classMapId']}")

        async for topic in db.topics.find({}):
            if not topic.get("_id"):
                issues.append(f"Topic {topic.get('map_id')} thiếu MongoDB _id")
            if not topic.get("subjectMapId"):
                issues.append(f"Topic {topic.get('map_id')} thiếu subjectMapId")
            elif not await db.subjects.find_one({"map_id": topic["subjectMapId"]}):
                issues.append(f"Topic {topic.get('map_id')} tham chiếu subjectMapId không tồn tại: {topic['subjectMapId']}")

        async for concept in db.concepts.find({}):
            if not concept.get("_id"):
                issues.append(f"Concept {concept.get('map_id')} thiếu MongoDB _id")
            if not concept.get("topicMapId"):
                issues.append(f"Concept {concept.get('map_id')} thiếu topicMapId")
            elif not await db.topics.find_one({"map_id": concept["topicMapId"]}):
                issues.append(f"Concept {concept.get('map_id')} tham chiếu topicMapId không tồn tại: {concept['topicMapId']}")

        async for document in db.documents.find({}):
            if not document.get("_id"):
                issues.append(f"Document {document.get('map_id')} thiếu MongoDB _id")
            if not document.get("conceptMapId"):
                issues.append(f"Document {document.get('map_id')} thiếu conceptMapId")
            elif not await db.concepts.find_one({"map_id": document["conceptMapId"]}):
                issues.append(f"Document {document.get('map_id')} tham chiếu conceptMapId không tồn tại: {document['conceptMapId']}")
            storage = document.get("storage") or {}
            if not storage.get("objectKey"):
                issues.append(f"Document {document.get('map_id')} thiếu storage.objectKey trong MongoDB")

        async for user in db.users.find({}):
            if not user.get("_id"):
                issues.append(f"User {user.get('map_id')} thiếu MongoDB _id")

        return {
            "ok": not missing_collections and not issues,
            "requiredCollections": sorted(required),
            "missingCollections": missing_collections,
            "counts": counts,
            "issues": issues,
            "note": (
                "MongoDB đủ cho PostgreSQL/Neo4j nếu chain classMapId -> subjectMapId -> "
                "topicMapId -> conceptMapId tồn tại. PostgreSQL.mongo_id lấy MongoDB ObjectId, "
                "không lấy map_id. Document file path chỉ nằm trong MongoDB storage.objectKey."
            ),
        }

    # ---------- PostgreSQL upsert helpers ----------

    async def _pg_upsert_class(self, conn: asyncpg.Connection, class_doc: dict[str, Any]) -> asyncpg.Record:
        mongo_id = _require_mongo_id(class_doc, "Class")
        grade = _parse_grade(class_doc)
        existing = await conn.fetchrow("SELECT * FROM class WHERE mongo_id = $1", mongo_id)
        if existing:
            return await conn.fetchrow(
                """
                UPDATE class
                SET grade = $2, name = $3, section = $4, updated_at = CURRENT_TIMESTAMP
                WHERE mongo_id = $1
                RETURNING *
                """,
                mongo_id, grade, class_doc.get("name"), None,
            )
        return await conn.fetchrow(
            """
            INSERT INTO class (mongo_id, grade, name, section)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (grade, section) DO UPDATE SET
                mongo_id = EXCLUDED.mongo_id,
                name = EXCLUDED.name,
                updated_at = CURRENT_TIMESTAMP
            RETURNING *
            """,
            mongo_id, grade, class_doc.get("name"), None,
        )

    async def _pg_upsert_subject(self, conn: asyncpg.Connection, subject_doc: dict[str, Any]) -> asyncpg.Record:
        mongo_id = _require_mongo_id(subject_doc, "Subject")
        class_doc = await self.classes.find_by_map_id(subject_doc["classMapId"])
        if not class_doc:
            raise ValueError(f"Class not found for subject {subject_doc.get('map_id')}")
        pg_class = await self._pg_upsert_class(conn, class_doc)
        existing = await conn.fetchrow("SELECT * FROM subject WHERE mongo_id = $1", mongo_id)
        if existing:
            pg_subject = await conn.fetchrow(
                """
                UPDATE subject
                SET name = $2, description = $3, file_path = $4, updated_at = CURRENT_TIMESTAMP
                WHERE mongo_id = $1
                RETURNING *
                """,
                mongo_id, subject_doc.get("name"), subject_doc.get("description"), subject_doc.get("filePath"),
            )
        else:
            pg_subject = await conn.fetchrow(
                """
                INSERT INTO subject (mongo_id, name, description, file_path)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (name) DO UPDATE SET
                    mongo_id = EXCLUDED.mongo_id,
                    description = EXCLUDED.description,
                    file_path = EXCLUDED.file_path,
                    updated_at = CURRENT_TIMESTAMP
                RETURNING *
                """,
                mongo_id, subject_doc.get("name"), subject_doc.get("description"), subject_doc.get("filePath"),
            )
        await conn.execute(
            """
            INSERT INTO class_subject (class_id, subject_id)
            VALUES ($1, $2)
            ON CONFLICT (class_id, subject_id) DO NOTHING
            """,
            pg_class["class_id"], pg_subject["subject_id"],
        )
        return pg_subject

    async def _pg_upsert_topic(self, conn: asyncpg.Connection, topic_doc: dict[str, Any]) -> asyncpg.Record:
        mongo_id = _require_mongo_id(topic_doc, "Topic")
        subject_doc = await self.subjects.find_by_map_id(topic_doc["subjectMapId"])
        if not subject_doc:
            raise ValueError(f"Subject not found for topic {topic_doc.get('map_id')}")
        pg_subject = await self._pg_upsert_subject(conn, subject_doc)
        existing = await conn.fetchrow("SELECT * FROM topic WHERE mongo_id = $1", mongo_id)
        if existing:
            return await conn.fetchrow(
                """
                UPDATE topic
                SET subject_id = $2, name = $3, description = $4, topic_number = $5,
                    period_count = $6, file_path = $7, updated_at = CURRENT_TIMESTAMP
                WHERE mongo_id = $1
                RETURNING *
                """,
                mongo_id, pg_subject["subject_id"], topic_doc.get("name"), topic_doc.get("description"),
                topic_doc.get("topicNumber"), topic_doc.get("periodCount"), topic_doc.get("filePath"),
            )
        return await conn.fetchrow(
            """
            INSERT INTO topic (mongo_id, subject_id, name, description, topic_number, period_count, file_path)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            ON CONFLICT (subject_id, name) DO UPDATE SET
                mongo_id = EXCLUDED.mongo_id,
                description = EXCLUDED.description,
                topic_number = EXCLUDED.topic_number,
                period_count = EXCLUDED.period_count,
                file_path = EXCLUDED.file_path,
                updated_at = CURRENT_TIMESTAMP
            RETURNING *
            """,
            mongo_id, pg_subject["subject_id"], topic_doc.get("name"), topic_doc.get("description"),
            topic_doc.get("topicNumber"), topic_doc.get("periodCount"), topic_doc.get("filePath"),
        )

    async def _pg_upsert_concept(self, conn: asyncpg.Connection, concept_doc: dict[str, Any]) -> asyncpg.Record:
        mongo_id = _require_mongo_id(concept_doc, "Concept")
        topic_doc = await self.topics.find_by_map_id(concept_doc["topicMapId"])
        if not topic_doc:
            raise ValueError(f"Topic not found for concept {concept_doc.get('map_id')}")
        pg_topic = await self._pg_upsert_topic(conn, topic_doc)
        existing = await conn.fetchrow("SELECT * FROM concept WHERE mongo_id = $1", mongo_id)
        if existing:
            return await conn.fetchrow(
                """
                UPDATE concept
                SET topic_id = $2, name = $3, definition = $4, concept_number = $5,
                    file_path = $6, updated_at = CURRENT_TIMESTAMP
                WHERE mongo_id = $1
                RETURNING *
                """,
                mongo_id, pg_topic["topic_id"], concept_doc.get("name"), concept_doc.get("definition"),
                concept_doc.get("conceptNumber"), concept_doc.get("filePath"),
            )
        return await conn.fetchrow(
            """
            INSERT INTO concept (mongo_id, topic_id, name, definition, concept_number, file_path)
            VALUES ($1, $2, $3, $4, $5, $6)
            ON CONFLICT (topic_id, name) DO UPDATE SET
                mongo_id = EXCLUDED.mongo_id,
                definition = EXCLUDED.definition,
                concept_number = EXCLUDED.concept_number,
                file_path = EXCLUDED.file_path,
                updated_at = CURRENT_TIMESTAMP
            RETURNING *
            """,
            mongo_id, pg_topic["topic_id"], concept_doc.get("name"), concept_doc.get("definition"),
            concept_doc.get("conceptNumber"), concept_doc.get("filePath"),
        )

    async def _pg_upsert_role(self, conn: asyncpg.Connection, role_value: str | None) -> asyncpg.Record | None:
        if not role_value:
            return None
        code = str(role_value)
        name = ROLE_LABELS.get(code, code)
        return await conn.fetchrow(
            """
            INSERT INTO roles (code, name, description)
            VALUES ($1, $2, $3)
            ON CONFLICT (code) DO UPDATE SET
                name = EXCLUDED.name,
                description = EXCLUDED.description,
                updated_at = CURRENT_TIMESTAMP
            RETURNING *
            """,
            code, name, "Auto-created from MongoDB users.role field",
        )

    async def _pg_upsert_user(self, conn: asyncpg.Connection, user_doc: dict[str, Any]) -> asyncpg.Record:
        mongo_id = _require_mongo_id(user_doc, "User")
        role = await self._pg_upsert_role(conn, user_doc.get("role"))
        existing = await conn.fetchrow("SELECT * FROM app_user WHERE mongo_id = $1", mongo_id)
        if existing:
            return await conn.fetchrow(
                """
                UPDATE app_user
                SET name = $2, email = $3, gender = $4, address = $5, birth_date = $6,
                    role_id = $7, avatar_image = $8, updated_at = CURRENT_TIMESTAMP
                WHERE mongo_id = $1
                RETURNING *
                """,
                mongo_id, user_doc.get("name"), user_doc.get("email"), user_doc.get("gender"),
                user_doc.get("address"), _to_date(user_doc.get("birthDate")), role["role_id"] if role else None,
                user_doc.get("avatarImage"),
            )
        return await conn.fetchrow(
            """
            INSERT INTO app_user (mongo_id, name, email, gender, address, birth_date, role_id, avatar_image)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            ON CONFLICT (email) DO UPDATE SET
                mongo_id = EXCLUDED.mongo_id,
                name = EXCLUDED.name,
                gender = EXCLUDED.gender,
                address = EXCLUDED.address,
                birth_date = EXCLUDED.birth_date,
                role_id = EXCLUDED.role_id,
                avatar_image = EXCLUDED.avatar_image,
                updated_at = CURRENT_TIMESTAMP
            RETURNING *
            """,
            mongo_id, user_doc.get("name"), user_doc.get("email"), user_doc.get("gender"),
            user_doc.get("address"), _to_date(user_doc.get("birthDate")), role["role_id"] if role else None,
            user_doc.get("avatarImage"),
        )

    async def _pg_upsert_typedoc(self, conn: asyncpg.Connection, typedocs: str | None) -> asyncpg.Record | None:
        if not typedocs:
            return None
        code = str(typedocs)
        name = TYPEDOC_LABELS.get(code, code)
        return await conn.fetchrow(
            """
            INSERT INTO typedoc (code, name, description)
            VALUES ($1, $2, $3)
            ON CONFLICT (code) DO UPDATE SET
                name = EXCLUDED.name,
                description = EXCLUDED.description,
                updated_at = CURRENT_TIMESTAMP
            RETURNING *
            """,
            code, name, "Auto-created from MongoDB documents.typedocs field",
        )

    async def _pg_lookup_user_id(self, conn: asyncpg.Connection, user_map_id: str | None) -> int | None:
        if not user_map_id:
            return None
        user_doc = await self.users.find_by_map_id(user_map_id)
        if not user_doc:
            return None
        pg_user = await self._pg_upsert_user(conn, user_doc)
        return pg_user["user_id"]

    async def _pg_upsert_document(self, conn: asyncpg.Connection, document_doc: dict[str, Any]) -> asyncpg.Record:
        mongo_id = _require_mongo_id(document_doc, "Document")
        concept_doc = await self.concepts.find_by_map_id(document_doc["conceptMapId"])
        if not concept_doc:
            raise ValueError(f"Concept not found for document {document_doc.get('map_id')}")
        pg_concept = await self._pg_upsert_concept(conn, concept_doc)
        created_by = await self._pg_lookup_user_id(conn, document_doc.get("createdBy"))
        updated_by = await self._pg_lookup_user_id(conn, document_doc.get("updatedBy"))
        existing = await conn.fetchrow("SELECT * FROM document WHERE mongo_id = $1", mongo_id)
        if existing:
            pg_document = await conn.fetchrow(
                """
                UPDATE document
                SET title = $2, description = $3, keysearch = $4, status = $5,
                    created_by = $6, updated_by = $7, updated_at = CURRENT_TIMESTAMP
                WHERE mongo_id = $1
                RETURNING *
                """,
                mongo_id, document_doc.get("title"), document_doc.get("description"),
                document_doc.get("keysearch"), document_doc.get("status", "active"), created_by, updated_by,
            )
        else:
            pg_document = await conn.fetchrow(
                """
                INSERT INTO document (mongo_id, title, description, keysearch, status, created_by, updated_by)
                VALUES ($1, $2, $3, $4, $5, $6, $7)
                RETURNING *
                """,
                mongo_id, document_doc.get("title"), document_doc.get("description"),
                document_doc.get("keysearch"), document_doc.get("status", "active"), created_by, updated_by,
            )
        await conn.execute(
            """
            INSERT INTO doc_concept (concept_id, document_id)
            VALUES ($1, $2)
            ON CONFLICT (concept_id, document_id) DO NOTHING
            """,
            pg_concept["concept_id"], pg_document["document_id"],
        )
        typedoc = await self._pg_upsert_typedoc(conn, document_doc.get("typedocs"))
        if typedoc:
            await conn.execute(
                """
                INSERT INTO doc_type (document_id, typedoc_id)
                VALUES ($1, $2)
                ON CONFLICT (document_id, typedoc_id) DO NOTHING
                """,
                pg_document["document_id"], typedoc["typedoc_id"],
            )
        return pg_document

    # ---------- Neo4j sync helpers ----------

    async def _neo4j_sync_class(self, driver: AsyncDriver, pg_class: asyncpg.Record) -> None:
        async with driver.session(database=settings.NEO4J_DATABASE) as session:
            await session.run(
                """
                MERGE (root:Thing {thing_name: 'STEM'})
                MERGE (c:Class {pg_id: $pg_id})
                SET c.class_name = $class_name,
                    c.grade = $grade
                MERGE (root)-[:HAS_CLASS]->(c)
                """,
                pg_id=pg_class["class_id"],
                class_name=pg_class["name"] or f"Lớp {pg_class['grade']}",
                grade=pg_class["grade"],
            )

    async def _neo4j_sync_subject(self, driver: AsyncDriver, pg_subject: asyncpg.Record) -> None:
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT c.* FROM class c
                JOIN class_subject cs ON cs.class_id = c.class_id
                WHERE cs.subject_id = $1
                """,
                pg_subject["subject_id"],
            )
        async with driver.session(database=settings.NEO4J_DATABASE) as session:
            await session.run(
                """
                MERGE (s:Subject {pg_id: $pg_id})
                SET s.subject_name = $subject_name,
                    s.description = $description
                """,
                pg_id=pg_subject["subject_id"],
                subject_name=pg_subject["name"],
                description=pg_subject["description"],
            )
            for pg_class in rows:
                await self._neo4j_sync_class(driver, pg_class)
                await session.run(
                    """
                    MATCH (c:Class {pg_id: $class_id}), (s:Subject {pg_id: $subject_id})
                    MERGE (c)-[:HAS_SUBJECT]->(s)
                    """,
                    class_id=pg_class["class_id"], subject_id=pg_subject["subject_id"],
                )

    async def _neo4j_sync_topic(self, driver: AsyncDriver, pg_topic: asyncpg.Record) -> None:
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            pg_subject = await conn.fetchrow("SELECT * FROM subject WHERE subject_id = $1", pg_topic["subject_id"])
        if pg_subject:
            await self._neo4j_sync_subject(driver, pg_subject)
        async with driver.session(database=settings.NEO4J_DATABASE) as session:
            await session.run(
                """
                MERGE (t:Topic {pg_id: $pg_id})
                SET t.topic_name = $topic_name,
                    t.topicNumber = $topic_number,
                    t.description = $description
                WITH t
                MATCH (s:Subject {pg_id: $subject_id})
                MERGE (s)-[:HAS_TOPIC]->(t)
                """,
                pg_id=pg_topic["topic_id"],
                topic_name=pg_topic["name"],
                topic_number=pg_topic["topic_number"],
                description=pg_topic["description"],
                subject_id=pg_topic["subject_id"],
            )

    async def _neo4j_sync_concept(self, driver: AsyncDriver, pg_concept: asyncpg.Record) -> None:
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            pg_topic = await conn.fetchrow("SELECT * FROM topic WHERE topic_id = $1", pg_concept["topic_id"])
        if pg_topic:
            await self._neo4j_sync_topic(driver, pg_topic)
        async with driver.session(database=settings.NEO4J_DATABASE) as session:
            await session.run(
                """
                MERGE (c:Concept {pg_id: $pg_id})
                SET c.concept_name = $concept_name,
                    c.conceptNumber = $concept_number,
                    c.definition = $definition
                WITH c
                MATCH (t:Topic {pg_id: $topic_id})
                MERGE (t)-[:HAS_CONCEPT]->(c)
                """,
                pg_id=pg_concept["concept_id"],
                concept_name=pg_concept["name"],
                concept_number=pg_concept["concept_number"],
                definition=pg_concept["definition"],
                topic_id=pg_concept["topic_id"],
            )

    async def _neo4j_sync_document(self, driver: AsyncDriver, pg_document: asyncpg.Record) -> None:
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            concept_rows = await conn.fetch(
                """
                SELECT c.* FROM concept c
                JOIN doc_concept dc ON dc.concept_id = c.concept_id
                WHERE dc.document_id = $1
                """,
                pg_document["document_id"],
            )
        for pg_concept in concept_rows:
            await self._neo4j_sync_concept(driver, pg_concept)
        async with driver.session(database=settings.NEO4J_DATABASE) as session:
            await session.run(
                """
                MERGE (d:Document {pg_id: $pg_id})
                SET d.document_name = $document_name,
                    d.description = $description,
                    d.status = $status
                """,
                pg_id=pg_document["document_id"],
                document_name=pg_document["title"],
                description=pg_document["description"],
                status=pg_document["status"],
            )
            for pg_concept in concept_rows:
                await session.run(
                    """
                    MATCH (c:Concept {pg_id: $concept_id}), (d:Document {pg_id: $document_id})
                    MERGE (c)-[:HAS_DOCUMENT]->(d)
                    """,
                    document_id=pg_document["document_id"], concept_id=pg_concept["concept_id"],
                )

            # Keep keysearch as Keyword nodes, not as a property on Document.
            for keyword in _split_keywords(pg_document.get("keysearch")):
                await session.run(
                    """
                    MATCH (d:Document {pg_id: $document_id})
                    MERGE (k:Keyword {keyword_slug: $keyword_slug})
                    SET k.keyword_name = $keyword_name
                    MERGE (d)-[:HAS_KEYWORD]->(k)
                    """,
                    document_id=pg_document["document_id"],
                    keyword_slug=keyword["keyword_slug"],
                    keyword_name=keyword["keyword_name"],
                )
    # ---------- Public sync methods ----------

    async def sync_class(self, map_id: str) -> dict[str, Any]:
        await self.ensure_targets_ready()
        doc = await self.classes.find_by_map_id(map_id)
        if not doc:
            raise ValueError("Class not found in MongoDB")
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            pg_row = await self._pg_upsert_class(conn, doc)
        driver = get_neo4j_driver()
        await self._neo4j_sync_class(driver, pg_row)
        return {"entity": "class", "map_id": map_id, "mongo_id": _mongo_id(doc), "pg_id": pg_row["class_id"]}

    async def sync_subject(self, map_id: str) -> dict[str, Any]:
        await self.ensure_targets_ready()
        doc = await self.subjects.find_by_map_id(map_id)
        if not doc:
            raise ValueError("Subject not found in MongoDB")
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            pg_row = await self._pg_upsert_subject(conn, doc)
        driver = get_neo4j_driver()
        await self._neo4j_sync_subject(driver, pg_row)
        return {"entity": "subject", "map_id": map_id, "mongo_id": _mongo_id(doc), "pg_id": pg_row["subject_id"]}

    async def sync_topic(self, map_id: str) -> dict[str, Any]:
        await self.ensure_targets_ready()
        doc = await self.topics.find_by_map_id(map_id)
        if not doc:
            raise ValueError("Topic not found in MongoDB")
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            pg_row = await self._pg_upsert_topic(conn, doc)
        driver = get_neo4j_driver()
        await self._neo4j_sync_topic(driver, pg_row)
        return {"entity": "topic", "map_id": map_id, "mongo_id": _mongo_id(doc), "pg_id": pg_row["topic_id"]}

    async def sync_concept(self, map_id: str) -> dict[str, Any]:
        await self.ensure_targets_ready()
        doc = await self.concepts.find_by_map_id(map_id)
        if not doc:
            raise ValueError("Concept not found in MongoDB")
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            pg_row = await self._pg_upsert_concept(conn, doc)
        driver = get_neo4j_driver()
        await self._neo4j_sync_concept(driver, pg_row)
        return {"entity": "concept", "map_id": map_id, "mongo_id": _mongo_id(doc), "pg_id": pg_row["concept_id"]}

    async def sync_user(self, map_id: str) -> dict[str, Any]:
        await self.ensure_targets_ready()
        doc = await self.users.find_by_map_id(map_id)
        if not doc:
            raise ValueError("User not found in MongoDB")
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            pg_row = await self._pg_upsert_user(conn, doc)
        # Current light KG does not create User nodes.
        return {"entity": "user", "map_id": map_id, "mongo_id": _mongo_id(doc), "pg_id": pg_row["user_id"]}

    async def sync_document(self, map_id: str) -> dict[str, Any]:
        await self.ensure_targets_ready()
        doc = await self.documents.find_by_map_id(map_id)
        if not doc:
            raise ValueError("Document not found in MongoDB")
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            pg_row = await self._pg_upsert_document(conn, doc)
        driver = get_neo4j_driver()
        await self._neo4j_sync_document(driver, pg_row)
        return {"entity": "document", "map_id": map_id, "mongo_id": _mongo_id(doc), "pg_id": pg_row["document_id"]}

    async def sync_all(self) -> dict[str, Any]:
        await self.ensure_targets_ready()
        summary: dict[str, list[dict[str, Any]]] = {
            "classes": [],
            "users": [],
            "subjects": [],
            "topics": [],
            "concepts": [],
            "documents": [],
        }
        for doc in await self.classes.find_many(limit=10000):
            summary["classes"].append(await self.sync_class(doc["map_id"]))
        for doc in await self.users.find_many(limit=10000):
            summary["users"].append(await self.sync_user(doc["map_id"]))
        for doc in await self.subjects.find_many(limit=10000):
            summary["subjects"].append(await self.sync_subject(doc["map_id"]))
        for doc in await self.topics.find_many(limit=10000):
            summary["topics"].append(await self.sync_topic(doc["map_id"]))
        for doc in await self.concepts.find_many(limit=10000):
            summary["concepts"].append(await self.sync_concept(doc["map_id"]))
        for doc in await self.documents.find_many(limit=10000):
            summary["documents"].append(await self.sync_document(doc["map_id"]))
        return {"ok": True, "summary": summary}

    async def sync_entity(self, entity: str, map_id: str) -> dict[str, Any]:
        if entity == "classes":
            return await self.sync_class(map_id)
        if entity == "users":
            return await self.sync_user(map_id)
        if entity == "subjects":
            return await self.sync_subject(map_id)
        if entity == "topics":
            return await self.sync_topic(map_id)
        if entity == "concepts":
            return await self.sync_concept(map_id)
        if entity == "documents":
            return await self.sync_document(map_id)
        raise ValueError("entity must be one of: classes, users, subjects, topics, concepts, documents")


async def safe_auto_sync(entity: str, map_id: str) -> dict[str, Any] | None:
    """Best-effort sync after create/upload.

    It should not break MongoDB/Google Drive upload if PostgreSQL or Neo4j is temporarily offline.
    The user can call POST /api/sync/all later to backfill.
    """
    if not settings.AUTO_SYNC_ENABLED:
        return None
    try:
        return await SyncService().sync_entity(entity, map_id)
    except Exception as exc:
        return {"ok": False, "entity": entity, "map_id": map_id, "error": str(exc)}
