import re
from typing import Any

import asyncpg

from app.core.config import settings

_pg_pool: asyncpg.Pool | None = None


def _quote_ident(identifier: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", identifier):
        raise ValueError(f"Invalid PostgreSQL identifier: {identifier!r}")
    return f'"{identifier}"'


SCHEMA_SQL = """
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE OR REPLACE FUNCTION set_updated_at()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = CURRENT_TIMESTAMP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TABLE IF NOT EXISTS class (
    class_id BIGSERIAL PRIMARY KEY,
    mongo_id TEXT UNIQUE,
    grade INTEGER NOT NULL,
    name VARCHAR(255),
    section VARCHAR(100),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_class_grade_section UNIQUE (grade, section)
);

CREATE TABLE IF NOT EXISTS subject (
    subject_id BIGSERIAL PRIMARY KEY,
    mongo_id TEXT UNIQUE,
    name VARCHAR(255) NOT NULL UNIQUE,
    description TEXT,
    file_path TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS typedoc (
    typedoc_id BIGSERIAL PRIMARY KEY,
    code VARCHAR(50) UNIQUE,
    name VARCHAR(255) NOT NULL UNIQUE,
    description TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS topic (
    topic_id BIGSERIAL PRIMARY KEY,
    mongo_id TEXT UNIQUE,
    subject_id BIGINT NOT NULL,
    name VARCHAR(255) NOT NULL,
    description TEXT,
    topic_number INTEGER,
    period_count INTEGER,
    file_path TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_topic_subject FOREIGN KEY (subject_id) REFERENCES subject(subject_id) ON DELETE CASCADE,
    CONSTRAINT uq_topic_subject_name UNIQUE (subject_id, name)
);

CREATE TABLE IF NOT EXISTS concept (
    concept_id BIGSERIAL PRIMARY KEY,
    mongo_id TEXT UNIQUE,
    topic_id BIGINT NOT NULL,
    name VARCHAR(255) NOT NULL,
    definition TEXT,
    concept_number INTEGER,
    file_path TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_concept_topic FOREIGN KEY (topic_id) REFERENCES topic(topic_id) ON DELETE CASCADE,
    CONSTRAINT uq_concept_topic_name UNIQUE (topic_id, name)
);

CREATE TABLE IF NOT EXISTS roles (
    role_id BIGSERIAL PRIMARY KEY,
    code VARCHAR(50) UNIQUE,
    name VARCHAR(100) NOT NULL UNIQUE,
    description TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS app_user (
    user_id BIGSERIAL PRIMARY KEY,
    mongo_id TEXT UNIQUE,
    name VARCHAR(255) NOT NULL,
    email VARCHAR(255) UNIQUE,
    gender VARCHAR(50),
    address TEXT,
    birth_date DATE,
    role_id BIGINT,
    avatar_image TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_user_role FOREIGN KEY (role_id) REFERENCES roles(role_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS document (
    document_id BIGSERIAL PRIMARY KEY,
    mongo_id TEXT UNIQUE,
    title VARCHAR(500) NOT NULL,
    description TEXT,
    keysearch TEXT,
    status VARCHAR(50) DEFAULT 'draft',
    created_by BIGINT,
    updated_by BIGINT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_document_created_by FOREIGN KEY (created_by) REFERENCES app_user(user_id) ON DELETE SET NULL,
    CONSTRAINT fk_document_updated_by FOREIGN KEY (updated_by) REFERENCES app_user(user_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS class_subject (
    class_id BIGINT NOT NULL,
    subject_id BIGINT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (class_id, subject_id),
    CONSTRAINT fk_class_subject_class FOREIGN KEY (class_id) REFERENCES class(class_id) ON DELETE CASCADE,
    CONSTRAINT fk_class_subject_subject FOREIGN KEY (subject_id) REFERENCES subject(subject_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS doc_concept (
    concept_id BIGINT NOT NULL,
    document_id BIGINT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (concept_id, document_id),
    CONSTRAINT fk_doc_concept_concept FOREIGN KEY (concept_id) REFERENCES concept(concept_id) ON DELETE CASCADE,
    CONSTRAINT fk_doc_concept_document FOREIGN KEY (document_id) REFERENCES document(document_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS doc_type (
    document_id BIGINT NOT NULL,
    typedoc_id BIGINT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (document_id, typedoc_id),
    CONSTRAINT fk_doc_type_document FOREIGN KEY (document_id) REFERENCES document(document_id) ON DELETE CASCADE,
    CONSTRAINT fk_doc_type_typedoc FOREIGN KEY (typedoc_id) REFERENCES typedoc(typedoc_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS log (
    log_id BIGSERIAL PRIMARY KEY,
    user_id BIGINT,
    document_id BIGINT,
    action VARCHAR(100) NOT NULL,
    description TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_log_user FOREIGN KEY (user_id) REFERENCES app_user(user_id) ON DELETE SET NULL,
    CONSTRAINT fk_log_document FOREIGN KEY (document_id) REFERENCES document(document_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_topic_subject_id ON topic(subject_id);
CREATE INDEX IF NOT EXISTS idx_concept_topic_id ON concept(topic_id);
CREATE INDEX IF NOT EXISTS idx_document_status ON document(status);
CREATE INDEX IF NOT EXISTS idx_log_user_id ON log(user_id);
CREATE INDEX IF NOT EXISTS idx_log_document_id ON log(document_id);
"""

# Migration block for databases that were created by older project versions.
# - mongo_map_id was the old, wrong name and stored Mongo map_id.
# - mongo_id is now the MongoDB ObjectId string.
# - document.topic_id, document.file_path, document.mongo_metadata_id are no longer used.
MIGRATION_SQL = """
ALTER TABLE IF EXISTS class ADD COLUMN IF NOT EXISTS mongo_id TEXT;
ALTER TABLE IF EXISTS subject ADD COLUMN IF NOT EXISTS mongo_id TEXT;
ALTER TABLE IF EXISTS topic ADD COLUMN IF NOT EXISTS mongo_id TEXT;
ALTER TABLE IF EXISTS concept ADD COLUMN IF NOT EXISTS mongo_id TEXT;
ALTER TABLE IF EXISTS document ADD COLUMN IF NOT EXISTS mongo_id TEXT;
ALTER TABLE IF EXISTS app_user ADD COLUMN IF NOT EXISTS mongo_id TEXT;

DROP INDEX IF EXISTS idx_document_topic_id;
DROP INDEX IF EXISTS idx_document_mongo_metadata_id;
ALTER TABLE IF EXISTS document DROP CONSTRAINT IF EXISTS fk_document_topic;
ALTER TABLE IF EXISTS document DROP COLUMN IF EXISTS topic_id;
ALTER TABLE IF EXISTS document DROP COLUMN IF EXISTS file_path;
ALTER TABLE IF EXISTS document DROP COLUMN IF EXISTS mongo_metadata_id;

ALTER TABLE IF EXISTS class DROP COLUMN IF EXISTS mongo_map_id;
ALTER TABLE IF EXISTS subject DROP COLUMN IF EXISTS mongo_map_id;
ALTER TABLE IF EXISTS topic DROP COLUMN IF EXISTS mongo_map_id;
ALTER TABLE IF EXISTS concept DROP COLUMN IF EXISTS mongo_map_id;
ALTER TABLE IF EXISTS document DROP COLUMN IF EXISTS mongo_map_id;
ALTER TABLE IF EXISTS app_user DROP COLUMN IF EXISTS mongo_map_id;

CREATE UNIQUE INDEX IF NOT EXISTS uq_class_mongo_id ON class(mongo_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_subject_mongo_id ON subject(mongo_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_topic_mongo_id ON topic(mongo_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_concept_mongo_id ON concept(mongo_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_document_mongo_id ON document(mongo_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_app_user_mongo_id ON app_user(mongo_id);
"""

# For older PostgreSQL versions, keep trigger creation idempotent via DO blocks.
TRIGGER_SQL = """
DO $$ BEGIN
    CREATE TRIGGER trg_subject_updated_at BEFORE UPDATE ON subject FOR EACH ROW EXECUTE FUNCTION set_updated_at();
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN
    CREATE TRIGGER trg_class_updated_at BEFORE UPDATE ON class FOR EACH ROW EXECUTE FUNCTION set_updated_at();
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN
    CREATE TRIGGER trg_typedoc_updated_at BEFORE UPDATE ON typedoc FOR EACH ROW EXECUTE FUNCTION set_updated_at();
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN
    CREATE TRIGGER trg_topic_updated_at BEFORE UPDATE ON topic FOR EACH ROW EXECUTE FUNCTION set_updated_at();
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN
    CREATE TRIGGER trg_concept_updated_at BEFORE UPDATE ON concept FOR EACH ROW EXECUTE FUNCTION set_updated_at();
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN
    CREATE TRIGGER trg_roles_updated_at BEFORE UPDATE ON roles FOR EACH ROW EXECUTE FUNCTION set_updated_at();
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN
    CREATE TRIGGER trg_app_user_updated_at BEFORE UPDATE ON app_user FOR EACH ROW EXECUTE FUNCTION set_updated_at();
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN
    CREATE TRIGGER trg_document_updated_at BEFORE UPDATE ON document FOR EACH ROW EXECUTE FUNCTION set_updated_at();
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN
    CREATE TRIGGER trg_class_subject_updated_at BEFORE UPDATE ON class_subject FOR EACH ROW EXECUTE FUNCTION set_updated_at();
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN
    CREATE TRIGGER trg_doc_concept_updated_at BEFORE UPDATE ON doc_concept FOR EACH ROW EXECUTE FUNCTION set_updated_at();
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN
    CREATE TRIGGER trg_doc_type_updated_at BEFORE UPDATE ON doc_type FOR EACH ROW EXECUTE FUNCTION set_updated_at();
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN
    CREATE TRIGGER trg_log_updated_at BEFORE UPDATE ON log FOR EACH ROW EXECUTE FUNCTION set_updated_at();
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
"""


async def ensure_postgres_database() -> None:
    conn = await asyncpg.connect(settings.postgres_admin_dsn)
    try:
        exists = await conn.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1",
            settings.POSTGRES_DB,
        )
        if not exists:
            await conn.execute(f"CREATE DATABASE {_quote_ident(settings.POSTGRES_DB)}")
    finally:
        await conn.close()


async def get_pg_pool() -> asyncpg.Pool:
    global _pg_pool
    if _pg_pool is None:
        _pg_pool = await asyncpg.create_pool(settings.postgres_dsn, min_size=1, max_size=10)
    return _pg_pool


async def ensure_postgres_ready() -> None:
    await ensure_postgres_database()
    pool = await get_pg_pool()
    async with pool.acquire() as conn:
        await conn.execute(SCHEMA_SQL)
        await conn.execute(MIGRATION_SQL)
        await conn.execute(TRIGGER_SQL)


async def close_pg_pool() -> None:
    global _pg_pool
    if _pg_pool is not None:
        await _pg_pool.close()
        _pg_pool = None


async def postgres_health() -> dict[str, Any]:
    try:
        await ensure_postgres_ready()
        pool = await get_pg_pool()
        async with pool.acquire() as conn:
            value = await conn.fetchval("SELECT 1")
        return {"ok": value == 1, "database": settings.POSTGRES_DB}
    except Exception as exc:  # pragma: no cover - health response path
        return {"ok": False, "database": settings.POSTGRES_DB, "error": str(exc)}
