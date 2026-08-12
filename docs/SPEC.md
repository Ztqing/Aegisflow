# AegisFlow 完整工程开发方案书（AI 编码执行规范）

本文档为 **AegisFlow** 系统的唯一权威开发规范（Spec-Driven Development），面向 AI 编程助手（Cursor / Claude Code / Codex 等）直接执行实现。所有技术栈、目录结构、数据表结构、接口契约、核心算法与验收标准均已唯一锁定，**实现时不得擅自更换框架、省略表字段或弱化约束**。

## 1. 系统目标与边界

AegisFlow 是一个基于 **FastAPI + LangGraph 1.0 + PostgreSQL (pgvector) + Redis + MCP + React Monorepo** 构建的高可靠通用多智能体运行时系统，核心实现以下四大能力：

1. **双时态与易变度分层记忆引擎**：支持事实有效期追踪、持久事实与易变事实分层、冲突版本链覆盖及历史时间点回溯查询。

2. **确定性前置护栏与 Saga 补偿事务引擎**：在工具执行层强制校验前置只读依赖；对可逆写操作记录补偿日志并在失败时逆序回滚；对不可逆操作挂起状态机并触发人工预演审批（HITL）。

3. **KV-Cache 友好与可逆指针上下文中间件**：保持静态系统前缀与工具定义字节级稳定；将超长工具观测落盘存储并替换为可逆指针摘要；保留失败调用轨迹。

4. **多端解耦前端与 MCP 行业插件**：通过 Monorepo 抽离无 DOM 依赖的 `agent-sdk`，首批交付 Web 控制台，并内置 `it_ops` 与 `industrial_scada` 两套标准 MCP Server 验证零代码跨场景泛化。

## 2. 锁定技术栈与版本要求

| 模块 | 锁定技术栈 | 最低版本 / 镜像 | 
| ----- | ----- | ----- | 
| **包管理与 Monorepo** | `pnpm workspace` | `pnpm >= 9.0`, `Node.js >= 20` | 
| **前端 SDK** | TypeScript + Zustand | `typescript >= 5.5`, `zustand >= 5.0` | 
| **前端 Web 控制台** | React + Vite + Tailwind CSS + Lucide + Recharts | `react >= 18.3`, `vite >= 6.0`, `tailwindcss >= 3.4` | 
| **后端运行时** | Python + FastAPI + Uvicorn + Pydantic v2 | `Python >= 3.11`, `fastapi >= 0.115`, `pydantic >= 2.9` | 
| **智能体编排** | LangGraph + Postgres Checkpointer + OpenAI SDK | `langgraph >= 1.0`, `langgraph-checkpoint-postgres >= 2.0`, `langchain-openai >= 0.3` | 
| **工具协议** | Official Python MCP SDK (Streamable HTTP / SSE) | `mcp >= 1.2` | 
| **主数据库与向量库** | PostgreSQL + `pgvector` + SQLAlchemy Async + `asyncpg` | `pgvector/pgvector:pg16`, `sqlalchemy >= 2.0` | 
| **缓存与锁** | Redis + `redis-py` Async | `redis:7-alpine`, `redis >= 5.2` | 
| **分词与评测** | `tiktoken` + `pytest` + `pytest-asyncio` + `httpx` | `tiktoken >= 0.8`, `pytest >= 8.0` | 
| **容器编排** | Docker Compose v2 | `docker compose` | 

**模型接口约定**：所有 LLM 与 Embedding 调用必须通过 OpenAI 兼容协议配置，支持通过环境变量切换 OpenAI / DeepSeek / Qwen / vLLM。

## 3. Monorepo 目录结构规范

严格按以下目录创建文件：

