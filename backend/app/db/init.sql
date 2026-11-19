-- AegisFlow PostgreSQL 初始化 DDL
-- 由 docker-entrypoint-initdb.d 首启自动执行（PostgreSQL 容器首次初始化数据目录时运行一次）。
-- 逐字对应 docs/contracts/DATA_MODEL.md §1，字段名 / 类型 / CHECK 约束 / 默认值 / 外键与索引均不得改动。

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- 1. 行业场景配置表
CREATE TABLE IF NOT EXISTS domains (
    domain_id       VARCHAR(64) PRIMARY KEY,
    display_name    VARCHAR(128) NOT NULL,
    description     TEXT NOT NULL,
    system_prefix   TEXT NOT NULL,
    mcp_endpoint    VARCHAR(255) NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 2. 会话主表（与 LangGraph thread_id 一一对应）
CREATE TABLE IF NOT EXISTS sessions (
    thread_id       VARCHAR(128) PRIMARY KEY,
    domain_id       VARCHAR(64) NOT NULL REFERENCES domains(domain_id),
    title           VARCHAR(255) NOT NULL DEFAULT 'New Session',
    status          VARCHAR(32) NOT NULL DEFAULT 'ACTIVE', -- ACTIVE | INTERRUPTED | COMPLETED | FAILED
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 3. 双时态 + 易变度分层记忆表
CREATE TABLE IF NOT EXISTS memories (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    domain_id       VARCHAR(64) NOT NULL REFERENCES domains(domain_id),
    entity_key      VARCHAR(128) NOT NULL,
    volatility      VARCHAR(16) NOT NULL CHECK (volatility IN ('PERSISTENT', 'EVOLVING')),
    content         TEXT NOT NULL,
    embedding       vector(1536) NOT NULL,
    content_tsv     tsvector GENERATED ALWAYS AS (to_tsvector('simple', content)) STORED,
    valid_from      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    valid_to        TIMESTAMPTZ,
    ingested_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    superseded_by   UUID REFERENCES memories(id),
    source_thread   VARCHAR(128)
);

CREATE INDEX IF NOT EXISTS idx_memories_domain_entity ON memories (domain_id, entity_key);
CREATE INDEX IF NOT EXISTS idx_memories_valid_window ON memories (domain_id, valid_from, valid_to);
CREATE INDEX IF NOT EXISTS idx_memories_tsv ON memories USING GIN (content_tsv);
CREATE INDEX IF NOT EXISTS idx_memories_embedding ON memories USING hnsw (embedding vector_cosine_ops);

-- 4. 知识库父文档与子切片表（Parent-Child RAG）
CREATE TABLE IF NOT EXISTS knowledge_documents (
    doc_id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    domain_id       VARCHAR(64) NOT NULL REFERENCES domains(domain_id),
    filename        VARCHAR(255) NOT NULL,
    raw_markdown    TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS knowledge_chunks (
    chunk_id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    doc_id          UUID NOT NULL REFERENCES knowledge_documents(doc_id) ON DELETE CASCADE,
    domain_id       VARCHAR(64) NOT NULL,
    parent_content  TEXT NOT NULL,
    child_content   TEXT NOT NULL,
    embedding       vector(1536) NOT NULL,
    child_tsv       tsvector GENERATED ALWAYS AS (to_tsvector('simple', child_content)) STORED,
    metadata_json   JSONB NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_chunks_domain ON knowledge_chunks (domain_id);
CREATE INDEX IF NOT EXISTS idx_chunks_tsv ON knowledge_chunks USING GIN (child_tsv);
CREATE INDEX IF NOT EXISTS idx_chunks_embedding ON knowledge_chunks USING hnsw (embedding vector_cosine_ops);

-- 5. Saga 事务与步骤补偿表
CREATE TABLE IF NOT EXISTS saga_transactions (
    tx_id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    thread_id       VARCHAR(128) NOT NULL REFERENCES sessions(thread_id),
    domain_id       VARCHAR(64) NOT NULL,
    status          VARCHAR(32) NOT NULL CHECK (status IN ('RUNNING', 'COMMITTED', 'COMPENSATING', 'ROLLED_BACK', 'FAILED')),
    error_message   TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS saga_steps (
    step_id         BIGSERIAL PRIMARY KEY,
    tx_id           UUID NOT NULL REFERENCES saga_transactions(tx_id) ON DELETE CASCADE,
    step_order      INT NOT NULL,
    tool_name       VARCHAR(128) NOT NULL,
    args_json       JSONB NOT NULL,
    result_json     JSONB,
    compensate_tool VARCHAR(128),
    compensate_args JSONB,
    status          VARCHAR(32) NOT NULL CHECK (status IN ('EXECUTED', 'COMPENSATED', 'COMPENSATE_FAILED')),
    executed_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 6. 可逆上下文大对象表（Pointer Compaction）
CREATE TABLE IF NOT EXISTS artifact_blobs (
    blob_id           VARCHAR(64) PRIMARY KEY,
    thread_id         VARCHAR(128) NOT NULL REFERENCES sessions(thread_id),
    source_tool       VARCHAR(128) NOT NULL,
    summary_text      TEXT NOT NULL,
    raw_content       TEXT NOT NULL,
    raw_tokens        INT NOT NULL,
    compressed_tokens INT NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 7. 运行轨迹与评测记录表
CREATE TABLE IF NOT EXISTS run_traces (
    trace_id          BIGSERIAL PRIMARY KEY,
    thread_id         VARCHAR(128) NOT NULL REFERENCES sessions(thread_id),
    checkpoint_id     VARCHAR(128),
    node_name         VARCHAR(64) NOT NULL,
    event_type        VARCHAR(64) NOT NULL,
    payload_json      JSONB NOT NULL,
    latency_ms        INT NOT NULL DEFAULT 0,
    prompt_tokens     INT NOT NULL DEFAULT 0,
    cached_tokens     INT NOT NULL DEFAULT 0,
    completion_tokens INT NOT NULL DEFAULT 0,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS eval_runs (
    run_id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    domain_id         VARCHAR(64) NOT NULL,
    total_cases       INT NOT NULL,
    metrics_json      JSONB NOT NULL,
    details_json      JSONB NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
