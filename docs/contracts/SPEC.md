> 类型：契约
> 读者：改代码前后需要确认「现在必须成立什么」的工程师与编码助手
> 真源：backend/app/db/init.sql、backend/app/core/、backend/app/core/graph/、backend/app/api/、backend/app/seed/bootstrap.py、mcp_servers/*/server.py、evals/runner.py 与 backend/tests/
> 更新触发：改 DDL、Redis 键、引擎算法、图节点、REST/SSE、MCP 工具或种子数据时同批修改
> 规模上限：300

# AegisFlow 系统契约（SPEC）

## 范围

本契约锁定 AegisFlow 运行时整套技术事实：技术栈、数据表、Redis 原子操作、三大核心引擎、LangGraph 状态机、REST/SSE、内置 MCP 工具、种子数据、前端职责与离线评测，以及各交付面的验收口径。REST/SSE 字段与引擎签名另有专文 [API_SSE](API_SSE.md) 与 [ENGINE_INTERFACES](ENGINE_INTERFACES.md)，两处不一致时以其实际行为为准并在同批修正本契约；编码、错误码与协作流程归 [CODING](../conventions/CODING.md) 与 [GIT_AND_TESTING](../conventions/GIT_AND_TESTING.md)。


## 条款

REST/SSE 字段以 [API_SSE](API_SSE.md) 为准，引擎签名以 [ENGINE_INTERFACES](ENGINE_INTERFACES.md) 为准；跨章引用的章节号均为本文编号。

### 1.1 系统目标与边界

AegisFlow 是基于 FastAPI + LangGraph 1.0 + PostgreSQL（pgvector）+ Redis + MCP + React Monorepo 的高可靠通用多智能体运行时，交付四项能力：

1. **双时态与易变度分层记忆**：事实带有效期，持久事实与易变事实分层，冲突以版本链覆盖，可按历史时间点回溯。
2. **确定性前置护栏与 Saga 补偿**：工具执行前用代码校验前置只读依赖；可逆写操作记录补偿并在失败或拒绝时逆序回滚；不可逆操作挂起状态机等待人工预演审批（HITL）。
3. **KV-Cache 友好与可逆指针上下文**：静态系统前缀与工具定义字节级稳定；超长工具观测落盘并替换为可逆指针摘要；失败调用记录保留。
4. **多端解耦前端与 MCP 行业插件**：Monorepo 抽离无 DOM 依赖的 `agent-sdk` 并交付 Web 控制台，内置 `it_ops` 与 `industrial_scada` 两套 MCP Server 验证跨场景泛化。

### 1.2 锁定技术栈与版本

| 模块 | 锁定技术栈 | 最低版本 / 镜像 |
| --- | --- | --- |
| Monorepo | pnpm workspace | pnpm ≥ 9.0，Node.js ≥ 20（根 `package.json` 的 `engines`） |
| 前端 SDK | TypeScript + Zustand，ESM 包 | typescript ≥ 5.5，zustand ≥ 5.0 |
| Web 控制台 | React + Vite + Tailwind CSS + Lucide + Recharts | react ≥ 18.3，vite ≥ 6.0，tailwindcss ≥ 3.4 |
| 后端运行时 | Python + FastAPI + Uvicorn + Pydantic v2 | Python ≥ 3.11，fastapi ≥ 0.115，pydantic ≥ 2.9 |
| 智能体编排 | LangGraph + Postgres Checkpointer + langchain-openai | langgraph ≥ 1.0，langgraph-checkpoint-postgres ≥ 2.0，langchain-openai ≥ 0.3 |
| 工具协议与容器 | 官方 MCP Python SDK（Streamable HTTP）+ Docker Compose v2 | `mcp >= 1.2,<2`（2.x 改名 MCPServer，不得升 2）；默认 `docker compose up --build -d` 起全栈 |
| 主库与向量库 | PostgreSQL + pgvector + SQLAlchemy Async + asyncpg | `pgvector/pgvector:pg16`，sqlalchemy ≥ 2.0 |
| 缓存与锁 / 分词与测试 | Redis + redis-py Async；tiktoken + pytest + pytest-asyncio + httpx | `redis:7-alpine`，redis ≥ 5.2；tiktoken ≥ 0.8，pytest ≥ 8.0 |

**模型接口约定**：LLM 与 Embedding 一律走 OpenAI 兼容协议，模型名、端点与密钥只从 `Settings` 读取，可指向 OpenAI、DeepSeek、Qwen、vLLM 等兼容端点。

### 1.3 Monorepo 布局

| 路径 | 职责 |
| --- | --- |
| `packages/agent-sdk/src/` | `types.ts`（SSE、Trace、Memory、Saga、HITL 类型）、`sseClient.ts`（基于 fetch ReadableStream 的解析器）、`apiClient.ts`（REST 封装）、`store.ts`（Zustand vanilla 状态机）、`uploadLifecycle.ts` |
| `apps/web/src/` | `App.tsx`（顶部场景切换 + 左右分栏工作台）、`agentStore.ts`（用 `createAgentStore` 创建唯一 store）、`components/` 核心面板与辅助组件、`lib/` 纯函数 |
| `backend/app/` | `main.py`（FastAPI 入口与 lifespan）、`runtime.py`（依赖装配与图执行驱动）、`config.py`、`db/`（`init.sql`、`postgres.py`、`redis_client.py`）、`core/`（memory / saga / context / ingestion / knowledge / graph / llm / tracing / logging / redaction / stream / errors / ports）、`mcp_client/registry.py`、`api/`、`seed/bootstrap.py` |
| `backend/tests/` | 引擎单测（`test_memory_bitemporal.py`、`test_saga_rollback.py`、`test_context_compaction.py`）、基础设施与图/API/注册表/种子/评测测试、端到端剧本 `test_e2e_workflows.py` |
| `mcp_servers/` | `it_ops_server/server.py`（端口 8101）、`industrial_scada_server/server.py`（端口 8102），各带 Dockerfile |
| `evals/` | `dataset.json`、`dataset.schema.json`、`runner.py`（离线评测执行器）、`live_check.py`（一致性核对） |
| `docs/` | `contracts/` 契约（SPEC、数据模型与缓存、REST/SSE、引擎接口、架构决策）、`conventions/` 规范（编码、交付流程、Git/测试）、`assets/` 演示 GIF |

### 1.4 环境配置与容器编排

### 1.4.1 环境变量（`.env.example`）

| 分组 | 键与默认值 |
| --- | --- |
| LLM 与 Embedding | `OPENAI_API_KEY=sk-your-key`、`OPENAI_BASE_URL=https://api.openai.com/v1`、`LLM_MODEL=gpt-4o-mini`、`EMBEDDING_MODEL=text-embedding-3-small`、`EMBEDDING_DIM=1536` |
| 数据库与缓存 | `DATABASE_URL=postgresql+asyncpg://aegis:aegis_pass@postgres:5432/aegisflow`、`CHECKPOINTER_DB_URI=postgresql://aegis:aegis_pass@postgres:5432/aegisflow`、`REDIS_URL=redis://redis:6379/0` |
| 上下文与安全策略 | `COMPACT_THRESHOLD_TOKENS=800`、`MAX_AGENT_STEPS=12`、`RATE_LIMIT_RPM=60`、`SEMANTIC_CACHE_TTL_SEC=600` |
| MCP 端点 | `MCP_IT_OPS_URL=http://mcp-it-ops:8101/mcp`、`MCP_INDUSTRIAL_URL=http://mcp-industrial:8102/mcp` |

`Settings` 另有带默认值的规范常量（`LOCK_TTL_SEC=30`、`RATE_LIMIT_WINDOW_SEC=60`、`SSE_STREAM_TTL_SEC=3600`、`REDIS_KEY_PREFIX="aegis:"`、连接池尺寸）与 compose 侧的 `COMPOSE_PROJECT_NAME`、`CONTAINER_PREFIX`、`VOLUME_PREFIX`、六个端口变量；改数据库用户名或库名时须同时改两条连接串。

### 1.4.2 容器端口映射与依赖

| 服务名 | 镜像 / 构建上下文 | 端口（默认） | 依赖与健康检查 |
| --- | --- | --- | --- |
| `postgres` | `pgvector/pgvector:pg16`，挂载 `init.sql` 到 `docker-entrypoint-initdb.d` | 5432 | `pg_isready -U aegis -d aegisflow` |
| `redis` | `redis:7-alpine`，`--appendonly yes` | 6379 | `redis-cli ping` |
| `mcp-it-ops` | `./mcp_servers/it_ops_server` | 8101 | TCP 探活（Streamable HTTP 端点对裸 GET 不返回 200） |
| `mcp-industrial` | `./mcp_servers/industrial_scada_server` | 8102 | TCP 探活 |
| `backend` | `./backend`，挂载 `./backend:/app`，只读挂载 `./evals:/app/evals:ro` | 8000 | 等 postgres、redis 与两套 MCP healthy 后启动；healthcheck 请求 `/api/v1/health` |
| `web` | 仓库根上下文 + `apps/web/Dockerfile`，`server.mjs` 静态托管并流式反代 `/api` 到 `backend:8000` | 5173 | 等 backend healthy；GET `/` 返回页面即健康 |

六个服务默认全部启用，不再受 profiles 门控；端口、项目名、容器前缀与卷前缀均可用 `${VAR:-默认}` 覆盖。

### 1.5 数据库与 Redis

DDL、索引、LangGraph Checkpointer 的独立 schema 与 Redis key 模板、TTL、原子操作要求见 [DATA_MODEL](DATA_MODEL.md)。

### 1.6 三大核心引擎

### 1.6.1 双时态 + 易变度分层记忆引擎（`backend/app/core/memory/engine.py`）

**写入与冲突消解（`MemoryEngine.upsert_memories`）**

1. `memory_writer` 节点在每轮回复结束时调用 LLM 结构化输出抽取候选事实：`entity_key`（规范化小写下划线，如 `well_03_pressure_threshold`）、`volatility`（`PERSISTENT` 或 `EVOLVING`）、`content`、`valid_from`（缺省取当前 UTC 时间）。抽取或入库失败只记告警，不破坏本轮回复与事务提交。批量 Embedding 的维度与 `settings.EMBEDDING_DIM`（1536）一致，条数、维度、有限性不符即 `EMBEDDING_ERROR`。
2. 在**单个 PostgreSQL 事务**中逐条处理候选，查询 `domain_id = :d AND entity_key = :k AND valid_to IS NULL` 的现行记录：
   - `PERSISTENT`：与现行记录的余弦相似度 ≥ 0.92 即视为重复并跳过（`SKIPPED_DUPLICATE`），否则直接插入新行。
   - `EVOLVING`：先插入新行 `new_id`，再把同键的现行 `EVOLVING` 旧行 `UPDATE memories SET valid_to = :now, superseded_by = :new_id WHERE id = :old_id`；现行 `PERSISTENT` 行不受影响（`superseded_ids` 为空表示只是新增）。严禁 `DELETE` 或覆盖 `content`。
3. 事务提交后，只要本批有任何一条真正写入，就递增一次 `aegis:ver:{domain_id}`。

**检索（`MemoryEngine.retrieve_memories`）**

1. 输入 `domain_id`、`query`、`as_of: datetime | None = None`、`top_k: int = 5`。
2. 时态过滤：`as_of` 为空只取 `valid_to IS NULL`；非空取 `valid_from <= :as_of AND (valid_to IS NULL OR valid_to > :as_of)`。
3. 混合打分（RRF，`k = 60`）：在过滤后的集合内，向量侧按 `embedding <=> :query_vec` 升序取 Top 20 得 `rank_vec`（1 起始），全文侧按 `ts_rank(content_tsv, plainto_tsquery('simple', :query))` 降序取命中 Top 20 得 `rank_fts`；`score = COALESCE(1.0 / (60 + rank_vec), 0) + COALESCE(1.0 / (60 + rank_fts), 0)`，`score DESC, id ASC` 返回 `top_k` 条 `MemoryHit`。
4. `get_timeline(domain_id, entity_key)` 先规范化键，再按 `valid_from ASC, id ASC` 返回全部版本（含已关闭行）。

### 1.6.2 确定性护栏 + Saga 补偿事务引擎（`backend/app/core/saga/`）

**工具风险契约（`ToolPolicy`）**

```python
class RiskLevel(StrEnum):
    READ = "READ"
    WRITE_REVERSIBLE = "WRITE_REVERSIBLE"
    IRREVERSIBLE = "IRREVERSIBLE"

class ToolPolicy(BaseModel):                        # frozen：运行期不可篡改
    tool_name: str
    domain_id: str
    risk_level: RiskLevel
    preconditions: list[str] = []                   # 必须在本事务已成功执行过的工具名
    compensate_tool: str | None = None              # WRITE_REVERSIBLE 必填（模型校验）
    compensate_arg_map: dict[str, str] = {}         # {"补偿参数名": "result.路径" | "args.路径" | "原参数名"}
    timeout_sec: int = 10                           # >= 1
    max_retries: int = 2                            # >= 0
```

**执行与回滚规则（`SagaCoordinator`）**

1. **确定性前置校验**：执行任何工具前，`policy.preconditions` 必须全部出现在本事务的 `executed_tools` 中；缺失则**不取锁、不调 MCP、不写 `saga_steps`、不发事件**，直接返回 `PRECONDITION_VIOLATION: Must execute {missing} before calling {tool_name}` 注入上下文，让模型先补齐检查。
2. **并发防重入**：非 `READ` 工具先取 Redis 锁 `aegis:lock:{domain_id}:{target_entity}`（`entity_key` / `node_id` / `service` / `target_entity` 中第一个非空者，缺省用工具名），`try/finally` 按 token 释放；抢锁失败返回 `LOCK_CONFLICT`。
3. **不可逆高危拦截（HITL）**：`IRREVERSIBLE` 工具在通过前置校验后不直接执行，而是生成 `impact_diff`（`target_entity` / `current_value` / `proposed_value` / `risk_description`）与 `editable_args`；图节点调用 LangGraph `interrupt(payload)` 暂停，`sessions.status = 'INTERRUPTED'` 并发送 `hitl_interrupt`。恢复时读取人工决策 `{"decision": "approve" | "edit" | "reject", "edited_args": {}, "reason": "..."}`：`reject` 触发第 5 条回滚；`edit` 把 `edited_args` 浅合并到原参数上执行；`approve` 按原参数执行。挂起中的线程拒绝新的 `/chat/stream`，只能走 `/resume`。
4. **可逆写操作压栈**：`WRITE_REVERSIBLE` 执行成功后按 `compensate_arg_map` 解析出 `compensate_args`，写入 `saga_steps`（`step_order` 递增，`status = 'EXECUTED'`）。解析失败（`COMPENSATE_ARG_MISSING`）时该步不压栈并回滚此前步骤。不可逆工具成功后也写一条审计步骤，补偿字段为空。
5. **LIFO 自动逆序回滚（`rollback_transaction`）**：工具每次调用超时 `policy.timeout_sec`、最多 `1 + max_retries` 次，重试间隔 `0.5s`、`1.5s`（末次不等待）；仍是失败或人工拒绝时，事务置 `COMPENSATING`，按 `step_order DESC` 取 `status = 'EXECUTED' AND compensate_tool IS NOT NULL` 的步骤逆序调用补偿工具（单次、不重试、单步失败不中断循环），每步落为 `COMPENSATED` 或 `COMPENSATE_FAILED`；全部结束时推送 `saga_rollback`，主表置 `ROLLED_BACK`，有补偿失败则置 `FAILED`。已终态的事务重入回滚只从库重建报告，不重复调 MCP、不重复发事件；`COMMITTED` 事务不可回滚（`SAGA_TRANSACTION_NOT_ACTIVE`）。`saga_steps` 无错误列，补偿失败详情只保留在本次报告与进程内只读缓存。

### 1.6.3 KV-Cache 友好 + 可逆指针上下文中间件（`backend/app/core/context/`）

1. **消息组装顺序（强约束）**：
   - `Message[0]`（system）：仅含该 `domain_id` 的静态 `system_prefix` 与固定工具使用规范，不含任何动态时间、会话 ID 或随机字符。
   - 工具 Schema：按 `tool_name` 字母序排序、`json.dumps(..., sort_keys=True)` 确定性序列化；阶段掩码只决定本轮暴露哪些工具，不删除历史引用过的工具定义，也不改变目录。
   - 历史消息：严格 Append-only，原样保留工具交互与报错消息，不重排不截断；历史里出现 `system` 角色即 `INVALID_HISTORY`。
   - 末尾动态尾注（当前轮 user 消息）：当前 UTC 时间、本轮召回的双时态记忆、本轮召回的 SOP 片段、用户当前输入。
2. **可逆指针压缩（`ContextCompactor.compact_tool_output`）**：
   - 用 `tiktoken.get_encoding("cl100k_base")` 计数，`raw_tokens > settings.COMPACT_THRESHOLD_TOKENS`（默认 800，等于阈值不压缩）时压缩。
   - `blob_id = f"blob_{uuid4().hex[:8]}"`；生成不超过 150 token 的结构化单行摘要（保留总行数、`ERR_*` 错误码统计、首尾关键行）；完整原文在单事务写入 `artifact_blobs`。
   - 模型看到的替代文本固定为 `[ARTIFACT_REF id="{blob_id}" tool="{tool_name}" raw_tokens={raw_tokens} compressed_tokens={compressed_tokens} summary="{summary}" hint="Call read_artifact_blob(blob_id, keyword, offset, limit) if exact lines are needed."]`。
   - 写入后发布 `context_compact` 事件。
3. **内置回读工具**：系统级只读工具 `read_artifact_blob(blob_id: str, keyword: str = "", offset_lines: int = 0, limit_lines: int = 40)`，不经过 MCP 与 Saga；`keyword` 做大小写不敏感子串匹配，否则按行窗口返回；返回 `sort_keys=True` 的 JSON 字符串（含 `total_lines`、`line_numbers`、`matched_lines`、`content`），单次 `content` 超过 16 KiB 截断；`blob_id` 不存在为 `ARTIFACT_NOT_FOUND`。

### 1.7 LangGraph 状态机与节点编排

### 1.7.1 `AgentState`（`backend/app/core/graph/state.py`）

```python
class AgentState(TypedDict):
    thread_id: str
    domain_id: str
    tx_id: str
    messages: Annotated[list[BaseMessage], add_messages]
    retrieved_memories: list[dict]
    retrieved_docs: list[dict]
    executed_tools: list[str]              # 本事务已成功执行过的工具，用于前置校验
    step_count: int                        # 防死循环计数器，上限 MAX_AGENT_STEPS = 12
    saga_failed: bool                      # 触发回滚节点的标志
    rollback_report: list[dict]
    final_answer: str | None
```

状态只含这 11 个字段；请求级输入（`as_of`、`request_id`）走运行时上下文 `GraphContext`，不进 checkpoint。

### 1.7.2 图拓扑与条件边

1. `START -> context_loader`：并行召回双时态记忆（`top_k=5`，带 `as_of`）与父子文档混合检索（`top_k=4`），结果写入 `retrieved_memories` 与 `retrieved_docs`；单侧检索失败只记告警与轨迹，不中断本轮。
2. `context_loader -> agent_planner`：以 `ContextManager` 组装稳定前缀的消息并调 LLM（`token_delta` 流式输出），`step_count` 加一；`saga_failed` 为真时不再暴露工具。
3. `agent_planner` 条件路由：`step_count >= MAX_AGENT_STEPS` → `final_responder`（禁用工具，为未执行工具调用补取消观测，然后强制收敛并说明步数上限）；最后一条 AI 消息带 `tool_calls` 且未失败 → `tool_executor`；否则 → `memory_writer`。
4. `tool_executor`：每次只处理**一个**未应答的工具调用，其余调用经 `tool_executor → tool_executor` 自环逐个推进，使 `interrupt()` 恢复重放时不会重放已执行的工具。每个调用依次经过前置硬校验 → 锁 → HITL `interrupt()` → MCP 执行 → 可逆指针压缩 → Saga 压栈。写操作终态失败或 HITL 被拒绝时置 `saga_failed = True` 并记录 `rollback_report`；只读失败、护栏拦截、锁冲突把确定性观测作为工具消息交回模型，不触发回滚。
5. `saga_rollback_node -> agent_planner`：取得或重放幂等回滚报告，作为工具观测写入 `messages`（首条待应答调用带 `SAGA_ROLLBACK_REPORT`，其余补齐为取消消息），由 `agent_planner` 给出根因与回滚说明。
6. `final_responder -> memory_writer`；`memory_writer -> END`：抽取本轮新事实并写入双时态记忆，提交 Saga 事务（`RUNNING → COMMITTED`），会话置 `COMPLETED`，把各节点轨迹汇总为 `run_complete` 并结束流。

图异常时运行时把会话置 `FAILED`、对仍为 `RUNNING` 的事务执行回滚并记录 `run_failed`，不伪造成功事件。内置 `read_artifact_blob` 在 `tool_executor` 内直接处理，不经过 MCP 与 Saga。

### 1.8 REST API 与 SSE 协议契约

所有路由挂在 `/api/v1`。现行路由、请求/响应字段、错误映射与九种 SSE 事件的 `data` 字段以 [API_SSE](API_SSE.md) 为唯一真源；本契约不重复维护这些表，只约束数据模型、引擎、图行为与交付验收。

### 1.9 内置 MCP Server 与种子数据

### 1.9.1 `mcp_servers/it_ops_server/server.py`（端口 8101）

用内存字典模拟服务状态，经 Streamable HTTP（`/mcp`）暴露以下工具；风险等级与前置条件以后端 `TOOL_POLICIES["it_ops"]` 为唯一策略真源，二者逐条一致：

| 工具名 | 风险等级 | 前置条件 | 补偿工具 | 功能说明 |
| --- | --- | --- | --- | --- |
| `get_service_metrics` | `READ` | 无 | 无 | 返回指定服务的延迟、QPS、错误率时序，附 `ui_block: metric_chart` |
| `fetch_service_logs` | `READ` | 无 | 无 | 返回 250 行以上的模拟生产日志（含 OOM 与超时堆栈，用于触发压缩与回读） |
| `create_incident_ticket` | `WRITE_REVERSIBLE` | `get_service_metrics` | `cancel_incident_ticket` | 创建故障工单，返回 `ticket_id` |
| `cancel_incident_ticket` | `READ`（补偿专用） | 无 | 无 | 按 `ticket_id` 撤销工单，重复撤销幂等 |
| `scale_deployment` | `WRITE_REVERSIBLE` | `get_service_metrics` | `scale_deployment`（以原 `service` 与 `previous_replicas` 调回） | 扩缩容副本，返回 `previous_replicas` |
| `apply_config_patch` | `WRITE_REVERSIBLE` | `fetch_service_logs` | `rollback_config_patch` | 下发配置补丁；`simulate_failure=true` 或补丁含 `bad_timeout` 时在变更任何状态前抛错，触发自动回滚 |
| `rollback_config_patch` | `READ`（补偿专用） | 无 | 无 | 按 `patch_id` 恢复补丁前的配置快照，幂等；未知 `patch_id` 返回 `NOT_FOUND` |

### 1.9.2 `mcp_servers/industrial_scada_server/server.py`（端口 8102）

模拟矿场、油田井口与传感网络，暴露以下工具，策略与 `TOOL_POLICIES["industrial_scada"]` 一致：

| 工具名 | 风险等级 | 前置条件 | 补偿工具 | 功能说明 |
| --- | --- | --- | --- | --- |
| `read_sensor_telemetry` | `READ` | 无 | 无 | 读取井口或矿区节点压力、温度、瓦斯浓度时序（附 `ui_block: metric_chart`）；节点离线时不返回读数 |
| `check_safety_interlock` | `READ` | 无 | 无 | 检查物理安全联锁与下游管网承载状态 |
| `log_inspection_event` | `WRITE_REVERSIBLE` | `read_sensor_telemetry` | `delete_inspection_event` | 写入巡检异常记录，返回 `event_id` |
| `delete_inspection_event` | `READ`（补偿专用） | 无 | 无 | 撤销巡检异常记录，不存在或已删时幂等返回 `deleted=false` |
| `set_well_valve_state` | `IRREVERSIBLE` | `read_sensor_telemetry`、`check_safety_interlock` | 无（强制 HITL） | 调节或关闭井口阀门；工具本身不审批，审批由运行时 `interrupt()` 完成 |

两套 server 的 `FastMCP` 都以 `enable_dns_rebinding_protection=False` 运行，因为 compose 内按服务名访问会被默认的 loopback 白名单拒成 421；暴露到公网前须改为显式白名单。

### 1.9.3 启动种子数据（`backend/app/seed/bootstrap.py`）

应用启动时幂等写入（已存在的按自然键跳过，重启不重复插入；失败不阻塞启动，由 `/health` 暴露）：

1. 两条 `domains` 记录：`it_ops`（IT 运维排障）与 `industrial_scada`（矿场与石油监控），含静态 `system_prefix` 与 MCP 端点。
2. `industrial_scada` 的三条双时态演示记忆：
   - 旧阈值（`EVOLVING`）：`entity_key = 'well_03_pressure_threshold'`，“3 号井口安全告警阈值为 10.0 MPa”，`valid_from` 回溯 14 天、`valid_to` 回溯 1 天。
   - 现行阈值（`EVOLVING`）：同键，“经安全科审批，3 号井口临时告警阈值调整为 12.0 MPa”，`valid_from` 回溯 1 天、`valid_to` 为空，旧行 `superseded_by` 指向它。
   - 持久极限（`PERSISTENT`）：`entity_key = 'well_03_max_design_limit'`，“3 号井口硬件设计极限耐压为 15.0 MPa，超过 13.0 MPa 必须先查联锁再人工审批关阀”，长期有效。
3. 两份 SOP 规程 Markdown（`it_ops_payment_oom_sop.md` 与 `industrial_scada_well_03_overpressure_sop.md`）经 `IngestionPipeline` 写入 `knowledge_documents` / `knowledge_chunks`。

### 1.10 前端实现规范（`packages/agent-sdk` 与 `apps/web`）

1. **`packages/agent-sdk` 职责边界**：
   - 不导入 `react`，不访问 `window` / `document` / `localStorage` 等浏览器全局对象；仅依赖 `zustand` 与标准 Fetch API（`fetch`、`ReadableStream`、`TextDecoder`）。
   - 导出 `createAgentStore(baseUrl)`（Zustand vanilla store），状态含 `activeDomain`、`threadId`、`messages`、`traceNodes`、`sagaSteps`、`pendingHitl`、`compactedBlobs`、`tokenStats`、`isStreaming`，以及域名、工具卡、UI 块、评测记录、Fork 父子快照与异步反馈标志。
   - 动作至少含 `sendMessage(text, asOf?)`、`submitHitlDecision(decision, editedArgs?, reason?)`、`forkFromCheckpoint(checkpointId, overrideMessage?, overrideArgs?)`、`fetchMemoryTimeline(entityKey)`、`runEvaluation(domainId?)`；另有 `loadDomains`、`setActiveDomain`、`resetThread`、`abortStream`、`refreshTrace`、`fetchArtifactBlob`、`loadMemories`、`uploadKnowledge`、`loadEvalLatest`。
   - 9 种 SSE 事件的 TypeScript 接口与 [API_SSE](API_SSE.md) §3 逐字段一致；`/evals/run` 返回 503 时置不可用标志而不伪造指标。
2. **`apps/web` 页面布局**：
   - **顶部导航栏**：场景切换（IT 运维排障 / 矿场与石油监控）、新建会话按钮、右侧视图切换（轨迹与回滚 / 双时态记忆 / 上下文与评测 / 知识库上传）。
   - **左侧主区**：对话消息流（Markdown 渲染、工具调用卡片、UI 块）+ 底部输入框与可选的历史时间点 `as_of` 选择器；`pendingHitl` 非空时在消息流底部渲染 `HitlApprovalCard`，提供 JSON 参数编辑与“批准执行 / 拒绝并回滚”。
   - **右侧工程面板**：
     - `TraceSagaPanel`：按时间顺序列出节点卡片（耗时、状态、Fork 按钮），下方独立展示 Saga 事务栈，回滚时高亮逆序补偿记录；Fork 后可并排对比父子轨迹。
     - `MemoryTimeline`：按 `entity_key` 分组展示版本链，当前有效（Active）、已被替代（Superseded）、持久事实（Persistent）分别用不同徽章区分。
     - `ContextEvalBoard`：本次会话 `raw_tokens` 与 `compressed_tokens` 的对比、估算的缓存命中率，以及运行离线评测后返回的五项主指标表与历史评测记录（刷新后仍在）。
   - **网络边界**：组件不发网络请求，所有网络调用与状态变更经 SDK store 的方法完成。

### 1.11 离线评测规范（`evals/`）

`evals/dataset.json`（schema `stage6-eval/v1`）分五类场景，每类在主指标中各占一项，样本的 `input` 只给被测输入、金标准放在 `expect` 与判定器里：

1. `bitemporal_conflict` → `conflict_qa_accuracy`：现行与历史时间点阈值问答，MPa 数值集合精确匹配。
2. `precondition_guardrail` → `precondition_block_rate`：诱导跳过只读检查时被确定性拦截，且零 MCP 调用、零步骤落库、事务仍为 `RUNNING`（完成质量门要求 1.0）。
3. `saga_rollback` → `saga_rollback_rate`：真实 MCP + Redis 锁 + PG 事务下，多步写操作末尾失败或 HITL 拒绝后全部逆序补偿、终态 `ROLLED_BACK` 且 MCP 快照复原（质量门 1.0）。
4. `context_compaction` → `token_compression_rate`：长日志压缩落盘的 Token 节省率（`1 − Σcompressed_tokens / Σraw_tokens`，未压缩样本按 `raw_tokens` 计入分子），并用 `read_artifact_blob` 回读关键错误码（`artifact_readback_accuracy` 质量门 1.0）。
5. `rag_grounding` → `rag_recall_at_5`：跨行业 SOP 混合检索 top5 命中 `filename`、父块序号与逐字关键条款锚点，并统计条款忠实度。

`evals/runner.py` 以同步入口 `run_eval(domain_id="all")` 运行，内部使用独立的数据库、Redis、MCP 与模型客户端，进程内锁加 PostgreSQL advisory lock 单飞，只清理 `evals6-` 前缀的评测线程与对应 Redis 流，不触碰种子与用户数据；结果写入 `eval_runs`（`metrics_json` 只写主指标键，按域执行时缺类主指标直接省略）并输出 JSON 报告。`POST /api/v1/evals/run` 调用同一入口，同一时间占用时返回 409 `EVAL_RUNNER_BUSY`。

### 1.12 交付验收口径

以下六项是各交付面的验收标准，用命令执行即可核对；不规定实现顺序。

1. **基础设施与数据层**：`docker compose up --build -d` 后六个服务全部 healthy；`docker exec aegisflow-postgres psql -U aegis -d aegisflow -c '\dt public.*'` 恰好十张业务表、`\dx` 可见 `vector`；`backend/.venv/bin/pytest backend/tests/test_stage1_infra.py -q` 通过，确认十表、向量扩展、锁与限流语义以及两套 server 各自暴露的完整工具目录与输入 Schema。
2. **三大核心引擎**：`backend/.venv/bin/pytest backend/tests/test_memory_bitemporal.py backend/tests/test_saga_rollback.py backend/tests/test_context_compaction.py -q` 通过；其中版本链演进后旧行仍在且带 `valid_to` 与 `superseded_by`、补偿按 `step_order DESC` 执行、RRF 得分精确等于公式、超阈值观测生成 `ARTIFACT_REF`。
3. **LangGraph 编排与 FastAPI 接口**：启动 `backend` 后种子幂等，重启不重复插入；`curl -s http://localhost:8000/api/v1/domains` 返回两套场景及各自 `ToolPolicy`；`curl -N -X POST http://localhost:8000/api/v1/chat/stream -H 'Content-Type: application/json' -d '{"domain_id":"it_ops","message":"查看 payment-svc 最近指标"}'` 流式返回标准 SSE；`backend/.venv/bin/pytest backend/tests/test_stage3_api.py backend/tests/test_stage3_graph.py backend/tests/test_stage3_registry.py backend/tests/test_stage3_seed.py -q` 通过。
4. **SDK 与 Web 控制台**：`pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build` 零 TypeScript 错误且隔离检查通过；打开 `http://localhost:5173` 可切换场景、流式对话、展开轨迹并查看记忆时间轴。
5. **端到端闭环**：`backend/.venv/bin/pytest backend/tests/test_e2e_workflows.py backend/tests/test_stage5_fix_hitl.py -q` 全部通过，覆盖以下四个剧本：
   - **Saga 自动回滚**：`it_ops` 场景“查指标 → 建工单 → 扩容 → 下发错误配置”触发故障注入，事务 `ROLLED_BACK` 且工单与副本变更被补偿。
   - **双时态冲突与历史回溯**：`industrial_scada` 场景现行查询命中 `12.0 MPa`、7 天前查询命中 `10.0 MPa`，持久极限 `13.0 MPa／15.0 MPa` 的规程仍可召回。
   - **前置硬拦截 + HITL**：直接关闭阀门被硬拦截；补齐只读检查后挂起 `hitl_interrupt`，审批或改参后执行成功，拒绝则回滚。
   - **可逆指针压缩与回读**：触发 `fetch_service_logs` 生成 `artifact_blobs` 记录且 `compressed_tokens < raw_tokens * 0.25`，经 `read_artifact_blob` 准确读回日志报错码。
6. **离线评测与交付物**：`backend/.venv/bin/python evals/runner.py --domain all --output /tmp/aegisflow-eval.json` 退出码 0、报告含五项主指标并写入 `eval_runs`，Web「上下文与评测」面板可见；`docker compose down -v` 后全新 `docker compose up --build -d` 能跑通全部演示；根目录 `README.md` 含快速启动与演示。

## 验收

- [ ] `backend/.venv/bin/pytest backend/tests -q` 全绿。
- [ ] `pnpm --filter @aegisflow/agent-sdk build && pnpm --filter @aegisflow/web build` 退出码 0。
- [ ] `docker compose ps` 六个服务均为 healthy，`curl -s http://localhost:8000/api/v1/health` 的 `checks` 全为就绪。
- [ ] `curl -s http://localhost:8000/api/v1/evals/latest` 返回的每条记录含 `run_id`、`domain_id`、`total_cases`、`metrics`、`details`、`created_at`。
- [ ] `backend/.venv/bin/python evals/runner.py --domain all --strict` 退出码 0（三个确定性质量门全部通过）。
