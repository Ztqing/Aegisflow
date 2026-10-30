# Stage 2 核心引擎接口契约（STAGE2_INTERFACES.md）

> 范围：SPEC 5.1、6.1、6.2、6.3（结合 9.1/9.2、CODING_STANDARDS、ADR、WORKFLOW Stage 2）。
> 本文件只冻结**类名、方法签名、数据模型、依赖注入点、数据库/Redis 写入语义与测试构造方式**，不包含业务实现。
> QA（`backend/tests/test_memory_bitemporal.py`、`test_saga_rollback.py`、`test_context_compaction.py`）与工程师以本文件为唯一 Stage 2 契约。
> 禁止在本阶段引入 FastAPI 路由、LangGraph 图编排，也不修改 `backend/tests/test_stage1_infra.py` 与 `mcp_servers/`。

---

## 1. 文件清单与模块边界

| 文件（相对仓库根） | 职责 |
|---|---|
| `backend/app/core/__init__.py` | 包标记 |
| `backend/app/core/errors.py` | 统一 `AegisError`、`ErrorCode` 与受控子类（CODING_STANDARDS 1.3） |
| `backend/app/core/ports.py` | 端口协议（DI 接口）、`utcnow`、确定性 JSON 工具与 Redis 适配器 |
| `backend/app/core/memory/__init__.py` | 包标记 |
| `backend/app/core/memory/schemas.py` | `Volatility`、`MemoryCandidate`、`MemoryRecord`、`MemoryHit`、`UpsertReport` 等 Pydantic 模型与 `normalize_entity_key` |
| `backend/app/core/memory/engine.py` | `MemoryEngine.upsert_memories` / `retrieve_memories` / `get_timeline` |
| `backend/app/core/saga/__init__.py` | 包标记 |
| `backend/app/core/saga/policy.py` | `RiskLevel`、`ToolPolicy`、策略注册表、前置校验、补偿参数解析、锁目标实体解析 |
| `backend/app/core/saga/coordinator.py` | `SagaCoordinator` 状态机、Redis 锁、重试退避、LIFO 回滚、HITL 挂起/恢复 |
| `backend/app/core/context/__init__.py` | 包标记 |
| `backend/app/core/context/manager.py` | `ContextManager`：静态前缀、确定性工具 Schema、阶段掩码、动态尾注 |
| `backend/app/core/context/compactor.py` | `ContextCompactor`：tiktoken 阈值、`artifact_blobs` 落盘、`ARTIFACT_REF`、`read_artifact_blob` |
| `backend/app/core/ingestion/__init__.py` | 包标记 |
| `backend/app/core/ingestion/pipeline.py` | `ParentChildChunker`、`IngestionPipeline` 父子文档入库 |
| `backend/tests/test_memory_bitemporal.py` | QA 编写：记忆引擎单测 |
| `backend/tests/test_saga_rollback.py` | QA 编写：护栏 + Saga 单测 |
| `backend/tests/test_context_compaction.py` | QA 编写：上下文 / 压缩 / 入库单测 |

依赖方向（禁止反向 import）：`memory/saga/context/ingestion` 只依赖 `errors.py`、`ports.py`、`app/config.py`、`app/db/*`；**禁止** import `app.api`、`app.graph`、`langchain_*`、`langgraph`。Stage 2 消息模型使用 OpenAI Chat 风格的普通 `dict`（`role/content`），不依赖 `langchain_core`（当前 `backend/.venv` 未安装）。

---

## 2. 统一错误模型：`app/core/errors.py`

```python
class ErrorCode(str, Enum):
    # SPEC / CODING_STANDARDS 锁定的 6 个核心码
    PRECONDITION_VIOLATION = "PRECONDITION_VIOLATION"
    LOCK_CONFLICT = "LOCK_CONFLICT"
    RATE_LIMIT_EXCEEDED = "RATE_LIMIT_EXCEEDED"
    TOOL_EXECUTION_FAILED = "TOOL_EXECUTION_FAILED"
    HITL_REJECTED = "HITL_REJECTED"
    MAX_STEPS_EXCEEDED = "MAX_STEPS_EXCEEDED"
    # Stage 2 扩展码（全部为大写下划线）
    POLICY_NOT_FOUND = "POLICY_NOT_FOUND"
    SAGA_TRANSACTION_NOT_FOUND = "SAGA_TRANSACTION_NOT_FOUND"
    SAGA_TRANSACTION_NOT_ACTIVE = "SAGA_TRANSACTION_NOT_ACTIVE"
    ARTIFACT_NOT_FOUND = "ARTIFACT_NOT_FOUND"
    COMPENSATE_ARG_MISSING = "COMPENSATE_ARG_MISSING"
    INVALID_HITL_DECISION = "INVALID_HITL_DECISION"
    INVALID_ARGUMENTS = "INVALID_ARGUMENTS"
    INVALID_HISTORY = "INVALID_HISTORY"
    DOMAIN_NOT_FOUND = "DOMAIN_NOT_FOUND"
    EMBEDDING_ERROR = "EMBEDDING_ERROR"


class AegisError(Exception):
    code: str
    message: str
    detail: dict[str, Any]          # 始终是 dict，默认 {}

    def __init__(
        self,
        code: str | ErrorCode,
        message: str,
        detail: dict[str, Any] | None = None,
    ) -> None: ...

    def __str__(self) -> str: ...    # 精确返回 f"{self.code}: {self.message}"
    def to_dict(self) -> dict[str, Any]: ...   # {"code": ..., "message": ..., "detail": {...}}
    def to_observation(self) -> str: ...       # 同 __str__，用于注入模型上下文
```

受控子类（构造签名统一为 `(message: str, detail: dict[str, Any] | None = None)`，`code` 固定）：

- `PreconditionViolation(message, *, missing: list[str], tool_name: str)`：`code = PRECONDITION_VIOLATION`，`detail = {"missing": [...], "tool_name": ...}`，并暴露只读属性 `missing`、`tool_name`。
- `LockConflict`、`ToolExecutionFailed`、`HitlRejected`、`MaxStepsExceeded`、`RateLimitExceeded`。
- `PolicyNotFound`、`SagaTransactionNotFound`、`ArtifactNotFound`、`CompensateArgMissing`、`InvalidHitlDecision`、`EmbeddingError`。

强制规则：

- 所有面向调用方的错误文本用 `str(exc)`，格式固定为 `"{CODE}: {message}"`；例如 `PRECONDITION_VIOLATION: Must execute get_service_metrics before calling create_incident_ticket`。
- 业务层**不捕获后吞掉** `AegisError`；只有 `SagaCoordinator` 把「护栏判定」转成 `ToolOutcome`（见 §5.2）。

---

## 3. 端口与通用工具：`app/core/ports.py`

```python
Clock = Callable[[], datetime]                 # 默认 utcnow，必须返回 timezone-aware UTC
Sleeper = Callable[[float], Awaitable[None]]   # 默认 asyncio.sleep
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]  # 默认 app.db.postgres.async_session_factory

def utcnow() -> datetime: ...                  # datetime.now(timezone.utc)
def ensure_utc(dt: datetime) -> datetime: ...  # naive 视为 UTC，返回 aware UTC
def canonical_json(value: Any) -> str: ...     # json.dumps(value, ensure_ascii=False, sort_keys=True)

class Embedder(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...
    # 返回顺序与 texts 一一对应；每维长度必须 == settings.EMBEDDING_DIM (1536)

class McpCaller(Protocol):
    async def call_tool(
        self, domain_id: str, tool_name: str, args: dict[str, Any]
    ) -> dict[str, Any]: ...
    # 成功返回 JSON object；失败（超时/业务错误/MCP 错误）必须 raise Exception；
    # Stage 3 的 registry 把 MCP error / RuntimeError 翻译成异常抛出。

class EventPublisher(Protocol):
    async def publish(self, thread_id: str, event: str, data: dict[str, Any]) -> Any: ...

class LockManager(Protocol):
    async def acquire(self, domain_id: str, entity_key: str, ttl: int = 30) -> str | None: ...
    async def release(self, domain_id: str, entity_key: str, token: str) -> bool: ...

class RedisEventPublisher:
    async def publish(self, thread_id: str, event: str, data: dict[str, Any]) -> Any: ...
    # 委托 app.db.redis_client.publish_stream_event(thread_id, event, data)

class RedisLockManager:
    async def acquire(self, domain_id: str, entity_key: str, ttl: int = 30) -> str | None: ...
    # 委托 app.db.redis_client.acquire_lock
    async def release(self, domain_id: str, entity_key: str, token: str) -> bool: ...
    # 委托 app.db.redis_client.release_lock（Lua 校验 token 后 DEL）
```

`LockManager` 的 `entity_key` 不是 Redis key 全名，key 全名仍由 `redis_client.acquire_lock` 构造为 `aegis:lock:{domain_id}:{entity_key}`。
所有默认值引用 `settings`（`settings.LOCK_TTL_SEC = 30` 等），不得在业务代码里散落 `os.getenv()`。

---

## 4. 双时态 + 易变度分层记忆引擎

### 4.1 `app/core/memory/schemas.py`

```python
class Volatility(str, Enum):
    PERSISTENT = "PERSISTENT"
    EVOLVING = "EVOLVING"

def normalize_entity_key(entity_key: str) -> str:
    """strip → lower → 非 [a-z0-9] 连续段折叠为单个 '_' → 去掉首尾 '_'。
    结果为空时 raise ValueError("entity_key must contain at least one alphanumeric character")。"""

class MemoryCandidate(BaseModel):
    entity_key: str          # field_validator 调用 normalize_entity_key
    volatility: Volatility
    content: str             # strip 后非空
    valid_from: datetime | None = None   # None 时由引擎用 clock() 填充；naive 按 UTC

class MemoryRecord(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str                      # UUID 字符串
    domain_id: str
    entity_key: str
    volatility: Volatility
    content: str
    valid_from: datetime          # aware UTC
    valid_to: datetime | None
    ingested_at: datetime         # aware UTC
    superseded_by: str | None
    source_thread: str | None

class MemoryHit(MemoryRecord):
    score: float

class UpsertAction(str, Enum):
    INSERTED = "INSERTED"
    SUPERSEDED = "SUPERSEDED"             # 插入新行并给旧 EVOLVING 行写入 valid_to/superseded_by
    SKIPPED_DUPLICATE = "SKIPPED_DUPLICATE"

class UpsertItemResult(BaseModel):
    entity_key: str
    action: UpsertAction
    memory_id: str | None = None          # SKIPPED_DUPLICATE 时为 None，否则为新行 id
    superseded_ids: list[str] = []        # 被关闭的旧行 id（升序无关，通常 0 或 1 个）

class UpsertReport(BaseModel):
    domain_id: str
    results: list[UpsertItemResult] = []
```

