> 类型：契约
> 读者：改 PostgreSQL 表结构、索引、Redis key 或原子脚本的工程师与编码助手
> 真源：backend/app/db/init.sql、backend/app/db/postgres.py、backend/app/db/redis_client.py、backend/app/runtime.py 与 backend/tests/test_stage1_infra.py
> 更新触发：改 DDL、索引、schema 划分、Redis key 模板、TTL 或 Lua 脚本时同批修改
> 规模上限：300

# AegisFlow 数据模型与缓存契约（DATA_MODEL）

## 范围

本契约锁定 AegisFlow 的持久化事实：PostgreSQL（pgvector）public schema 的十张业务表、扩展与索引，LangGraph Checkpointer 所在 schema，以及 Redis key 模板、TTL、原子操作与当前调用面。REST/SSE 行为见 [API_SSE](API_SSE.md)，引擎算法与图行为见 [SPEC](SPEC.md)。

## 条款

## 1 PostgreSQL 初始化 DDL（`backend/app/db/init.sql`）

```sql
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
```

**Checkpointer 表独立存放**：应用启动时先 `CREATE SCHEMA IF NOT EXISTS langgraph`，再用 `search_path=langgraph,public` 的连接池执行 `AsyncPostgresSaver.setup()`；`checkpoints`、`checkpoint_blobs`、`checkpoint_writes`、`checkpoint_migrations` 四张表因此落在 `langgraph` schema，`public` 始终只含上面十张业务表。Fork 克隆检查点的 SQL 在事务内先 `SET LOCAL search_path TO langgraph, public`。

## 2 Redis Key 与原子操作规范

| 功能 | Key 模板 | TTL | 原子实现要求 |
| --- | --- | --- | --- |
| 写工具分布式锁 | `aegis:lock:{domain_id}:{entity_key}` | 30s | `SET key token NX EX 30`；释放用 Lua 先比对 `token` 再 `DEL`；未抢到返回 `None`（映射 `LOCK_CONFLICT`） |
| 滑动窗口限流 | `aegis:rl:{client_id}` | 60s | 用 Redis 服务端时间；`ZREMRANGEBYSCORE` 清窗口外记录 → `ZCARD` 判是否达到 `RATE_LIMIT_RPM` → `ZADD` 并 `EXPIRE`；成员值带 uuid 后缀防同微秒去重 |
| 语义查询缓存 | `aegis:cache:{domain_id}:{sha256}` | 600s | 仅限纯只读问答；摘要同时计入 `domain_id`；同域 memories 写入或 knowledge 更新后 `INCR aegis:ver:{domain_id}` 批量失效，条目内嵌版本号校验 |
| SSE 事件缓冲 | `aegis:stream:{thread_id}` | 3600s | Lua 取服务端时间生成严格单调的 entry id 并 `XADD`（字段 `event`、`data`、`id`）；`id` 即 SSE 的 `id:`，供 `Last-Event-ID` 补发（`XRANGE` 严格大于） |

当前调用面：后端在 `/chat/stream` 与 `/resume` 入口按 `X-Client-Id` 或来源 IP 限流，写工具的锁在 `SagaCoordinator` 内获取与释放，SSE 缓冲由每次运行写入。语义查询缓存与 `Last-Event-ID` 补发目前在 `redis_client.py` 及单测中成立，图编排尚未读写缓存，HTTP 入口也从当次流末尾读起（见 [API_SSE](API_SSE.md)）。

## 验收

- [ ] `backend/.venv/bin/pytest backend/tests/test_stage1_infra.py -q` 通过：public schema 的业务表、扩展、索引，以及锁、限流、缓存失效和 SSE entry id 语义与本文一致。
- [ ] `docker exec aegisflow-postgres psql -U aegis -d aegisflow -c '\dt public.*'` 列出的业务表与 `backend/app/db/init.sql` 完全对应，`\dx` 可见 `vector`。