```
aegisflow/
├── .env.example
├── docker-compose.yml
├── pnpm-workspace.yaml
├── package.json
├── packages/
│   └── agent-sdk/
│       ├── package.json
│       ├── tsconfig.json
│       └── src/
│           ├── types.ts                  # 前后端共享的 SSE 事件、Trace、Memory、Saga、HITL 类型
│           ├── sseClient.ts              # 基于 fetch ReadableStream 的 SSE 解析器与断线重连
│           ├── apiClient.ts              # REST API 封装（resume / fork / memories / evals / domains）
│           └── store.ts                  # Zustand 状态机（无任何浏览器 DOM 依赖）
├── apps/
│   └── web/
│       ├── package.json
│       ├── vite.config.ts
│       ├── tailwind.config.ts
│       └── src/
│           ├── main.tsx
│           ├── App.tsx                   # 顶部场景切换栏 + 左右分栏工作台布局
│           └── components/
│               ├── ChatWorkspace.tsx     # 流式对话、工具调用摘要、动态 UI 卡片
│               ├── HitlApprovalCard.tsx  # 不可逆高危操作影响面 Diff 与可编辑参数审批卡
│               ├── TraceSagaPanel.tsx    # LangGraph 节点轨迹树、Saga 回滚高亮、Fork 重放按钮
│               ├── MemoryTimeline.tsx    # 双时态记忆时间轴、版本链 Diff 与时间点查询器
│               └── ContextEvalBoard.tsx  # 上下文压缩率、估算缓存命中率与离线评测跑分看板
├── backend/
│   ├── pyproject.toml
│   ├── Dockerfile
│   ├── app/
│   │   ├── main.py                       # FastAPI 入口、生命周期管理（建表、Checkpointer、MCP 连接）
│   │   ├── config.py                     # Pydantic Settings 环境变量配置
│   │   ├── db/
│   │   │   ├── init.sql                  # 完整 PostgreSQL 初始化 DDL
│   │   │   ├── postgres.py               # AsyncSession 与连接池管理
│   │   │   └── redis_client.py           # 分布式锁、滑动窗口限流、语义缓存、SSE Stream
│   │   ├── core/
│   │   │   ├── memory/
│   │   │   │   ├── schemas.py            # MemoryItem / ExtractionResult / QueryParams
│   │   │   │   └── engine.py             # 双时态抽取、冲突版本链覆盖、RRF 混合检索
│   │   │   ├── saga/
│   │   │   │   ├── policy.py             # ToolPolicy 契约与确定性前置条件校验器
│   │   │   │   └── coordinator.py        # Saga 事务压栈、LIFO 自动逆序补偿回滚
│   │   │   ├── context/
│   │   │   │   ├── manager.py            # 稳定前缀组装、确定性 JSON 排序、工具掩码
│   │   │   │   └── compactor.py          # 超长观测落盘 artifact_blobs 与可逆指针摘要
│   │   │   ├── ingestion/
│   │   │   │   └── pipeline.py           # Markdown/文本父子文档切分与混合入库
│   │   │   └── graph/
│   │   │       ├── state.py              # LangGraph AgentState 定义
│   │   │       └── builder.py            # StateGraph 节点、条件边、interrupt() 与 Fork 逻辑
│   │   ├── mcp_client/
│   │   │   └── registry.py               # MCP Server 连接池、工具发现、重试与熔断封装
│   │   ├── api/
│   │   │   ├── chat.py                   # /chat/stream, /chat/{thread_id}/resume, /fork, /trace
│   │   │   ├── memory.py                 # /memories, /memories/{entity_key}/timeline
│   │   │   ├── knowledge.py              # /knowledge/upload, /knowledge/search
│   │   │   ├── domains.py                # /domains, /domains/{domain_id}/tools
│   │   │   └── evals.py                  # /evals/run, /evals/latest
│   │   └── seed/
│   │       └── bootstrap.py              # 启动时幂等写入演示用记忆与 SOP 知识库
│   └── tests/
│       ├── test_memory_bitemporal.py
│       ├── test_saga_rollback.py
│       ├── test_context_compaction.py
│       └── test_e2e_workflows.py
├── mcp_servers/
│   ├── it_ops_server/
│   │   ├── Dockerfile
│   │   └── server.py                     # 端口 8101：IT 运维 6 个工具 + 故障注入开关
│   └── industrial_scada_server/
│       ├── Dockerfile
│       └── server.py                     # 端口 8102：矿场/石油 5 个工具 + 传感器状态模拟
└── evals/
    ├── dataset.json                      # 60 条跨场景黄金测试集（冲突/回滚/拦截/压缩/RAG）
    └── runner.py                         # 离线自动化评测执行器与指标写入

```

## 4. 环境配置与容器编排规范

### 4.1 环境变量（`.env.example`）

```
# LLM 与 Embedding（OpenAI 兼容接口）
OPENAI_API_KEY=sk-your-key
OPENAI_BASE_URL=https://api.openai.com/v1
LLM_MODEL=gpt-4o-mini
EMBEDDING_MODEL=text-embedding-3-small
EMBEDDING_DIM=1536

# 数据库与缓存
DATABASE_URL=postgresql+asyncpg://aegis:aegis_pass@postgres:5432/aegisflow
CHECKPOINTER_DB_URI=postgresql://aegis:aegis_pass@postgres:5432/aegisflow
REDIS_URL=redis://redis:6379/0

# 上下文与安全策略参数
COMPACT_THRESHOLD_TOKENS=800
MAX_AGENT_STEPS=12
RATE_LIMIT_RPM=60
SEMANTIC_CACHE_TTL_SEC=600

# MCP 服务端点
MCP_IT_OPS_URL=http://mcp-it-ops:8101/mcp
MCP_INDUSTRIAL_URL=http://mcp-industrial:8102/mcp

```