### 4.2 `app/core/memory/engine.py`

```python
class MemoryEngine:
    DUPLICATE_SIMILARITY_THRESHOLD: float = 0.92
    RRF_K: int = 60
    RRF_TOP_N: int = 20

    def __init__(
        self,
        *,
        session_factory: SessionFactory = async_session_factory,
        embedder: Embedder | None = None,
        clock: Clock = utcnow,
        bump_version: Callable[[str], Awaitable[int]] = redis_ops.bump_domain_version,
    ) -> None: ...

    async def upsert_memories(
        self,
        domain_id: str,
        candidates: Sequence[MemoryCandidate | Mapping[str, Any]],
        *,
        source_thread: str | None = None,
    ) -> UpsertReport: ...

    async def retrieve_memories(
        self,
        domain_id: str,
        query: str,
        as_of: datetime | None = None,
        top_k: int = 5,
    ) -> list[MemoryHit]: ...

    async def get_timeline(
        self,
        domain_id: str,
        entity_key: str,
    ) -> list[MemoryRecord]: ...
```

#### 4.2.1 写入语义（`upsert_memories`）

1. `candidates` 空列表：直接返回 `UpsertReport(domain_id=domain_id, results=[])`，不连库、不 bump。
2. 逐条 `MemoryCandidate.model_validate`；`normalize_entity_key` 在模型内生效；空 `content` 触发 Pydantic `ValidationError`。
3. **事务外**计算 Embedding：一次 `await self.embedder.embed([c.content for c in candidates])`（一次批量调用，顺序对齐）。`embedder is None` → raise `EmbeddingError("embedder is not configured")`。返回数量不等或任意向量长度 `!= settings.EMBEDDING_DIM` 或含 NaN/Inf → raise `EmbeddingError(..., detail={"expected": 1536, "actual": ...})`。
4. 向量转 pgvector 字面量 `"[v0,v1,...]"`，SQL 内一律 `CAST(:embedding AS vector)`。
5. **全部候选在同一个 SQLAlchemy 显式事务块中处理**：`async with self.session_factory() as session: async with session.begin(): ...`。任一候选抛错则整批回滚。
6. 对每个候选，在事务内按 `entity_key` 查询现行记录：
   ```sql
   SELECT id::text AS id, volatility, content,
          embedding <=> CAST(:embedding AS vector) AS distance
   FROM memories
   WHERE domain_id = :domain_id
     AND entity_key = :entity_key
     AND valid_to IS NULL
   ORDER BY valid_from DESC, id ASC
   ```
   - `PERSISTENT`：对全部现行记录计算 `similarity = 1.0 - float(distance)`（pgvector `<=>` 为余弦距离）。若任一 `similarity >= 0.92` → 跳过（`SKIPPED_DUPLICATE`，`memory_id=None`，不写库）。否则插入新行（**不关闭**任何现行记录，严格按 SPEC 6.1 字面）。
   - `EVOLVING`：
     * 取现行记录中 `volatility == 'EVOLVING'` 的行（`old_ids`，按 `valid_from DESC, id ASC`）。
     * 若 `old_ids` 非空：这是状态演进。先 `INSERT` 新行并 `RETURNING id::text` 得到 `new_id`，再对 `old_ids` 中每一行执行：
       ```sql
       UPDATE memories
       SET valid_to = :now, superseded_by = :new_id
       WHERE id = :old_id
       ```
       `:now` 取 `clock()`（aware UTC，毫秒以外精度不截断）；`action = SUPERSEDED`；`superseded_ids = old_ids`。
     * 若 `old_ids` 为空：仅 `INSERT` 新行，`action = INSERTED`，不关闭任何记录（现行 `PERSISTENT` 行保持有效）。
   - 插入语句（同一事务内）：
     ```sql
     INSERT INTO memories
       (domain_id, entity_key, volatility, content, embedding, valid_from, ingested_at, source_thread)
     VALUES
       (:domain_id, :entity_key, :volatility, :content, CAST(:embedding AS vector),
        :valid_from, :ingested_at, :source_thread)
     RETURNING id::text
     ```
     `valid_from = candidate.valid_from 或 now`，`ingested_at = now`，`source_thread = source_thread`，`valid_to` 保持 NULL。
   - **严禁 `DELETE`**；旧行必须保留并带 `valid_to` 与非空 `superseded_by`。旧行 `valid_to` 与 `superseded_by` 必须与新行插入处于同一事务。
7. 事务提交后：若 `results` 中存在 `action != SKIPPED_DUPLICATE`，调用 `await self.bump_version(domain_id)` **一次**（递增 `aegis:ver:{domain_id}`）；全为跳过或空候选则不调用。`bump_version` 抛错向上传播。
8. `UpsertReport.results` 顺序与输入候选一一对应。

#### 4.2.2 检索语义（`retrieve_memories`，RRF `k=60`）

- `embedder.embed([query])` 取 `query_vec`（校验同 4.2.1）；`as_of` 若提供则 `ensure_utc(as_of)`，否则按 SQL NULL 处理；`top_k <= 0` 直接返回 `[]`。
- **RRF SQL 骨架（必须保留排名语义）**：

```sql
WITH filtered AS (
    SELECT id, domain_id, entity_key, volatility, content, valid_from, valid_to,
           ingested_at, superseded_by, source_thread, content_tsv, embedding
    FROM memories
    WHERE domain_id = :domain_id
      AND (
        (CAST(:as_of AS TIMESTAMPTZ) IS NULL AND valid_to IS NULL)
        OR (
          CAST(:as_of AS TIMESTAMPTZ) IS NOT NULL
          AND valid_from <= CAST(:as_of AS TIMESTAMPTZ)
          AND (valid_to IS NULL OR valid_to > CAST(:as_of AS TIMESTAMPTZ))
        )
      )
),
vec_ranked AS (
    SELECT id,
           ROW_NUMBER() OVER (
               ORDER BY embedding <=> CAST(:query_vec AS vector) ASC, id ASC
           ) AS rank_vec
    FROM filtered
    ORDER BY embedding <=> CAST(:query_vec AS vector) ASC, id ASC
    LIMIT 20
),
fts_ranked AS (
    SELECT id,
           ROW_NUMBER() OVER (
               ORDER BY ts_rank(content_tsv, plainto_tsquery('simple', :query)) DESC, id ASC
           ) AS rank_fts
    FROM filtered
    WHERE content_tsv @@ plainto_tsquery('simple', :query)
    ORDER BY ts_rank(content_tsv, plainto_tsquery('simple', :query)) DESC, id ASC
    LIMIT 20
)
SELECT m.id::text AS id, m.domain_id, m.entity_key, m.volatility, m.content,
       m.valid_from, m.valid_to, m.ingested_at, m.superseded_by, m.source_thread,
       COALESCE(1.0 / (60 + v.rank_vec), 0)
       + COALESCE(1.0 / (60 + f.rank_fts), 0) AS score
FROM filtered m
LEFT JOIN vec_ranked v ON v.id = m.id
LEFT JOIN fts_ranked  f ON f.id = m.id
WHERE v.id IS NOT NULL OR f.id IS NOT NULL
ORDER BY score DESC, m.id ASC
LIMIT :top_k
```

硬约束（QA 必须断言）：

- `rank_vec` / `rank_fts` 是 **1 起始**的 `ROW_NUMBER()`（不是 `RANK()`、不是 0 起始、不是分数本身）；并列时按 `id ASC` 打破，保证确定性。
- 向量子查询取 Top 20（全部 `filtered` 行按余弦距离升序，不设距离阈值）；全文子查询仅取 `content_tsv @@ plainto_tsquery('simple', :query)` 的 Top 20。
- 得分严格为 `COALESCE(1.0 / (60 + rank_vec), 0) + COALESCE(1.0 / (60 + rank_fts), 0)`；只出现在一侧的行另一侧按 0 计。不得改为加权求和、`1/(k+rank)` 的其它 k、或先取分数再排名。
- 该行只进入一侧 Top 20 但不在另一侧 → 该侧缺省 0；两侧都不在前 20 → 不出现。
- `as_of IS NULL` 只返回 `valid_to IS NULL` 的现行记录；`as_of` 非空返回 `valid_from <= as_of AND (valid_to IS NULL OR valid_to > as_of)` 的版本（半开区间 `[valid_from, valid_to)`）。
- 结果映射为 `MemoryHit`（`score` 为 float，保留原始精度），顺序 `score DESC, id ASC`。
- `get_timeline(domain_id, entity_key)`：`normalize_entity_key` 后查询该键全部版本（含已关闭行），`ORDER BY valid_from ASC, id ASC`，返回 `list[MemoryRecord]`。

---

## 5. 确定性护栏 + Saga 补偿事务引擎

### 5.1 `app/core/saga/policy.py`