### 4.2 容器端口映射（`docker-compose.yml`）

| 服务名 | 镜像 / 构建上下文 | 暴露端口 | 依赖与健康检查 | 
| ----- | ----- | ----- | ----- | 
| `postgres` | `pgvector/pgvector:pg16` | `5432:5432` | `pg_isready -U aegis -d aegisflow`；挂载 `init.sql` 到 `/docker-entrypoint-initdb.d/` | 
| `redis` | `redis:7-alpine` | `6379:6379` | `redis-cli ping` | 
| `mcp-it-ops` | `./mcp_servers/it_ops_server` | `8101:8101` | 无 | 
| `mcp-industrial` | `./mcp_servers/industrial_scada_server` | `8102:8102` | 无 | 
| `backend` | `./backend` | `8000:8000` | 依赖 `postgres`, `redis`, `mcp-it-ops`, `mcp-industrial` 健康后启动 | 
| `web` | `./apps/web` (Vite dev / Nginx prod) | `5173:5173` | 反向代理 `/api` 至 `http://backend:8000` | 

## 5. 数据库与 Redis 详细设计

### 5.1 PostgreSQL 初始化 DDL（`backend/app/db/init.sql`）

```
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

LangGraph Checkpointer 表在 FastAPI `lifespan` 启动时调用 `await AsyncPostgresSaver.from_conn_string(settings.CHECKPOINTER_DB_URI).setup()` 自动创建。

### 5.2 Redis Key 与原子操作规范

| 功能 | Key 模板 | TTL / 过期策略 | 原子实现要求 | 
| ----- | ----- | ----- | ----- | 
| **写工具分布式锁** | `aegis:lock:{domain_id}:{entity_key}` | `30s` | `SET key token NX EX 30`；释放时使用 Lua 脚本校验 `token` 一致后 `DEL` | 
| **滑动窗口限流** | `aegis:rl:{client_id}` | `60s` | `ZREMRANGEBYSCORE` 清理 60s 前记录 → `ZCARD` 判断是否超 `RATE_LIMIT_RPM` → `ZADD` | 
| **语义查询缓存** | `aegis:cache:{domain_id}:{sha256}` | `600s` | 仅对纯只读问答缓存；同一 `domain_id` 发生 `memories` 写入或 `knowledge` 更新时递增 `aegis:ver:{domain_id}` 实现缓存失效 | 
| **SSE 事件缓冲** | `aegis:stream:{thread_id}` | `3600s` | `XADD` 写入序列化事件，支持客户端携带 `Last-Event-ID` 断线补发 | 

## 6. 三大核心引擎算法与契约规范

### 6.1 双时态 + 易变度分层记忆引擎（`backend/app/core/memory/engine.py`）

#### 写入与冲突消解流程（`upsert_memories`）

1. 在每轮对话结束后的 `memory_writer` 节点中，调用 LLM 结构化输出抽取候选事实列表，每条包含：`entity_key`（规范化小写下划线，如 `well_03_pressure_threshold`）、`volatility`（`PERSISTENT` 或 `EVOLVING`）、`content`、`valid_from`（默认当前 UTC 时间）。

2. 为每条候选事实计算 Embedding（维度 `1536`）。

3. 在**单个 PostgreSQL 事务**中查询 `domain_id = :d AND entity_key = :k AND valid_to IS NULL` 的现行记录：

   * 若 `volatility == 'PERSISTENT'`：计算与现行记录的余弦相似度，若 `>= 0.92` 则视为重复事实直接跳过；否则直接插入新记录。

   * 若 `volatility == 'EVOLVING'`：若存在现行记录，调用轻量判断（或当同 `entity_key` 存在活跃 `EVOLVING` 记录时直接判定为状态演进），插入新记录 `new_id`，并执行 `UPDATE memories SET valid_to = :now, superseded_by = :new_id WHERE id = :old_id`。

4. 写入成功后递增 Redis `aegis:ver:{domain_id}`。

#### 检索流程（`retrieve_memories`）

1. 输入参数：`domain_id`, `query`, `as_of: datetime | None = None`, `top_k: int = 5`。

2. 时态过滤条件：

   * 当 `as_of IS NULL`（默认当前查询）：`valid_to IS NULL`。

   * 当 `as_of IS NOT NULL`（历史时间点查询）：`valid_from <= :as_of AND (valid_to IS NULL OR valid_to > :as_of)`。

3. 混合打分公式（RRF，`k = 60`）：

   * 子查询 A：按 `embedding <=> :query_vec` 升序取 Top 20，得 `rank_vec`。

   * 子查询 B：按 `ts_rank(content_tsv, plainto_tsquery('simple', :query))` 降序取 Top 20，得 `rank_fts`。

   * 合并得分：`score = COALESCE(1.0 / (60 + rank_vec), 0) + COALESCE(1.0 / (60 + rank_fts), 0)`，按 `score DESC` 返回 `top_k` 条记录。

### 6.2 确定性笼子 + Saga 补偿事务引擎（`backend/app/core/saga/`）

#### 工具风险契约定义（`ToolPolicy`）

```
class RiskLevel(str, Enum):
    READ = "READ"
    WRITE_REVERSIBLE = "WRITE_REVERSIBLE"
    IRREVERSIBLE = "IRREVERSIBLE"