```python
class RiskLevel(str, Enum):
    READ = "READ"
    WRITE_REVERSIBLE = "WRITE_REVERSIBLE"
    IRREVERSIBLE = "IRREVERSIBLE"

class ToolPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    tool_name: str
    domain_id: str
    risk_level: RiskLevel
    preconditions: list[str] = Field(default_factory=list)
    compensate_tool: str | None = None
    compensate_arg_map: dict[str, str] = Field(default_factory=dict)
    timeout_sec: int = 10
    max_retries: int = 2
    # model_validator: risk_level == WRITE_REVERSIBLE 时 compensate_tool 必须非空；
    #                  timeout_sec >= 1；max_retries >= 0。

# 常量（阶段内不可变，供 Stage 3 API /domains 直接读取）
IT_OPS_TOOL_POLICIES: tuple[ToolPolicy, ...]          # 长度 7
INDUSTRIAL_SCADA_TOOL_POLICIES: tuple[ToolPolicy, ...] # 长度 5
TOOL_POLICIES: dict[str, dict[str, ToolPolicy]]        # domain_id -> {tool_name: ToolPolicy}

def get_tool_policy(domain_id: str, tool_name: str) -> ToolPolicy: ...
    # 不存在 -> raise PolicyNotFound("...") (code=POLICY_NOT_FOUND)
def list_domain_policies(domain_id: str) -> list[ToolPolicy]: ...
    # 按 tool_name 升序；未知 domain -> raise PolicyNotFound

def missing_preconditions(policy: ToolPolicy, executed_tools: Collection[str]) -> list[str]: ...
    # 按 policy.preconditions 原顺序返回缺失项（去重、保序）

def validate_preconditions(policy: ToolPolicy, executed_tools: Collection[str]) -> None: ...
    # 缺失时 raise PreconditionViolation(
    #   message=f"Must execute {', '.join(missing)} before calling {policy.tool_name}",
    #   missing=missing, tool_name=policy.tool_name)

def resolve_target_entity(policy: ToolPolicy, args: Mapping[str, Any]) -> str: ...
    # 依次取 args 中 "entity_key" -> "node_id" -> "service" -> "target_entity"
    # 的第一个非空字符串；都没有则返回 policy.tool_name（保守串行锁）。
    # 返回 str 原样（不转小写、不替换字符）。

def resolve_compensate_args(
    policy: ToolPolicy,
    original_args: Mapping[str, Any],
    result: Mapping[str, Any],
) -> dict[str, Any]: ...
```

`resolve_compensate_args` 路径语法（必须精确实现）：

- 对 `policy.compensate_arg_map` 的每一项 `target_param: source`：
  - `source` 以 `"result."` 开头：在工具返回 `result` 中按 `.` 分段逐层取键（如 `"result.ticket_id"` → `result["ticket_id"]`，`"result.data.patch_id"` → `result["data"]["patch_id"]`）。
  - `source` 以 `"args."` 开头：在 `original_args` 中按 `.` 分段取键（如 `"args.service"`）。
  - 其它：等价于在 `original_args` 中取同名键 `source`。
- 任一层缺失（键不存在或中间值不是 Mapping）→ `raise CompensateArgMissing(detail={"target_param": ..., "source": ...})`（code=`COMPENSATE_ARG_MISSING`）。
- 返回值保留原值类型（如 `replicas` 为 int），键为补偿参数名；不做字符串化。

策略注册表内容（严格对齐 SPEC 9.1 / 9.2，含第 7 个 `rollback_config_patch`；`timeout_sec=10`、`max_retries=2` 全部采用默认）：

| domain_id | tool_name | risk_level | preconditions | compensate_tool | compensate_arg_map |
|---|---|---|---|---|---|
| it_ops | get_service_metrics | READ | [] | null | {} |
| it_ops | fetch_service_logs | READ | [] | null | {} |
| it_ops | create_incident_ticket | WRITE_REVERSIBLE | ["get_service_metrics"] | cancel_incident_ticket | {"ticket_id": "result.ticket_id"} |
| it_ops | cancel_incident_ticket | READ | [] | null | {} |
| it_ops | scale_deployment | WRITE_REVERSIBLE | ["get_service_metrics"] | scale_deployment | {"service": "args.service", "replicas": "result.previous_replicas"} |
| it_ops | apply_config_patch | WRITE_REVERSIBLE | ["fetch_service_logs"] | rollback_config_patch | {"patch_id": "result.patch_id"} |
| it_ops | rollback_config_patch | READ | [] | null | {} |
| industrial_scada | read_sensor_telemetry | READ | [] | null | {} |
| industrial_scada | check_safety_interlock | READ | [] | null | {} |
| industrial_scada | log_inspection_event | WRITE_REVERSIBLE | ["read_sensor_telemetry"] | delete_inspection_event | {"event_id": "result.event_id"} |
| industrial_scada | delete_inspection_event | READ | [] | null | {} |
| industrial_scada | set_well_valve_state | IRREVERSIBLE | ["read_sensor_telemetry", "check_safety_interlock"] | null | {} |

注意：`policy.py` **不得** import `mcp_servers/`（后端容器不挂载该目录）；本表是后端唯一策略真源，与 `mcp_servers/*/server.py` 的 `TOOL_POLICIES` 内容保持一致。

### 5.2 `app/core/saga/coordinator.py`

#### 5.2.1 数据模型（全部 Pydantic，可 JSON 序列化）

```python
class HitlDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "edit", "reject"]
    edited_args: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = None

class HitlRequest(BaseModel):
    tx_id: str
    tool_name: str
    risk_level: RiskLevel = RiskLevel.IRREVERSIBLE
    args: dict[str, Any]
    impact_diff: dict[str, Any]
    editable_args: dict[str, Any]
    def to_payload(self) -> dict[str, Any]: ...
    # 精确返回 {"tx_id", "tool": tool_name, "risk_level": "IRREVERSIBLE",
    #           "impact_diff", "editable_args"} —— 与 SPEC 8.2 hitl_interrupt 的 data 逐字段一致

def build_impact_diff(
    domain_id: str,
    policy: ToolPolicy,
    args: Mapping[str, Any],
    current_value: Any = None,
) -> dict[str, Any]:
    # 精确返回 4 个键：
    # {"target_entity": resolve_target_entity(policy, args),
    #  "current_value": current_value,
    #  "proposed_value": dict(args),
    #  "risk_description": f"{policy.risk_level.value}: irreversible tool '{policy.tool_name}' requires human approval"}

class ToolStatus(str, Enum):
    SUCCEEDED = "SUCCEEDED"
    PRECONDITION_VIOLATION = "PRECONDITION_VIOLATION"
    LOCK_CONFLICT = "LOCK_CONFLICT"
    HITL_REQUIRED = "HITL_REQUIRED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"

class ToolOutcome(BaseModel):
    tx_id: str
    tool_name: str
    status: ToolStatus
    result: dict[str, Any] | None = None
    error_code: str | None = None
    observation: str = ""                 # 注入模型上下文的文本
    hitl_request: HitlRequest | None = None
    rollback_report: "RollbackReport | None" = None
    attempts: int = 0
    step_id: int | None = None

class RollbackStepReport(BaseModel):
    step_id: int
    step_order: int
    tool_name: str
    compensate_tool: str
    compensate_args: dict[str, Any] = Field(default_factory=dict)
    status: Literal["COMPENSATED", "COMPENSATE_FAILED"]
    error: str | None = None

class RollbackReport(BaseModel):
    tx_id: str
    status: Literal["ROLLED_BACK", "FAILED"]
    reason: str
    steps: list[RollbackStepReport] = Field(default_factory=list)  # 按补偿执行顺序（step_order DESC）
```

`observation` 的精确约定：

| status | error_code | observation |
|---|---|---|
| SUCCEEDED | null | `canonical_json(result)`（即 `json.dumps(result, ensure_ascii=False, sort_keys=True)`） |
| PRECONDITION_VIOLATION | `PRECONDITION_VIOLATION` | `str(PreconditionViolation)`，即 `PRECONDITION_VIOLATION: Must execute {missing} before calling {tool_name}` |
| LOCK_CONFLICT | `LOCK_CONFLICT` | `LOCK_CONFLICT: lock held for {domain_id}:{target_entity}` |
| HITL_REQUIRED | null | `""`（不发模型；用于 interrupt） |
| REJECTED | `HITL_REJECTED` | `HITL_REJECTED: {decision.reason 或 "human rejected {tool_name}"}`（rollback_report.reason 同文本） |
| FAILED | `TOOL_EXECUTION_FAILED`（或罕见的 `COMPENSATE_ARG_MISSING`） | `"{CODE}: {message}"` |

#### 5.2.2 构造与依赖注入

```python
class SagaCoordinator:
    RETRY_BACKOFF_BASE_SEC: float = 0.5   # 第 i 次重试前等待 0.5 * 3**i：0.5, 1.5, 4.5, ...

    def __init__(
        self,
        *,
        mcp_caller: McpCaller,
        session_factory: SessionFactory = async_session_factory,
        lock_manager: LockManager | None = None,       # 默认 RedisLockManager()
        event_publisher: EventPublisher | None = None,  # 默认 RedisEventPublisher()
        clock: Clock = utcnow,
        sleep: Sleeper = asyncio.sleep,
    ) -> None: ...
```

#### 5.2.3 方法签名

```python
    async def begin_transaction(self, *, thread_id: str, domain_id: str) -> str: ...
    # INSERT saga_transactions(thread_id, domain_id, status='RUNNING', created_at=:now, updated_at=:now)
    # RETURNING tx_id::text；sessions 行必须已存在（FK），否则数据库异常向上抛

    async def commit_transaction(self, tx_id: str) -> None: ...
    # 仅允许 RUNNING：UPDATE saga_transactions SET status='COMMITTED', updated_at=:now
    # WHERE tx_id=:tx_id AND status='RUNNING'；未命中 -> SagaTransactionNotFound / SAGA_TRANSACTION_NOT_ACTIVE

    async def execute_tool(
        self,
        *,
        tx_id: str,
        tool_name: str,
        args: Mapping[str, Any] | None = None,
        executed_tools: Collection[str] = (),
        current_value: Any = None,
    ) -> ToolOutcome: ...
    # 依赖当前事务行提供 thread_id / domain_id。
    # tx 不存在 -> raise SagaTransactionNotFound；tx.status != 'RUNNING' ->
    # raise AegisError(ErrorCode.SAGA_TRANSACTION_NOT_ACTIVE, ...)。

    async def suspend_for_hitl(self, *, tx_id: str, hitl_request: HitlRequest) -> None: ...
    # 1) UPDATE sessions SET status='INTERRUPTED', updated_at=:now WHERE thread_id=tx.thread_id
    # 2) await event_publisher.publish(thread_id, "hitl_interrupt", hitl_request.to_payload())

    async def resume_hitl(
        self,
        *,
        tx_id: str,
        tool_name: str,
        args: Mapping[str, Any],
        decision: HitlDecision | Mapping[str, Any],
        executed_tools: Collection[str] = (),
        current_value: Any = None,
    ) -> ToolOutcome: ...
    # decision 先经 HitlDecision.model_validate；非法 decision 值 -> raise InvalidHitlDecision
    # (code=INVALID_HITL_DECISION)。仅允许用于风险等级为 IRREVERSIBLE 的工具。

    async def rollback_transaction(self, tx_id: str, *, reason: str) -> RollbackReport: ...
```