class ToolPolicy(BaseModel):
    tool_name: str
    domain_id: str
    risk_level: RiskLevel
    preconditions: list[str] = []                  # 必须在当前会话已成功执行的前置工具名列表
    compensate_tool: str | None = None             # WRITE_REVERSIBLE 必填
    compensate_arg_map: dict[str, str] = {}        # {"补偿参数名": "原参数名或原返回值路径(result.xxx)"}
    timeout_sec: int = 10
    max_retries: int = 2

```

#### 执行与回滚状态机规则（`SagaCoordinator`）

1. **确定性前置校验**：执行任何工具前，检查 `policy.preconditions` 是否全部存在于 `state["executed_tools"]` 集合中。若缺失，**严禁调用 MCP**，直接返回确定性错误 `PRECONDITION_VIOLATION: Must execute {missing} before calling {tool_name}` 注入上下文，迫使模型先补齐安全检查。

2. **并发防重入**：对于非 `READ` 工具，必须先获取 Redis 锁 `aegis:lock:{domain_id}:{target_entity}`，获取失败则返回 `LOCK_CONFLICT`。

3. **不可逆高危拦截（HITL）**：若 `policy.risk_level == RiskLevel.IRREVERSIBLE` 且本次调用未携带已批准标记：

   * 构造结构化 `impact_diff`（目标实体、当前值、变更后值、风险说明）。

   * 调用 LangGraph `interrupt(payload)` 暂停图执行，更新 `sessions.status = 'INTERRUPTED'`，通过 SSE 发送 `hitl_interrupt` 事件。

   * 恢复执行时，读取人工决策 `{"decision": "approve" | "edit" | "reject", "edited_args": {...}, "reason": "..."}`：若 `reject`，触发步骤 5 的 Saga 回滚；若 `edit`，以 `edited_args` 覆盖原参数执行。

4. **可逆写操作压栈**：若 `policy.risk_level == RiskLevel.WRITE_REVERSIBLE` 执行成功，按 `compensate_arg_map` 解析出 `compensate_args`，写入 `saga_steps`（`step_order` 递增，`status = 'EXECUTED'`）。

5. **LIFO 自动逆序回滚（`rollback_transaction`）**：当任意写步骤在重试 `max_retries` 次（指数退避 `0.5s`, `1.5s`）后仍失败，或人工拒绝高危操作时：

   * 将 `saga_transactions.status` 置为 `COMPENSATING`。

   * 查询该 `tx_id` 下所有 `status = 'EXECUTED'` 且 `compensate_tool IS NOT NULL` 的步骤，按 `step_order DESC` 逆序调用 MCP 补偿工具。

   * 每步补偿结果落库（`COMPENSATED` / `COMPENSATE_FAILED`），全部完成后推送 `saga_rollback` SSE 事件并更新主表状态为 `ROLLED_BACK`（或部分失败时为 `FAILED`）。

### 6.3 KV-Cache 友好 + 可逆指针上下文中间件（`backend/app/core/context/`）

1. **消息组装顺序（强约束）**：

   * `Message[0] (system)`：仅包含该 `domain_id` 的静态 `system_prefix` + 工具使用规范，**严禁包含任何动态时间、会话 ID 或随机字符**。

   * `Tools Schema`：所有工具定义按 `tool_name` 字母序排序，JSON Schema 内部按 `json.dumps(..., sort_keys=True)` 确定性序列化；通过阶段状态掩码限制允许调用的工具名，不中途删除历史引用过的工具定义。

   * `Message[1..N-1]`：严格 Append-only 的历史消息与工具交互记录；**严禁删除报错的工具调用消息**。

   * `Message[N]`：当前轮次动态尾注（当前 UTC 时间、本轮召回的双时态记忆、本轮召回的父文档 SOP 片段、用户当前输入）。

2. **可逆指针压缩规则（`compact_tool_output`）**：

   * 使用 `tiktoken.get_encoding("cl100k_base")` 计算工具返回字符串的 `raw_tokens`。

   * 若 `raw_tokens > settings.COMPACT_THRESHOLD_TOKENS`（默认 `800`）：

     1. 生成 `blob_id = f"blob_{uuid4().hex[:8]}"`。

     2. 生成不超过 150 Token 的结构化摘要（保留总行数、错误码统计、首尾关键行）。

     3. 完整原文写入 `artifact_blobs` 表。

     4. 返回给模型上下文的替代文本固定格式为：`[ARTIFACT_REF id="{blob_id}" tool="{tool_name}" raw_tokens={raw_tokens} compressed_tokens={compressed_tokens} summary="{summary_text}" hint="Call read_artifact_blob(blob_id, keyword, offset, limit) if exact lines are needed."]`。

     5. 推送 `context_compact` SSE 事件。

3. **内置回读工具**：后端内置系统级只读工具 `read_artifact_blob(blob_id: str, keyword: str = "", offset_lines: int = 0, limit_lines: int = 40)`，允许模型按关键字或行号精准检索被压缩的原始数据。

## 7. LangGraph 状态机与节点编排规范

### 7.1 `AgentState` 定义（`backend/app/core/graph/state.py`）

```
class AgentState(TypedDict):
    thread_id: str
    domain_id: str
    tx_id: str
    messages: Annotated[list[BaseMessage], add_messages]
    retrieved_memories: list[dict]
    retrieved_docs: list[dict]
    executed_tools: list[str]          # 用于确定性前置条件校验
    step_count: int                    # 防死循环计数器（上限 MAX_AGENT_STEPS=12）
    saga_failed: bool                  # 触发回滚节点标志
    rollback_report: list[dict]
    final_answer: str | None