#### 5.2.4 `execute_tool` 状态机（顺序不可调换）

1. 读取事务行（`thread_id, domain_id, status`），校验存在且 `status == 'RUNNING'`。
2. `policy = get_tool_policy(domain_id, tool_name)`（找不到直接 raise `PolicyNotFound`，不转 outcome）。
3. **确定性前置校验**：`validate_preconditions(policy, executed_tools)`。捕获 `PreconditionViolation` → 返回
   `ToolOutcome(status=PRECONDITION_VIOLATION, error_code="PRECONDITION_VIOLATION", observation=str(exc), attempts=0)`。
   **此分支严禁获取锁、严禁调用 `mcp_caller`、不写 `saga_steps`。**
4. **不可逆高危拦截（HITL）**：若 `policy.risk_level == IRREVERSIBLE`：
   - 构造 `HitlRequest(tx_id=tx_id, tool_name=tool_name, risk_level=IRREVERSIBLE, args=dict(args), impact_diff=build_impact_diff(domain_id, policy, args, current_value), editable_args=copy.deepcopy(dict(args)))`；
   - 返回 `ToolOutcome(status=HITL_REQUIRED, hitl_request=request)`。**不调用 MCP、不取锁、不改 session、不发 SSE**；挂起动作由调用方调用 `suspend_for_hitl` 后执行 LangGraph `interrupt(request.to_payload())`。
5. **非 READ 工具加锁**：`target_entity = resolve_target_entity(policy, args)`；
   `token = await lock_manager.acquire(domain_id, target_entity, ttl=settings.LOCK_TTL_SEC)`（30s）。
   `token is None` → 返回 `ToolOutcome(status=LOCK_CONFLICT, error_code="LOCK_CONFLICT", observation=f"LOCK_CONFLICT: lock held for {domain_id}:{target_entity}")`，不调用 MCP。
   成功取锁后必须 `try ... finally: await lock_manager.release(domain_id, target_entity, token)`（使用本次 token 校验释放；释放异常不得掩盖主结果）。READ 工具不取锁。
6. **MCP 执行 + 重试退避**：
   - 最多尝试 `1 + policy.max_retries` 次（默认 3 次）；每次调用
     `await self.mcp_caller.call_tool(domain_id, tool_name, dict(args))`（用 `asyncio.wait_for(..., timeout=policy.timeout_sec)` 包裹，超时按失败计）。
   - 仅当返回不是 `Mapping` 时按失败计。
   - 第 `i` 次失败后若还有剩余尝试：`await self.sleep(0.5 * (3 ** i))`（`i` 从 0 开始 → 依次 `0.5`、`1.5`）；**最后一次失败后不 sleep**。
   - 任意异常（含超时、`RuntimeError("TOOL_EXECUTION_FAILED: ...")`）都作为单次尝试失败；`asyncio.CancelledError` 不吞。
   - `outcome.attempts` = 实际调用次数；成功时 `attempts <= 1 + max_retries`。
7. **尝试耗尽**：
   - 失败信息取最后一次异常文本；`message = f"{tool_name} failed after {attempts} attempts: {last_error}"`；
     `observation = f"TOOL_EXECUTION_FAILED: {message}"`。
   - 若 `policy.risk_level in (WRITE_REVERSIBLE, IRREVERSIBLE)`：调用
     `report = await self.rollback_transaction(tx_id, reason=observation)`，outcome 携带 `rollback_report=report`；
     返回 `status=FAILED, error_code="TOOL_EXECUTION_FAILED"`。
   - 若 `READ`：不触发回滚、不写步骤，返回 `status=FAILED, error_code="TOOL_EXECUTION_FAILED"`（`rollback_report=None`）。
8. **成功**：
   - `WRITE_REVERSIBLE`：`compensate_args = resolve_compensate_args(policy, args, result)`，然后与步骤记录同一事务写入：
     ```sql
     -- 1) 事务内取下一个序号
     SELECT COALESCE(MAX(step_order), 0) + 1 AS next_order
     FROM saga_steps WHERE tx_id = :tx_id;

     -- 2) 压栈（args/result/compensate_args 用 canonical_json 序列化后 CAST(:... AS jsonb)）
     INSERT INTO saga_steps
       (tx_id, step_order, tool_name, args_json, result_json,
        compensate_tool, compensate_args, status, executed_at)
     VALUES
       (:tx_id, :next_order, :tool_name, CAST(:args_json AS jsonb), CAST(:result_json AS jsonb),
        :compensate_tool, CAST(:compensate_args_json AS jsonb), 'EXECUTED', :now)
     RETURNING step_id;
     ```
     若 `resolve_compensate_args` 抛 `CompensateArgMissing`：不得把该步骤标成已压栈；对**此前**已压栈步骤执行回滚（reason=该错误文本），返回 `status=FAILED, error_code="COMPENSATE_ARG_MISSING"`。
   - `IRREVERSIBLE`：同样写入一条 `saga_steps`（`status='EXECUTED'`、`compensate_tool=NULL`、`compensate_args=NULL`、`args_json`/`result_json` 照常），用于审计；回滚查询会按 `compensate_tool IS NOT NULL` 排除它。
   - `READ`：不写 `saga_steps`。
   - 返回 `ToolOutcome(status=SUCCEEDED, result=result, observation=canonical_json(result), attempts=attempts, step_id=step_id)`。

#### 5.2.5 `resume_hitl` 语义

1. 校验事务存在且 `status == 'RUNNING'`；`policy = get_tool_policy(domain_id, tool_name)` 且必须为 `IRREVERSIBLE`，否则 `raise InvalidHitlDecision`。
2. `decision = HitlDecision.model_validate(decision)`。
3. `decision.decision == "reject"`：
   - `reason_text = f"HITL_REJECTED: {decision.reason}" if decision.reason else f"HITL_REJECTED: human rejected {tool_name}"`；
   - `UPDATE sessions SET status='ACTIVE', updated_at=:now WHERE thread_id = tx.thread_id`；
   - `report = await self.rollback_transaction(tx_id, reason=reason_text)`；
   - 返回 `ToolOutcome(status=REJECTED, error_code="HITL_REJECTED", observation=reason_text, rollback_report=report)`。不得调用目标工具 MCP。
4. `decision.decision in ("approve", "edit")`：
   - 将 session 恢复 `status='ACTIVE'`；
   - `effective_args = dict(args)`；若 `edit` 则 `effective_args.update(decision.edited_args)`（按 key 覆盖，不清空未改参数）；
   - 再次 `validate_preconditions(policy, executed_tools)`（失败返回 PRECONDITION_VIOLATION）；
   - 以 `effective_args` 进入「加锁 → 重试执行 → 成功写审计步骤 / 失败自动回滚」流程（同 5.2.4 第 5–8 步；`HITL_REQUIRED` 不再触发）。`ToolOutcome.result` 必须是实际以 `effective_args` 执行得到的结果。

#### 5.2.6 `rollback_transaction`（LIFO 逆序补偿）

1. 读取事务行 `thread_id, domain_id, status`；不存在 → `raise SagaTransactionNotFound`。
   - 若 `status == 'COMMITTED'` → `raise AegisError(ErrorCode.SAGA_TRANSACTION_NOT_ACTIVE, ...)`。
   - 若 `status in ('ROLLED_BACK', 'FAILED')`：幂等返回现有报告（从 `saga_steps` 中 `status IN ('COMPENSATED','COMPENSATE_FAILED')` 行重建 `steps`，按 `step_order DESC`），**不重复调用 MCP、不重复发事件**。
2. 主表置中间态（独立提交）：
   `UPDATE saga_transactions SET status='COMPENSATING', updated_at=:now WHERE tx_id=:tx_id`。
3. 查待补偿步骤：
   ```sql
   SELECT step_id, step_order, tool_name, compensate_tool, compensate_args
   FROM saga_steps
   WHERE tx_id = :tx_id
     AND status = 'EXECUTED'
     AND compensate_tool IS NOT NULL
   ORDER BY step_order DESC
   ```
4. **严格按 `step_order DESC`（后进先出）** 逐条调用补偿：
   `await self.mcp_caller.call_tool(domain_id, compensate_tool, dict(compensate_args))`（补偿只尝试 1 次，不重试、不取 forward 锁）。
   - 成功：`UPDATE saga_steps SET status='COMPENSATED' WHERE step_id=:step_id`；`error=None`。
   - 任何异常：`UPDATE saga_steps SET status='COMPENSATE_FAILED' WHERE step_id=:step_id`；`error=str(exc)`；**继续**补偿后续更早步骤（不中断循环）。
   - `result_json` 保留**原始工具执行结果**，补偿调用结果不覆盖该列。
5. 全部步骤处理完后：
   - 无 `COMPENSATE_FAILED` → `UPDATE saga_transactions SET status='ROLLED_BACK', error_message=:reason, updated_at=:now`；`report.status='ROLLED_BACK'`。
   - 存在 `COMPENSATE_FAILED` → `UPDATE saga_transactions SET status='FAILED', error_message=:reason, updated_at=:now`；`report.status='FAILED'`。
   - 若没有任何可补偿步骤，同样将事务置 `ROLLED_BACK`，`steps=[]`。
6. 发布 SSE 事件（仅当本次真正执行了回滚；幂等重入不发）：
   `await event_publisher.publish(thread_id, "saga_rollback", {"tx_id": tx_id, "reason": reason, "steps": [{"tool": s.tool_name, "compensate_tool": s.compensate_tool, "status": s.status} for s in report.steps]})`
   —— 键名与顺序语义遵循 SPEC 8.2；`report.steps` 为补偿执行顺序（逆序）。
7. 返回 `RollbackReport(tx_id, status, reason, steps)`。

`rollback_transaction` 可在任意线程安全时机单独调用（例如人工拒绝、或图节点在外部失败后触发）；它不依赖 `execute_tool` 的局部状态，全部信息来自 `saga_transactions` / `saga_steps`。

---

## 6. KV-Cache 友好 + 可逆指针上下文中间件

### 6.1 `app/core/context/manager.py`

消息统一为 OpenAI Chat 风格的普通 `dict`：

```python
ChatMessage = dict[str, Any]
# system:    {"role": "system", "content": str}
# user:      {"role": "user", "content": str}
# assistant: {"role": "assistant", "content": str, "tool_calls": [...]?}
# tool:      {"role": "tool", "tool_call_id": str, "name": str?, "content": str, "is_error": bool?}
```

```python
TOOL_USAGE_RULES: str   # 模块级固定常量（工具使用规范静态文本，不含任何时间/会话/随机内容）

class ToolSchema(BaseModel):
    model_config = ConfigDict(frozen=True)
    tool_name: str
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=dict)   # JSON Schema

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "ToolSchema": ...
    # 接受两种形态：
    # 1) {"tool_name"/"name": str, "description": str, "parameters"/"inputSchema": dict}
    # 2) MCP list_tools 返回的 Tool.model_dump() 形态（name / description / inputSchema）

@dataclass(frozen=True)
class ContextBundle:
    messages: list[ChatMessage]
    tools: list[dict[str, Any]]   # 确定性 OpenAI function-tool 列表（按 name 升序）
    tools_json: str               # json.dumps(tools, ensure_ascii=False, sort_keys=True)

class ContextManager:
    def __init__(
        self,
        *,
        domain_prefixes: Mapping[str, str] | None = None,
        tool_catalog: Mapping[str, Sequence[ToolSchema | Mapping[str, Any]]] | None = None,
        tool_usage_rules: str = TOOL_USAGE_RULES,
        clock: Clock = utcnow,
    ) -> None: ...

    def set_domain_prefix(self, domain_id: str, system_prefix: str) -> None: ...
    def set_domain_tools(self, domain_id: str, tools: Sequence[ToolSchema | Mapping[str, Any]]) -> None: ...

    def build_system_message(self, domain_id: str) -> ChatMessage: ...
    # content == f"{domain_prefix.rstrip()}\n\n{tool_usage_rules.strip()}"
    # 仅包含该 domain_id 的静态 system_prefix + 工具使用规范；
    # 严禁拼接当前时间、thread_id、step_count、随机数、任何动态召回内容。
    # domain_id 未注册 -> raise AegisError(ErrorCode.DOMAIN_NOT_FOUND, ...)

    def masked_tool_names(
        self, domain_id: str, allowed_tools: Collection[str] | None = None
    ) -> list[str]: ...
    # allowed_tools is None -> 该 domain 全部工具名，字母升序
    # allowed_tools 非 None -> 与该 domain 工具目录求交集后字母升序（不存在的名字忽略）；
    # 不修改目录、不删除任何历史引用。

    def build_tool_schemas(
        self, domain_id: str, allowed_tools: Collection[str] | None = None
    ) -> list[dict[str, Any]]: ...
    # 每个元素精确为：
    # {"type": "function",
    #  "function": {"name": schema.tool_name, "description": schema.description,
    #               "parameters": schema.parameters}}
    # 列表按 function.name 字母升序（<= masked_tool_names 顺序）。

    def serialize_tool_schemas(self, schemas: Sequence[Mapping[str, Any]]) -> str: ...
    # 按 function.name 升序排序后 json.dumps(..., ensure_ascii=False, sort_keys=True)
    # （嵌套 JSON Schema 键也由 sort_keys 排序，保证字节级稳定）

    def render_tail_note(
        self,
        *,
        now: datetime,
        memories: Sequence[Mapping[str, Any] | Any] = (),
        docs: Sequence[Mapping[str, Any] | Any] = (),
        current_input: str,
    ) -> str: ...

    def build_messages(
        self,
        *,
        domain_id: str,
        history: Sequence[ChatMessage] = (),
        current_input: str,
        memories: Sequence[Mapping[str, Any] | Any] = (),
        docs: Sequence[Mapping[str, Any] | Any] = (),
        now: datetime | None = None,
    ) -> list[ChatMessage]: ...

    def build_context(
        self,
        *,
        domain_id: str,
        history: Sequence[ChatMessage] = (),
        current_input: str,
        memories: Sequence[Mapping[str, Any] | Any] = (),
        docs: Sequence[Mapping[str, Any] | Any] = (),
        allowed_tools: Collection[str] | None = None,
        now: datetime | None = None,
    ) -> ContextBundle: ...
```

`build_messages` 强约束：

1. 返回长度 `len(history) + 2`，顺序固定：
   - `messages[0] = build_system_message(domain_id)`（同一 domain 多次调用、不同 `now` / 不同 `thread` / 不同输入下必须**逐字节相等**）。
   - `messages[1 : 1 + len(history)]` = 按原顺序 `copy.deepcopy(history)`；函数不得过滤、删除、重写、截断或重排任何历史消息。**错误工具消息也必须保留**（`role == "tool"`、`content` 含 `ERROR`/`PRECONDITION_VIOLATION`/`is_error=True` 的消息均原样保留）。
   - `messages[-1] = {"role": "user", "content": render_tail_note(now=..., memories=..., docs=..., current_input=...)}`。
2. `history` 中若存在 `role == "system"` 的消息 → `raise AegisError(ErrorCode.INVALID_HISTORY, ...)`（Message[0] 只能由静态前缀占据）。不修改调用方传入的 `history` 对象。
3. `now = now or self._clock()`；`ensure_utc` 后格式化为 `%Y-%m-%dT%H:%M:%SZ`（UTC，秒精度，带 `Z`）。
4. `render_tail_note` 精确模板（固定段落，空列表输出 `- (无)`）：
   ```
   [当前 UTC 时间] {YYYY-MM-DDTHH:MM:SSZ}
   [本轮召回的双时态记忆]
   {每条形如 "- ({entity_key}) {content}"，或原样 str(item)}
   [本轮召回的 SOP 文档片段]
   {每条形如 "- ({filename 或 doc_id 或 'doc'}) {snippet}"，snippet 优先 child_content，其次 content，再其次 parent_content}
   [用户当前输入]
   {current_input}
   ```
   `memories` / `docs` 支持映射或带同名属性的对象（`MemoryHit`、文档检索结果）；无召回时各保留标题行并输出 `- (无)`。
5. `build_context` 额外返回 `tools = build_tool_schemas(domain_id, allowed_tools)`、`tools_json = serialize_tool_schemas(tools)`；`build_context(...).messages == build_messages(...)`。

### 6.2 `app/core/context/compactor.py`

```python
READ_ARTIFACT_BLOB_TOOL: str = "read_artifact_blob"

class CompactResult(BaseModel):
    text: str                       # 返回给模型上下文的文本：原文或 ARTIFACT_REF
    compacted: bool
    blob_id: str | None = None
    raw_tokens: int
    compressed_tokens: int          # 未压缩时 == raw_tokens
    summary: str | None = None

def format_artifact_ref(
    *,
    blob_id: str,
    tool_name: str,
    raw_tokens: int,
    compressed_tokens: int,
    summary_text: str,
) -> str: ...
# 精确格式（单行，无换行）：
# [ARTIFACT_REF id="{blob_id}" tool="{tool_name}" raw_tokens={raw_tokens} compressed_tokens={compressed_tokens} summary="{summary_text}" hint="Call read_artifact_blob(blob_id, keyword, offset, limit) if exact lines are needed."]

class ContextCompactor:
    def __init__(
        self,
        *,
        session_factory: SessionFactory = async_session_factory,
        event_publisher: EventPublisher | None = None,   # 默认 RedisEventPublisher()
        clock: Clock = utcnow,
        threshold_tokens: int | None = None,              # 默认 settings.COMPACT_THRESHOLD_TOKENS (800)
        encoding_name: str = "cl100k_base",
    ) -> None: ...

    def count_tokens(self, text: str) -> int: ...
    # tiktoken.get_encoding(encoding_name)（模块级缓存）；enc.encode(text, disallowed_special=())

    def build_summary(self, raw_text: str, *, max_tokens: int = 150) -> str: ...
    # 确定性、单行（不含 \n）、双引号全部替换为单引号，cl100k_base 计数 <= max_tokens。
    # 必须保留：总行数（"lines=<splitlines 行数>"）、错误码统计（正则 \bERR_[A-Z0-9_]+\b 的
    # 计数，按 (-count, code) 排序取前若干，形如 "codes=ERR_OOM_HEAP_512MB=3,ERR_TIMEOUT_UPSTREAM_504=2"）、
    # 首条与末条非空关键行（形如 "first=...; last=..."）。
    # 预算不足时优先缩短 first/last 行文本与 codes 条数，再整体截断；绝不删掉 lines 与至少 1 个错误码（若有）。

    async def compact_tool_output(
        self,
        *,
        thread_id: str,
        tool_name: str,
        raw_content: str,
    ) -> CompactResult: ...

    async def read_artifact_blob(
        self,
        blob_id: str,
        keyword: str = "",
        offset_lines: int = 0,
        limit_lines: int = 40,
    ) -> str: ...
```

`compact_tool_output` 语义：

1. `raw_tokens = self.count_tokens(raw_content)`。
2. 若 `raw_tokens <= threshold_tokens`（阈值判断严格为 `>`，等于不压缩）：返回
   `CompactResult(text=raw_content, compacted=False, blob_id=None, raw_tokens=raw_tokens, compressed_tokens=raw_tokens, summary=None)`；**不写库、不发事件**。