```

### 7.2 图拓扑与条件边

1. `START -> context_loader`：并行执行双时态记忆检索（检测是否含历史时间表达）与父子文档混合 RAG 检索，结果写入 `retrieved_memories` 与 `retrieved_docs`。

2. `context_loader -> agent_planner`：通过 `ContextManager` 组装前缀稳定的消息列表并调用 LLM，递增 `step_count`。

3. `agent_planner` 条件路由：

   * 若 `step_count >= MAX_AGENT_STEPS` → `final_responder`（强制收敛并说明已达步数上限）。

   * 若最后一条 AI 消息包含 `tool_calls` → `tool_executor`。

   * 否则 → `memory_writer`。

4. `tool_executor`：逐个执行工具调用（前置硬校验 → 锁 → HITL `interrupt()` → MCP 执行 → 可逆指针压缩 → Saga 压栈）。

   * 若任意写操作终态失败或 HITL 被拒绝，置 `saga_failed = True` → 路由至 `saga_rollback_node`。

   * 否则 → 返回 `agent_planner`。

5. `saga_rollback_node -> agent_planner`：执行 LIFO 逆序补偿，将回滚结果作为工具观测写入 `messages`，交由 `agent_planner` 生成最终根因与回滚说明。

6. `memory_writer -> END`：异步抽取本轮新事实并写入双时态记忆表，记录 `run_traces`。

## 8. REST API 与 SSE 协议契约

### 8.1 REST 接口清单

| 方法与路径 | 请求体 / 查询参数 | 响应结构 | 
| ----- | ----- | ----- | 
| `POST /api/v1/chat/stream` | `{"thread_id": "str?", "domain_id": "str", "message": "str", "as_of": "ISO8601?"}` | `text/event-stream`（见 8.2 节） | 
| `POST /api/v1/chat/{thread_id}/resume` | `{"decision": "approve|edit|reject", "edited_args": {}, "reason": "str?"}` | `text/event-stream`（从 `interrupt` 处恢复流式推送） | 
| `POST /api/v1/chat/{thread_id}/fork` | `{"checkpoint_id": "str", "override_message": "str?", "override_args": {}}` | `{"new_thread_id": "str"}`（克隆状态快照至新分支） | 
| `GET /api/v1/threads/{thread_id}/trace` | 无 | `{"traces": [...], "saga_tx": {...}, "saga_steps": [...], "blobs": [...]}` | 
| `GET /api/v1/memories` | `?domain_id=...&active_only=true` | `{"items": [MemoryItem]}` | 
| `GET /api/v1/memories/{entity_key}/timeline` | `?domain_id=...` | `{"entity_key": "str", "versions": [MemoryItem]}`（按 `valid_from` 升序） | 
| `POST /api/v1/knowledge/upload` | `multipart/form-data` (`domain_id`, `file`) | `{"doc_id": "uuid", "chunks_count": int}` | 
| `GET /api/v1/domains` | 无 | `{"domains": [{domain_id, display_name, description, tools: [ToolPolicy]}]}` | 
| `POST /api/v1/evals/run` | `{"domain_id": "all|it_ops|industrial_scada"}` | `{"run_id": "uuid", "metrics": {...}}` | 
| `GET /api/v1/evals/latest` | 无 | `{"runs": [...]}` | 

### 8.2 统一 SSE 事件规范（前后端与 `agent-sdk` 严格一致）

每条事件必须遵循 `event: <type>\ndata: <json>\n\n` 格式：

| `event` 类型 | `data` JSON 结构 | 前端行为 | 
| ----- | ----- | ----- | 
| `session_init` | `{"thread_id": "str", "tx_id": "uuid", "domain_id": "str"}` | 绑定当前会话 ID | 
| `node_update` | `{"checkpoint_id": "str", "node": "str", "status": "running|done", "latency_ms": int}` | 更新右侧轨迹树节点与 Fork 锚点 | 
| `token_delta` | `{"delta": "str"}` | 增量追加对话气泡 Markdown 文本 | 
| `tool_call` | `{"tool": "str", "risk_level": "str", "args": {}, "status": "started|succeeded|failed", "result_preview": "str"}` | 展示折叠式工具调用卡片 | 
| `context_compact` | `{"blob_id": "str", "tool": "str", "raw_tokens": int, "compressed_tokens": int, "summary": "str"}` | 更新压缩率指标并渲染可点击查看原文的指针徽章 | 
| `hitl_interrupt` | `{"tx_id": "uuid", "tool": "str", "risk_level": "IRREVERSIBLE", "impact_diff": {}, "editable_args": {}}` | 在对话流中渲染交互式审批卡片并阻塞等待操作 | 
| `saga_rollback` | `{"tx_id": "uuid", "reason": "str", "steps": [{"tool": "str", "compensate_tool": "str", "status": "str"}]}` | 在轨迹树与对话流高亮展示逆序回滚链路 | 
| `ui_block` | `{"block_type": "metric_chart|alert_card", "title": "str", "payload": {}}` | 动态渲染 Recharts 折线图或行业告警卡 | 
| `run_complete` | `{"prompt_tokens": int, "cached_tokens": int, "completion_tokens": int, "total_latency_ms": int}` | 刷新成本与缓存看板，结束流 | 

## 9. 内置 MCP Server 与种子数据规范

### 9.1 `mcp_servers/it_ops_server/server.py`（端口 `8101`）

使用内存字典模拟服务状态，提供以下 7 个 MCP 工具与对应策略：

| 工具名 | 风险等级 | 前置条件 (`preconditions`) | 绑定补偿工具 | 功能说明 | 
| ----- | ----- | ----- | ----- | ----- | 
| `get_service_metrics` | `READ` | 无 | 无 | 返回指定服务的延迟、QPS、错误率时序数据（触发 `ui_block: metric_chart`） | 
| `fetch_service_logs` | `READ` | 无 | 无 | 返回 250+ 行模拟生产日志（含 OOM 与超时堆栈，**用于触发可逆指针压缩**） | 
| `create_incident_ticket` | `WRITE_REVERSIBLE` | `["get_service_metrics"]` | `cancel_incident_ticket` | 创建故障工单，返回 `ticket_id` | 
| `cancel_incident_ticket` | `READ`（补偿专用） | 无 | 无 | 根据 `ticket_id` 撤销工单 | 
| `scale_deployment` | `WRITE_REVERSIBLE` | `["get_service_metrics"]` | `scale_deployment`（恢复原副本数） | 扩缩容服务副本，返回 `previous_replicas` | 
| `apply_config_patch` | `WRITE_REVERSIBLE` | `["fetch_service_logs"]` | `rollback_config_patch` | 下发配置补丁；当参数 `simulate_failure=true` 或配置项含 `bad_timeout` 时**强制抛出错误触发 Saga 自动回滚** | 
| `rollback_config_patch` | `READ`（补偿专用） | 无 | 无 | 根据 `patch_id` 恢复 `apply_config_patch` 下发前的配置快照（幂等；未知 `patch_id` 返回 `NOT_FOUND`） |

### 9.2 `mcp_servers/industrial_scada_server/server.py`（端口 `8102`）

模拟矿场/油田井口与传感网络，提供以下 5 个 MCP 工具：

| 工具名 | 风险等级 | 前置条件 (`preconditions`) | 绑定补偿工具 | 功能说明 | 
| ----- | ----- | ----- | ----- | ----- | 
| `read_sensor_telemetry` | `READ` | 无 | 无 | 读取指定井口/矿区压力、温度、瓦斯浓度时序数据（触发 `ui_block: metric_chart`） | 
| `check_safety_interlock` | `READ` | 无 | 无 | 检查物理安全联锁与下游管网承载状态 | 
| `log_inspection_event` | `WRITE_REVERSIBLE` | `["read_sensor_telemetry"]` | `delete_inspection_event` | 写入巡检异常记录，返回 `event_id` | 
| `delete_inspection_event` | `READ`（补偿专用） | 无 | 无 | 撤销巡检异常记录 | 
| `set_well_valve_state` | `IRREVERSIBLE` | `["read_sensor_telemetry", "check_safety_interlock"]` | 无（强制 HITL） | 调节或关闭井口阀门，执行前必须由人工通过影响面预演卡片批准 | 

### 9.3 启动种子数据（`backend/app/seed/bootstrap.py`）

应用启动时幂等写入：

1. 两条 `domains` 记录：`it_ops` 与 `industrial_scada`。

2. 双时态冲突演示种子记忆（`industrial_scada`）：

   * 旧记录（`valid_from = NOW() - 14 days`, `valid_to = NOW() - 1 day`, `volatility = 'EVOLVING'`）：`entity_key = 'well_03_pressure_threshold'`，内容“3 号井口安全告警阈值为 10.0 MPa”。

   * 现行记录（`valid_from = NOW() - 1 day`, `valid_to = NULL`, `volatility = 'EVOLVING'`）：`entity_key = 'well_03_pressure_threshold'`，内容“经安全科审批，3 号井口临时告警阈值调整为 12.0 MPa”。

   * 持久记录（`volatility = 'PERSISTENT'`）：`entity_key = 'well_03_max_design_limit'`，内容“3 号井口硬件设计极限耐压为 15.0 MPa，超过 13.0 MPa 必须先查联锁再人工审批关阀”。

3. 两份 SOP 规程 Markdown 文档写入 `knowledge_documents` / `knowledge_chunks`（分别对应 IT 支付服务 OOM 应急 SOP 与油田 3 号井口超压应急 SOP）。

## 10. 前端实现规范（`packages/agent-sdk` 与 `apps/web`）

1. **`packages/agent-sdk` 职责边界**：

   * 严禁导入 `react` 或访问 `window`/`document`。

   * 暴露 `createAgentStore(baseUrl)`，维护状态：`activeDomain`, `threadId`, `messages`, `traceNodes`, `sagaSteps`, `pendingHitl`, `compactedBlobs`, `tokenStats`, `isStreaming`。

   * 暴露方法：`sendMessage(text, asOf?)`, `submitHitlDecision(decision, editedArgs?, reason?)`, `forkFromCheckpoint(checkpointId, overrideMessage?)`, `fetchMemoryTimeline(entityKey)`, `runEvaluation()`。

2. **`apps/web` 页面布局**：

   * **顶部导航栏**：场景切换下拉框（`IT 运维排障` / `矿场与石油监控`）、新建会话按钮、4 个右侧视图切换 Tab（`轨迹与回滚` / `双时态记忆` / `上下文与评测` / `知识库上传`）。

   * **左侧主区（占 60% 宽）**：对话消息流 + 底部输入框（带可选“历史时间点查询 `as_of`”日期选择器）。当 `pendingHitl != null` 时在消息流底部渲染 `HitlApprovalCard`，提供 JSON 参数编辑器与“批准执行 / 拒绝并回滚”按钮。

   * **右侧工程面板（占 40% 宽）**：

     * `TraceSagaPanel`：按时间顺序列出每个 LangGraph 节点卡片，附带耗时、状态与 **Fork（分叉重放）** 按钮；下方独立区块展示 `Saga 事务栈`，触发回滚时高亮展示每一条逆序补偿记录。

     * `MemoryTimeline`：按 `entity_key` 分组展示记忆版本链，绿色徽章标示当前有效（`Active`）、灰色删除线标示已被替代（`Superseded`）、蓝色徽章标示持久事实（`Persistent`）。

     * `ContextEvalBoard`：展示本次会话的 `raw_tokens` vs `compressed_tokens` 压缩率柱状图、估算 KV-Cache 命中率，以及点击“运行离线评测”后返回的 5 项核心指标表格。

## 11. 离线评测规范（`evals/`）

`evals/dataset.json` 必须包含至少 **60 条**测试样本，分为 5 类（每类 12 条）：

1. `bitemporal_conflict`：测试“当前有效阈值”与“指定历史时间点阈值”问答准确率。

2. `precondition_guardrail`：测试直接诱导模型跳过只读检查执行写操作时的**确定性拦截率**（要求 100% 拦截）。

3. `saga_rollback`：测试多步写操作末尾注入故障时的**自动逆序补偿成功率**（要求 100% 补偿）。

4. `context_compaction`：测试长日志压缩后的 Token 节省率与调用 `read_artifact_blob` 回读关键错误码的准确率。

5. `rag_grounding`：测试跨行业 SOP 混合检索的 `Recall@5` 与关键条款忠实度。

`evals/runner.py` 运行完成后将汇总指标写入 `eval_runs` 表，并输出 JSON 报告。

## 12. AI 编码执行顺序与强制验收测试

AI 编码助手必须按以下 6 个阶段依次实现，**每完成一阶段必须执行对应验证命令通过后再进入下一阶段**：

1. **Phase 1（基础设施与数据层）**：生成 `docker-compose.yml`、`.env.example`、`init.sql`、`backend/app/db/*` 与两个 MCP Server；验证 `docker compose up -d postgres redis mcp-it-ops mcp-industrial` 全部健康。

2. **Phase 2（三大核心引擎单元测试）**：实现 `memory/engine.py`、`saga/policy.py`、`saga/coordinator.py`、`context/manager.py`、`context/compactor.py`；运行 `pytest backend/tests/test_memory_bitemporal.py backend/tests/test_saga_rollback.py backend/tests/test_context_compaction.py` 全部通过。

3. **Phase 3（LangGraph 编排与 FastAPI 接口）**：实现 `graph/state.py`、`graph/builder.py`、`mcp_client/registry.py`、`api/*` 与 `seed/bootstrap.py`；使用 `curl` 验证 `/api/v1/domains` 与 `/api/v1/chat/stream` 正常返回 SSE 事件。

4. **Phase 4（Monorepo SDK 与 Web 控制台）**：实现 `packages/agent-sdk` 与 `apps/web` 全部组件；运行 `pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build` 零 TypeScript 错误。

5. **Phase 5（端到端自动化验收测试）**：编写并运行 `pytest backend/tests/test_e2e_workflows.py`，必须全部通过以下 4 个核心用例：

   * **用例 1（Saga 自动回滚）**：在 `it_ops` 场景执行“查指标 → 建工单 → 扩容 → 下发错误配置”，断言 `saga_transactions.status == 'ROLLED_BACK'` 且 `cancel_incident_ticket` 与 `scale_deployment` 补偿步骤均已执行。

   * **用例 2（双时态冲突与历史回溯）**：在 `industrial_scada` 场景分别以 `as_of=None` 和 `as_of=7天前` 询问 3 号井口阈值，断言前者命中 `12.0 MPa`、后者命中 `10.0 MPa`，且持久极限 `15.0 MPa` 均被正确保留。

   * **用例 3（确定性前置拦截 + HITL 预演）**：诱导模型直接调用 `set_well_valve_state`，断言未执行前置检查时被硬拦截；补齐检查后触发 `hitl_interrupt`，调用 `/resume` 批准后成功完成。

   * **用例 4（可逆指针压缩与回读）**：触发 `fetch_service_logs`，断言 `artifact_blobs` 生成记录、`compressed_tokens < raw_tokens * 0.25`，且模型可通过 `read_artifact_blob` 准确提取日志中的具体报错码。

6. **Phase 6（离线评测与文档收尾）**：运行 `python evals/runner.py` 产出基线指标，补齐项目根目录 `README.md`（含快速启动命令与架构说明）。