3. 超过阈值时：
   - `blob_id = f"blob_{uuid4().hex[:8]}"`（正则 `^blob_[0-9a-f]{8}$`）；
   - `summary_text = self.build_summary(raw_content)`；
   - `compressed_tokens = self.count_tokens(summary_text)`（必须 `<= 150`）；
   - `ref_text = format_artifact_ref(blob_id=..., tool_name=..., raw_tokens=..., compressed_tokens=..., summary_text=summary_text)`；
   - **一次事务**写入 `artifact_blobs`：
     ```sql
     INSERT INTO artifact_blobs
       (blob_id, thread_id, source_tool, summary_text, raw_content,
        raw_tokens, compressed_tokens, created_at)
     VALUES
       (:blob_id, :thread_id, :source_tool, :summary_text, :raw_content,
        :raw_tokens, :compressed_tokens, :now)
     ```
     `source_tool = tool_name`；`raw_content` 必须与传入原文完全一致；`thread_id` 必须已存在于 `sessions`（FK）。
   - 事务提交后发布 SSE 事件（一次）：
     `await event_publisher.publish(thread_id, "context_compact", {"blob_id": blob_id, "tool": tool_name, "raw_tokens": raw_tokens, "compressed_tokens": compressed_tokens, "summary": summary_text})`
     —— 5 个键与 SPEC 8.2 `context_compact` 的 data 完全一致。
   - 返回 `CompactResult(text=ref_text, compacted=True, blob_id=blob_id, raw_tokens=raw_tokens, compressed_tokens=compressed_tokens, summary=summary_text)`。

`read_artifact_blob` 回读语义（内置只读工具）：

1. 按 `blob_id` 查询 `artifact_blobs.raw_content`；不存在 → `raise ArtifactNotFound(f"blob not found: {blob_id}")`（code=`ARTIFACT_NOT_FOUND`）。
2. `lines = raw_content.splitlines()`；`total_lines = len(lines)`。
3. 若 `keyword` 非空：`matched_indices = [i for i, line in enumerate(lines) if keyword.casefold() in line.casefold()]`（0 起始、**大小写不敏感**的子串匹配）；`matched_lines = [i + 1 for i in matched_indices]`（全部匹配的 1 起始行号）；候选行集合 = `matched_indices`。
   若 `keyword` 为空：`matched_lines = []`；候选行集合 = `list(range(len(lines)))`。
4. 从候选集合取 `offset_lines` 起始（0 起始下标，负值按 0）、最多 `limit_lines` 条（负值按 0）→ `selected_indices`；`line_numbers = [i + 1 for i in selected_indices]`；`content = "\n".join(lines[i] for i in selected_indices)`。
5. 返回值是 JSON 字符串（`json.dumps(obj, ensure_ascii=False, sort_keys=True)`）：
   `{"blob_id": ..., "total_lines": int, "keyword": str, "offset_lines": int, "limit_lines": int, "matched_lines": [int...], "line_numbers": [int...], "content": str}`。
   默认 `offset_lines=0, limit_lines=40` 返回第 1–40 行；按关键字 `"ERR_OOM_HEAP_512MB"` 可定位到对应行并在 `content` 中保留完整错误码文本。

---

## 7. 父子文档入库流水线：`app/core/ingestion/pipeline.py`

```python
class ChunkDraft(BaseModel):
    parent_content: str
    child_content: str
    metadata: dict[str, Any] = Field(default_factory=dict)

class IngestResult(BaseModel):
    doc_id: str             # UUID 字符串
    domain_id: str
    filename: str
    chunks_count: int       # 子切片（knowledge_chunks 行）数
    parent_count: int       # 唯一父块数

class ParentChildChunker:
    def __init__(
        self,
        *,
        parent_max_chars: int = 1200,
        child_size: int = 300,
        child_overlap: int = 50,
    ) -> None: ...
    # 校验：child_size > 0；0 <= child_overlap < child_size；parent_max_chars >= 1；
    # 不满足 -> raise AegisError(ErrorCode.INVALID_ARGUMENTS, ...)

    def split(self, raw_markdown: str) -> list[ChunkDraft]: ...
    # 空/纯空白原文 -> raise AegisError(ErrorCode.INVALID_ARGUMENTS, ...)

class IngestionPipeline:
    def __init__(
        self,
        *,
        session_factory: SessionFactory = async_session_factory,
        embedder: Embedder | None = None,
        chunker: ParentChildChunker | None = None,     # 默认 ParentChildChunker()
        clock: Clock = utcnow,
        bump_version: Callable[[str], Awaitable[int]] = redis_ops.bump_domain_version,
    ) -> None: ...

    async def ingest_markdown(
        self,
        *,
        domain_id: str,
        filename: str,
        raw_markdown: str,
    ) -> IngestResult: ...
```

`ParentChildChunker.split` 确定性规则：

1. 换行归一：`raw_markdown.replace("\r\n", "\n").replace("\r", "\n").strip()`；为空则 `INVALID_ARGUMENTS`。
2. **父块切分**：按行扫描，遇到匹配 `^#{1,6}\s+` 的标题行开启新 section（标题行保留在 section 文本内；`section_title = 去掉前导 # 与空白后的标题文本`，首个标题前的前言 section 的 `section_title = ""`）。没有标题时整篇为一个 section。
3. 每个 section 若长度 `<= parent_max_chars` → 1 个父块；否则按空行段落（`re.split(r"\n\s*\n", section)`）贪心拼接为不超过 `parent_max_chars` 的组（段落间以一个 `\n\n` 连接）；单个段落超限时按 `parent_max_chars` 硬切。每个父块 `.strip()` 后非空才保留。
4. **子块切分**：对每个父块 `parent`：
   ```
   start = 0
   while start < len(parent):
       child = parent[start : start + child_size].strip()
       若 child 非空：产出 ChunkDraft(
           parent_content=parent,
           child_content=child,
           metadata={"section_title": title, "parent_index": global_parent_index,
                     "child_index": index_within_parent},
       )
       if start + child_size >= len(parent): break
       start += child_size - child_overlap
   ```
   `parent_index` 为全文档父块 0 起始全局序号；`child_index` 为父块内 0 起始序号。子块内容必须是父块内容的连续子串（允许首尾 strip）。
5. `IngestResult.doc_id` 取自 `knowledge_documents.doc_id`；`parent_count` 为不同 `metadata["parent_index"]` 数量。

`ingest_markdown` 步骤：

1. `filename.strip()` 非空、`raw_markdown` 非空，否则 `INVALID_ARGUMENTS`；`embedder is None` → `EmbeddingError`。
2. `drafts = chunker.split(raw_markdown)`（空结果 → `INVALID_ARGUMENTS`）。
3. **事务外**批量计算 Embedding：`vectors = await embedder.embed([d.child_content for d in drafts])`；数量不等、维度 `!= settings.EMBEDDING_DIM`、含 NaN/Inf → `EmbeddingError`。
4. 单个事务（`async with session_factory() as session: async with session.begin():`）：
   - 校验 domain 存在：`SELECT 1 FROM domains WHERE domain_id = :domain_id`；不存在 → `raise AegisError(ErrorCode.DOMAIN_NOT_FOUND, ...)`；
   - `INSERT INTO knowledge_documents (domain_id, filename, raw_markdown, created_at) VALUES (:domain_id, :filename, :raw_markdown, :now) RETURNING doc_id::text`；
   - 逐条 `INSERT INTO knowledge_chunks (doc_id, domain_id, parent_content, child_content, embedding, metadata_json) VALUES (:doc_id, :domain_id, :parent_content, :child_content, CAST(:embedding AS vector), CAST(:metadata_json AS jsonb))`，其中 `metadata_json = canonical_json(draft.metadata)`。
5. 事务提交后 `await self.bump_version(domain_id)` **一次**（knowledge 更新同样触发语义缓存版本失效，SPEC 5.2）。
6. 返回 `IngestResult(doc_id=doc_id, domain_id=domain_id, filename=filename, chunks_count=len(drafts), parent_count=parent_count)`。

---

## 8. 可测试性契约（QA 写测试必读）

### 8.1 环境与运行方式

- 测试沿用 Stage 1 的双默认与 skip 策略：`AEGIS_TEST_HOST` 覆盖；容器内（`/.dockerenv` 或 `/run/.containerenv` 存在）默认 `postgres` / `redis`，宿主机默认 `127.0.0.1`；在 import `app.*` 之前把 `DATABASE_URL`、`REDIS_URL` 等 `setdefault` 进环境变量。
- 依赖缺失或 PostgreSQL / Redis 不可达时用例 `pytest.skip`，不得让 collect 失败。
- 命令（仓库根执行，使用 `backend/.venv` 的 Python 或激活 venv）：
  ```bash
  cd backend && .venv/bin/pytest tests/test_memory_bitemporal.py tests/test_saga_rollback.py tests/test_context_compaction.py -v
  ```
- 当前 `backend/.venv` 已含 `sqlalchemy`、`asyncpg`、`redis`、`tiktoken`、`pgvector`、`pydantic`；**未安装** `langchain-core` / `langgraph` / `fastapi` 相关编排依赖。三大引擎与其测试**不得** import 这些包，也不得启动 FastAPI / LangGraph。
- 当前宿主机 PostgreSQL `127.0.0.1:5432`（库 `aegisflow`，用户 `aegis` / `aegis_pass`）与 Redis `127.0.0.1:6379/0` 已运行；`backend/app/db/init.sql` 的 10 张表已建好。

### 8.2 数据库 / 会话夹具与清理（真实 PG / Redis）

所有核心类都通过 `session_factory=app.db.postgres.async_session_factory` 直接连接真实 PostgreSQL；`ContextManager` 为纯内存类，不需要数据库 / Redis。

**必须准备的前置行（外键要求）**：

| 场景 | 必须预先插入 |
|---|---|
| `MemoryEngine.*` / `IngestionPipeline.ingest_markdown` | `domains` 行（`domain_id` 权威取值：记忆/入库可用测试唯一 `domain_id`；Saga 必须用 `it_ops` / `industrial_scada` 才能命中政策） |
| `SagaCoordinator.begin_transaction` / `execute_tool` | `domains` 行 + `sessions` 行（`thread_id` 唯一，`domain_id` 外键） |
| `ContextCompactor.compact_tool_output` / `read_artifact_blob` | `domains` 行 + `sessions` 行（`artifact_blobs.thread_id` 外键） |

示例建行 SQL（测试内用 `asyncpg` 或 `AsyncSession.execute(text(...))` 执行）：

```sql
INSERT INTO domains (domain_id, display_name, description, system_prefix, mcp_endpoint)
VALUES (:domain_id, :display_name, :description, :system_prefix, :mcp_endpoint)
ON CONFLICT (domain_id) DO NOTHING;

INSERT INTO sessions (thread_id, domain_id, title, status)
VALUES (:thread_id, :domain_id, 'stage2-test', 'ACTIVE');
```

推荐取值：记忆 / 入库测试用 `domain_id = f"test_{uuid4().hex[:10]}"`（可自由建删）；Saga 测试使用 `it_ops` / `industrial_scada` 并 `ON CONFLICT DO NOTHING`，只清理本用例创建的 `thread_id` 与 `entity_key`；`thread_id = f"test-{uuid4().hex}"` 全测试唯一。**不要**删除共享的 `it_ops` / `industrial_scada` domains 行。

清理顺序（`try/finally`，按 FK 依赖）：

```sql
DELETE FROM saga_steps
WHERE tx_id IN (SELECT tx_id FROM saga_transactions WHERE thread_id = :thread_id);
DELETE FROM saga_transactions WHERE thread_id = :thread_id;
DELETE FROM artifact_blobs WHERE thread_id = :thread_id;
DELETE FROM run_traces WHERE thread_id = :thread_id;
DELETE FROM sessions WHERE thread_id = :thread_id;
DELETE FROM knowledge_chunks WHERE domain_id = :domain_id;
DELETE FROM knowledge_documents WHERE domain_id = :domain_id;
DELETE FROM memories WHERE domain_id = :domain_id;      -- 同表自引用 FK，一条语句删全量
DELETE FROM domains WHERE domain_id = :domain_id;        -- 仅删除本用例自建的唯一 domain
```

Redis 清理：释放测试用锁、删除本用例的自建键：

```python
await redis_client.delete(lock_key(domain_id, target_entity))
await redis_client.delete(domain_version_key(domain_id))
await redis_client.delete(stream_key(thread_id))
```

Fixture 结束时调用 `await postgres.dispose_engine()` 与 `await redis_ops.close_redis()`（或复用 Stage 1 的 autouse fixture 模式），避免连接池告警。

### 8.3 确定性替身（全部按端口 Protocol 实现）

```python
class FakeEmbedder:
    def __init__(self, mapping: dict[str, list[float]] | None = None) -> None: ...
    async def embed(self, texts: list[str]) -> list[list[float]]: ...
    # 建议提供 helper：unit_vector(*weighted_keywords) 生成 1536 维确定性向量；
    # 同内容 → 相同向量（PERSISTENT 去重触发 >=0.92）；正交向量 → 相似度 ~0（不重复）；
    # 向量非零，长度必须 == settings.EMBEDDING_DIM。

class FakeMcpCaller:
    def __init__(self, handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]]) -> None: ...
    async def call_tool(self, domain_id: str, tool_name: str, args: dict[str, Any]) -> dict[str, Any]: ...
    # 记录 self.calls: list[tuple[domain_id, tool_name, args]]；
    # handler 抛异常即模拟工具失败（如 apply_config_patch 抛 RuntimeError("TOOL_EXECUTION_FAILED: ...")）。

class RecordingPublisher:
    def __init__(self) -> None: self.events: list[tuple[str, str, dict[str, Any]]] = []
    async def publish(self, thread_id: str, event: str, data: dict[str, Any]) -> Any: ...

class RecordingLockManager:
    def __init__(self, conflict_keys: set[tuple[str, str]] | None = None) -> None: ...
    async def acquire(self, domain_id: str, entity_key: str, ttl: int = 30) -> str | None: ...
    async def release(self, domain_id: str, entity_key: str, token: str) -> bool: ...
    # 或直接用真实 RedisLockManager / redis_ops.acquire_lock 验证互斥。

sleep_calls: list[float] = []
async def fake_sleep(seconds: float) -> None:
    sleep_calls.append(seconds)
```

典型构造（不启动 FastAPI / LangGraph）：

```python
engine = MemoryEngine(session_factory=async_session_factory, embedder=FakeEmbedder(),
                      clock=lambda: FROZEN_NOW)
report = await engine.upsert_memories(domain_id, [MemoryCandidate(...)], source_thread=thread_id)

coordinator = SagaCoordinator(
    mcp_caller=FakeMcpCaller(...),
    session_factory=async_session_factory,
    lock_manager=RecordingLockManager(),       # 或留空使用真实 Redis
    event_publisher=RecordingPublisher(),
    clock=lambda: FROZEN_NOW,
    sleep=fake_sleep,
)
tx_id = await coordinator.begin_transaction(thread_id=thread_id, domain_id="it_ops")
outcome = await coordinator.execute_tool(
    tx_id=tx_id, tool_name="create_incident_ticket",
    args={"service": "payment-svc", "title": "t", "severity": "P2"},
    executed_tools={"get_service_metrics"},
)

compactor = ContextCompactor(
    session_factory=async_session_factory,
    event_publisher=RecordingPublisher(),
    threshold_tokens=800,
)
result = await compactor.compact_tool_output(thread_id=thread_id, tool_name="fetch_service_logs",
                                              raw_content="...\n" * 300)
```

### 8.4 可直接使用的测试数据约定

- `MemoryEngine` 的 `as_of` 历史检索：可先通过 `upsert_memories` 写入旧版本（`valid_from = now - 14d`），再用注入的 `clock` 推进或直接 SQL 修改 `valid_from/valid_to` 构造区间；断言半开区间 `[valid_from, valid_to)`。种子内容示例见 SPEC 9.3。
- pgvector 文本字面量：`vec_literal(v) = "[" + ",".join(f"{x:.6f}" for x in v) + "]"`，SQL 中用 `CAST(:v AS vector)`。
- `saga_transactions.status` 合法值只有 `RUNNING / COMMITTED / COMPENSATING / ROLLED_BACK / FAILED`；`saga_steps.status` 只有 `EXECUTED / COMPENSATED / COMPENSATE_FAILED`。
- 验证回滚时，假 `McpCaller` 的失败工具默认抛 `RuntimeError("TOOL_EXECUTION_FAILED: simulated")`；失败调用重试 3 次（`max_retries=2`）后回滚。断言补偿调用顺序为 `step_order DESC` 且补偿参数来自 `result.ticket_id` / `result.previous_replicas` / `result.patch_id` / `result.event_id`。

---

## 9. QA 必测断言清单（按 DoD 对应）

### 9.1 `backend/tests/test_memory_bitemporal.py`

1. `upsert_memories` PERSISTENT 相似度 `>= 0.92` 跳过（`SKIPPED_DUPLICATE`，库里仍 1 行，Redis 版本不变）；相似度低时插入（2 行）。
2. EVOLVING 演进：旧行**仍在库中**，`valid_to == frozen now`、`superseded_by == 新行 id`；新行 `valid_to IS NULL`；同一事务内要么都成功要么都不写（可通过注入失败验证不半写）。
3. `retrieve_memories` `as_of=None` 只返回现行（新 12.0 MPa 而非旧 10.0 MPa）；`as_of` 落在旧区间返回旧版本（10.0 MPa）；`PERSISTENT` 事实在两种查询下都保留。
4. RRF 精确得分：构造两侧排名，断言 `score == 1/(60+rank_vec) + 1/(60+rank_fts)`（仅单侧匹配时另一侧为 0），`ORDER BY score DESC, id ASC`；验证 `ROW_NUMBER` 1 起始、Top 20 限制（第 21 个向量近邻不得获向量分）。
5. `domain_id` 严格隔离；写入后 `bump_version` 恰好调用一次（或 Redis `aegis:ver:{domain_id}` 递增）；全量跳过时不递增。
6. `get_timeline` 按 `valid_from ASC` 返回全部版本（含已关闭行）。

### 9.2 `backend/tests/test_saga_rollback.py`

1. 模型 / 注册表：`TOOL_POLICIES` 覆盖 it_ops 7 个（含 `rollback_config_patch`）与 industrial_scada 5 个，风险级别 / 前置 / 补偿工具与 SPEC 9.1/9.2 一致；`WRITE_REVERSIBLE` 缺 `compensate_tool` 校验失败。
2. `validate_preconditions` 抛 `PreconditionViolation`，`str(exc)` 精确等于 `PRECONDITION_VIOLATION: Must execute {missing} before calling {tool_name}`（多项缺失按 policy 顺序以 `", "` 连接）。
3. `execute_tool` 前置缺失：outcome `PRECONDITION_VIOLATION`，`FakeMcpCaller.calls == []`，无 `saga_steps`，无锁获取。
4. 锁冲突：`RecordingLockManager(conflict_keys={("it_ops", "payment-svc")})`（或真实 Redis 预占锁）下非 READ 返回 `LOCK_CONFLICT`，MCP 未被调用；成功路径锁被释放一次。
5. 正向压栈：按 `get_service_metrics` → `create_incident_ticket` → `scale_deployment` 成功调用，`saga_steps` 两行 `step_order` 1、2，`status='EXECUTED'`，`compensate_tool` / `compensate_args` 正确（`scale_deployment` 的 `replicas` 来自 `result.previous_replicas`）。
6. 重试退避：假 caller 前两次抛错第三次成功 → `attempts=3`，`sleep_calls == [0.5, 1.5]`，outcome SUCCEEDED；三次均失败 → `attempts=3`、`sleep_calls == [0.5, 1.5]`、不再等待。
7. LIFO 回滚：`create_incident_ticket` 成功、`scale_deployment` 成功、`apply_config_patch` 三次失败 → 自动回滚调用顺序为 `scale_deployment(service, replicas=previous_replicas)` → `cancel_incident_ticket(ticket_id=...)`；`saga_transactions.status == 'ROLLED_BACK'`，`error_message` 含 `TOOL_EXECUTION_FAILED`；两条 `saga_steps.status == 'COMPENSATED'`；发布一条 `saga_rollback` 事件，`steps` 顺序与补偿顺序一致且含 `tool/compensate_tool/status`。
8. 补偿失败：补偿调用抛错 → 对应 `COMPENSATE_FAILED`，其余继续补偿，最终 `saga_transactions.status == 'FAILED'`，`RollbackReport.status == 'FAILED'`；重复调用 `rollback_transaction` 幂等、不再调用 MCP / 不再发事件。
9. HITL：
   - 前置未满足时调用 `set_well_valve_state` → `PRECONDITION_VIOLATION`（不是 `HITL_REQUIRED`）；
   - 前置满足后 → `HITL_REQUIRED`，`hitl_request.to_payload()` 键为 `tx_id/tool/risk_level/impact_diff/editable_args`，`impact_diff` 含 `target_entity/current_value/proposed_value/risk_description`，MCP 未被调用；
   - `suspend_for_hitl` 后 `sessions.status == 'INTERRUPTED'` 且发布 `hitl_interrupt` 事件；
   - `resume_hitl(reject)` → `HITL_REJECTED`、此前可逆步骤被 LIFO 补偿、`sessions.status == 'ACTIVE'`；
   - `resume_hitl(approve)` → 按原参数执行成功；
   - `resume_hitl(edit)` → 实际传给 MCP 的 args 为原 args 叠加 `edited_args`。
10. `commit_transaction` 将 RUNNING 置 COMMITTED；对已 ROLLED_BACK / COMMITTED 事务再调 `execute_tool` 抛 `SAGA_TRANSACTION_NOT_ACTIVE`。

### 9.3 `backend/tests/test_context_compaction.py`

1. `build_messages`：`len == len(history)+2`；`messages[0]` 对同 domain 在不同 `now`、不同历史、不同输入下完全相等，且不包含 `thread_id`、时间戳或动态召回内容；`system_prefix + 工具规范` 固定。
2. `build_tool_schemas` / `serialize_tool_schemas`：工具按 `function.name` 升序；相同目录不同插入顺序的序列化结果字节相等；参数 Schema 的键顺序经 `sort_keys=True` 归一；`allowed_tools` 掩码只限制当前暴露工具，历史中外来工具调用消息不丢失；`tool_calls` 中引用的工具名即使被掩码也不得从 schema 目录删除（目录本身不变）。
3. 历史保真：含 `role="tool"` 且 `is_error=True` 或内容含 `TOOL_EXECUTION_FAILED` / `PRECONDITION_VIOLATION` 的消息原样保留在 `messages[1:-1]`；传入 `history` 中的 system 消息触发 `INVALID_HISTORY`；输入 `history` 不被原地修改。
4. 尾注：`messages[-1]` 包含 `2026-01-02T03:04:05Z`（冻结 clock）、召回记忆 `entity_key/content`、召回文档片段、`current_input`；空召回时仍含两个标题与 `- (无)`。
5. 压缩阈值：`raw_tokens <= 800` 不压缩（`compacted=False`，`text == raw_content`，无 `artifact_blobs` 行、无 `context_compact` 事件）；恰好 800 不压缩、801 压缩（用 `count_tokens` 构造边界文本）。
6. 长日志压缩：`raw_tokens > 800` → `blob_id` 匹配 `^blob_[0-9a-f]{8}$`；`artifact_blobs` 行 `source_tool/raw_content/raw_tokens/compressed_tokens/summary_text` 与返回一致，`thread_id` 正确；`summary` 用 tiktoken 计数 `<= 150`；`compressed_tokens == count_tokens(summary)` 且 `< raw_tokens * 0.25`（用 ≥300 行模拟日志或 `fetch_service_logs` 的 `raw_text`）；`result.text == format_artifact_ref(...)` 且逐字匹配 SPEC 6.3 的 `[ARTIFACT_REF id="..." tool="..." raw_tokens=... compressed_tokens=... summary="..." hint="Call read_artifact_blob(blob_id, keyword, offset, limit) if exact lines are needed."]`；事件 `context_compact` 的 5 个键与值正确。
7. 回读：`read_artifact_blob(blob_id)` 返回 JSON 解析后 `line_numbers == [1..40]` 且 `content` 为前 40 行；`offset_lines=40, limit_lines=10` 对应第 41–50 行；`keyword="ERR_OOM_HEAP_512MB"`（或 `"ERR_TIMEOUT_UPSTREAM_504"`）的 `content` 包含完整错误码与行号；关键词大小写不敏感；未知 `blob_id` 抛 `ARTIFACT_NOT_FOUND`。
8. 入库流水线：构造带 `##` 标题的 Markdown，`ParentChildChunker.split` 的每个 draft 满足 `child_content in parent_content`、`metadata` 三键齐全、`parent_index` 全局递增；`IngestionPipeline.ingest_markdown` 后 `knowledge_documents` 1 行、`knowledge_chunks` 行数 == `chunks_count`、每行 `embedding` 维度 1536、`metadata_json` 与 `canonical_json` 一致、`bump_version` 调用一次；空文本 / 非法 chunker 参数 → `INVALID_ARGUMENTS`；domain 不存在 → `DOMAIN_NOT_FOUND`；embedder 返回维度错误 → `EMBEDDING_ERROR`。

---

## 10. 待明确 / 假设

1. **消息类型**：Stage 2 以 OpenAI Chat dict 表示消息（不依赖 `langchain_core`，当前测试 venv 未安装）；Stage 3 图编排在其边界做 `BaseMessage` 转换。
2. **Embedder 真实实现**：Stage 2 只定义 `Embedder` 端口与注入点，不实现 OpenAI-compatible HTTP 调用；Stage 3/6 负责提供真实实现并注入 `MemoryEngine` / `IngestionPipeline`。未注入 `embedder` 且需要计算向量时抛 `EMBEDDING_ERROR`。
3. **EVOLVING 演进判定**：引擎内确定性执行「同 `entity_key` 存在现行 `EVOLVING` 行即视为演进（关闭旧行并插入新行）」；不调用额外的 LLM 轻量判断（Stage 2 无该依赖）。现行 `PERSISTENT` 行不因 EVOLVING 写入被关闭，严格按 SPEC 6.1 字面。
4. **PERSISTENT 相似度**：与同 `entity_key` 的全部现行行逐一比较，任一 `>= 0.92` 即跳过；不关闭现行行、不新增版本链（SPEC 6.1 字面）。
5. **旧行 `valid_to` 取值**：统一取注入 `clock()` 的当前时刻 `now`（而非新行显式传入的历史 `valid_from`），遵循 SPEC 6.1「`valid_to = NOW()`」。
6. **HITL `impact_diff.current_value`**：工具执行前无统一的状态读取接口，由调用方（Stage 3 图节点）通过 `current_value` 参数提供；缺省为 `None`。`proposed_value` 为本次调用 args；`target_entity` 走 `resolve_target_entity`。
7. **IRREVERSIBLE 审计步骤**：`IRREVERSIBLE` 工具成功执行也在 `saga_steps` 落一行（`compensate_tool=NULL`、`status='EXECUTED'`）；回滚查询按 `compensate_tool IS NOT NULL` 排除，不影响 LIFO 补偿链。
8. **补偿不重试**：SPEC 6.2 的 `max_retries` 指数退避只约束 forward 工具执行；补偿工具设计为幂等，按单次调用落 `COMPENSATED` / `COMPENSATE_FAILED` 并继续后续步骤。
9. **SSE 事件归属**：`SagaCoordinator` 发布 `saga_rollback`（回滚完成时）与 `hitl_interrupt`（仅 `suspend_for_hitl`）；`ContextCompactor` 发布 `context_compact`；`tool_call` / `node_update` / `token_delta` 等由 Stage 3 图节点产生。事件均通过注入的 `EventPublisher`，默认走 Redis `aegis:stream:{thread_id}`。
10. **压缩摘要 Token 口径**：`compressed_tokens` 指结构化摘要 `summary_text` 的 tiktoken 计数（不是完整 `ARTIFACT_REF` 行文本的计数）；`ARTIFACT_REF` 文本中的 `summary` 引号内文本不含双引号与换行。
11. **策略真源**：`policy.TOOL_POLICIES` 在后端内硬编码 SPEC 9.1/9.2 全量（含 `rollback_config_patch`）；`mcp_servers/` 的 `TOOL_POLICIES` 由另一任务同步补齐第 7 个工具，不在 Stage 2 本契约的写入范围。
12. **测试文件归属**：任务只规定三份测试文件名；父子入库流水线测试建议并入 `test_context_compaction.py`（或 QA 另建 `test_ingestion_pipeline.py`，不修改本契约）。

### 10.1 已拍板事项（2026-12-16，用户授权按主理人建议执行）

1. **真实 Embedder 与 LLM 抽取**：真实 OpenAI 兼容 Embedder 与 `memory_writer` 的 LLM 结构化抽取延后到 Stage 3 实现；Stage 2 保持端口 + 注入点边界。实现时只从 `app/config.py` 读取 `OPENAI_API_KEY / OPENAI_BASE_URL / LLM_MODEL / EMBEDDING_MODEL / EMBEDDING_DIM`，不得硬编码供应商参数，返回向量必须为 1536 维。
2. **knowledge_chunks 检索接口**：`knowledge_chunks` 的混合检索/父文档召回接口在 Stage 3 图节点消费前先冻结签名（建议与 `MemoryEngine.retrieve_memories` 同为参数化 SQL，返回父文档片段）；Stage 2 的 `ingestion/pipeline.py` 保持仅负责父子切片入库，不擅自扩展未冻结接口。
3. **COMPENSATE_FAILED 错误文本**：不改锁定的 `saga_steps` DDL（无 `error` 列）；接受实例级错误缓存 + 确定性兜底文案（`compensation failed for <tool>`），重启后不保证还原原始错误文本。
4. **幂等重入回滚的 `reason`**：确认取库中已落盘的 `saga_transactions.error_message`，缺失时才回退本次调用参数。
5. **`commit_transaction` 非 RUNNING 状态**：确认对非 RUNNING 且存在的事务返回 `SAGA_TRANSACTION_NOT_ACTIVE`（与 `execute_tool`/`rollback_transaction` 一致）。
6. **Stage 3 排期**：用户要求暂时不动 Stage 3；上述第 1、2 项在 Stage 3 开工时落实，第 3–5 项作为已被接受的行为基线。
