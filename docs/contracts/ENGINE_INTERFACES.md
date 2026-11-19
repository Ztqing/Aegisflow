> 类型：契约
> 读者：需要确认任一核心引擎或运行时组件对外承诺的工程师与编码助手
> 真源：backend/app/core/ports.py、saga/policy.py、saga/coordinator.py、memory/engine.py、context/manager.py、context/compactor.py、ingestion/pipeline.py、knowledge/retriever.py、mcp_client/registry.py、runtime.py 与 backend/tests/
> 更新触发：改公开类名、方法签名、数据模型字段、默认值或写入语义时同批修改
> 规模上限：300

# 引擎与运行时接口契约（ENGINE_INTERFACES）

## 范围

本文提炼现行代码中核心引擎、运行时装配与端口协议的对外接口，数值口径与算法解释归 [SPEC](SPEC.md)，HTTP 与 SSE 归 [API_SSE](API_SSE.md)。本文只列代码中真实存在且被调用的成员；测试替身可以替换的注入点都列在签名里。

## 条款

各节按组件列出**现行**的公开接口；未在当前代码中出现的早年设计接口不列入。

## 1 端口协议与工具函数（`backend/app/core/ports.py`）

| 名称 | 形状 |
| --- | --- |
| `Clock` / `Sleeper` / `SessionFactory` | `Callable[[], datetime]`；`Callable[[float], Awaitable[None]]`；`Callable[[], AbstractAsyncContextManager[AsyncSession]]`，缺省分别为 `utcnow`、`asyncio.sleep`、`app.db.postgres.async_session_factory` |
| `Embedder`（runtime_checkable Protocol） | `async def embed(self, texts: list[str]) -> list[list[float]]` |
| `McpCaller`（runtime_checkable Protocol） | `async def call_tool(self, domain_id: str, tool_name: str, args: dict[str, Any]) -> dict[str, Any]`，失败抛异常 |
| `EventPublisher`（runtime_checkable Protocol） | `async def publish(self, thread_id: str, event: str, data: dict[str, Any]) -> Any`，默认实现 `RedisEventPublisher` 写 `aegis:stream:{thread_id}` |
| `LockManager`（runtime_checkable Protocol） | `async def acquire(domain_id, entity_key, ttl=30) -> str \| None`；`async def release(domain_id, entity_key, token) -> bool`，默认实现 `RedisLockManager` |

工具函数：`utcnow()`、`ensure_utc(dt)`（naive 视为 UTC）、`canonical_json(value)`、`vector_literal(values)`（6 位小数文本字面量）、`validate_embedding_vectors(vectors, *, expected_count, expected_dim=None) -> list[list[float]]`（条数、维度、有限性不符抛 `EmbeddingError`）。

## 2 `MemoryEngine`（`backend/app/core/memory/engine.py`）

- 构造：`MemoryEngine(*, session_factory=async_session_factory, embedder: Embedder | None = None, clock=utcnow, bump_version=redis_ops.bump_domain_version)`；常量 `DUPLICATE_SIMILARITY_THRESHOLD = 0.92`、`RRF_K = 60`、`RRF_TOP_N = 20`。
- `async def upsert_memories(domain_id, candidates: Sequence[MemoryCandidate | Mapping], *, source_thread: str | None = None) -> UpsertReport`：空列表直接返回空报告且不递增版本号；整批在一个事务里逐条写入（`PERSISTENT` 余弦相似度 ≥ 0.92 跳过；`EVOLVING` 插入新行后关闭同键现行 `EVOLVING` 行，不动 `PERSISTENT` 行）；提交后只要本批有写入就递增一次 `aegis:ver:{domain_id}`。
- `async def retrieve_memories(domain_id, query, as_of: datetime | None = None, top_k: int = 5) -> list[MemoryHit]`：`as_of` 为空只取现行，非空取 `[valid_from, valid_to)` 覆盖该时刻的行；得分是两侧 1 起始名次的 `1/(60+rank_vec) + 1/(60+rank_fts)`，按 `score DESC, id ASC`。
- `async def get_timeline(domain_id, entity_key) -> list[MemoryRecord]`：先规范化键，按 `valid_from ASC, id ASC` 返回含已关闭行的全部版本。
- 数据模型（`memory/schemas.py`）：`Volatility`（`PERSISTENT` / `EVOLVING`）、`MemoryCandidate(entity_key, volatility, content, valid_from=None)`（校验时规范化键、去空白、转 UTC）、`MemoryRecord(id, domain_id, entity_key, volatility, content, valid_from, valid_to, ingested_at, superseded_by, source_thread)`、`MemoryHit(MemoryRecord, score)`、`UpsertAction`（`INSERTED` / `SUPERSEDED` / `SKIPPED_DUPLICATE`）、`UpsertItemResult(entity_key, action, memory_id, superseded_ids)`、`UpsertReport(domain_id, results)`。`normalize_entity_key(str)` 小写并就地把非字母数字折叠为单个 `_`，空结果抛 `ValueError`。

## 3 护栏与 `SagaCoordinator`（`backend/app/core/saga/`）

- `policy.py`：`RiskLevel`（`READ` / `WRITE_REVERSIBLE` / `IRREVERSIBLE`）；冻结模型 `ToolPolicy`（字段与默认值见 SPEC）；注册表 `TOOL_POLICIES: dict[domain_id, dict[tool_name, ToolPolicy]]` 覆盖 `it_ops`（7 项）与 `industrial_scada`（5 项）；`get_tool_policy(domain_id, tool_name)`（未知为 `PolicyNotFound`）、`list_domain_policies(domain_id)`（按 `tool_name` 升序）、`missing_preconditions(policy, executed_tools)`、`validate_preconditions(policy, executed_tools)`（抛 `PreconditionViolation`，`detail` 含 `missing` 与 `tool_name`）、`resolve_target_entity(policy, args)`（`entity_key` / `node_id` / `service` / `target_entity` 中第一个非空字符串，缺省工具名）、`resolve_compensate_args(policy, original_args, result)`（`result.`、`args.` 路径或同名键，解析不到抛 `CompensateArgMissing`）。
- 构造：`SagaCoordinator(*, mcp_caller: McpCaller, session_factory=async_session_factory, lock_manager: LockManager | None = None, event_publisher: EventPublisher | None = None, clock=utcnow, sleep=asyncio.sleep)`；类常量 `RETRY_BACKOFF_BASE_SEC = 0.5`。
- 事务生命周期：`async begin_transaction(*, thread_id, domain_id) -> tx_id`（插入 `RUNNING` 行）；`async commit_transaction(tx_id)`（仅 `RUNNING → COMMITTED`，不存在为 `SagaTransactionNotFound`，非 `RUNNING` 为 `SagaTransactionNotActive`）。
- `async execute_tool(*, tx_id, tool_name, args: Mapping | None = None, executed_tools: Collection[str] = (), current_value: Any = None) -> ToolOutcome`：顺序为读事务并校验 `RUNNING` → 取策略 → 前置硬校验（缺失直接返回，不取锁不调 MCP）→ `IRREVERSIBLE` 返回 `HITL_REQUIRED` 与 `HitlRequest` → 非 `READ` 取锁（失败 `LOCK_CONFLICT`）→ 在 `1 + max_retries` 次内调用 MCP 并退避 → 成功且为 `WRITE_REVERSIBLE` 时解析补偿参数并压栈（解析失败触发回滚并返回 `COMPENSATE_ARG_MISSING`）→ `IRREVERSIBLE` 成功后写审计步骤（补偿字段为空）；`READ` 不压栈。写操作尝试耗尽返回 `FAILED`，`error_code = "TOOL_EXECUTION_FAILED"`，并已自动执行回滚。
- HITL：`async suspend_for_hitl(*, tx_id, hitl_request: HitlRequest)`（会话置 `INTERRUPTED` 并发布 `hitl_interrupt`）；`async resume_hitl(*, tx_id, tool_name, args, decision: HitlDecision | Mapping, executed_tools: Collection[str] = (), current_value: Any = None) -> ToolOutcome`，只用于 `IRREVERSIBLE`，非法决策为 `InvalidHitlDecision`；`reject` 回滚并返回 `REJECTED` + `HITL_REJECTED`，`approve` 用原参数、`edit` 用浅合并后的 `effective_args` 走一次带锁执行；结果里 `hitl_resolution` 记录 `decision` 与 `edited_args`。
- `async rollback_transaction(tx_id, *, reason) -> RollbackReport`：`COMMITTED` 抛 `SagaTransactionNotActive`；已 `ROLLED_BACK` / `FAILED` 时只从库重建报告并返回（reason 优先取库中 `error_message`）；否则置 `COMPENSATING`，逆序对 `EXECUTED` 且声明了补偿工具的步骤各调用一次补偿，单步失败不中断，全部完成后落终态 `ROLLED_BACK` 或 `FAILED` 并发布 `saga_rollback`。
- 模型：`HitlDecision(decision: Literal["approve","edit","reject"], edited_args: dict = {}, reason: str | None = None)`（`extra="forbid"`，`effective_args(original)` 给出唯一生效参数）、`HitlResolution(decision, edited_args)`、`HitlRequest(tx_id, tool_name, risk_level=IRREVERSIBLE, args, impact_diff, editable_args)`（`to_payload()` 即 `hitl_interrupt` 的 data）、`build_impact_diff(domain_id, policy, args, current_value=None)`（四键：`target_entity` / `current_value` / `proposed_value` / `risk_description`）、`ToolStatus`（`SUCCEEDED` / `PRECONDITION_VIOLATION` / `LOCK_CONFLICT` / `HITL_REQUIRED` / `REJECTED` / `FAILED`）、`RollbackStepReport(step_id, step_order, tool_name, compensate_tool, compensate_args, status, error=None)`、`RollbackReport(tx_id, status, reason, steps)`、`ToolOutcome(tx_id, tool_name, status, result=None, error_code=None, observation="", hitl_request=None, rollback_report=None, attempts=0, step_id=None, effective_args=None, hitl_resolution=None)`。

## 4 上下文与压缩（`backend/app/core/context/`）

- `ContextManager(*, domain_prefixes: Mapping[str, str] | None = None, tool_catalog: Mapping[str, Sequence[ToolSchema | Mapping]] | None = None, tool_usage_rules: str = TOOL_USAGE_RULES, clock=utcnow)`，纯内存类：`set_domain_prefix(domain_id, system_prefix)`、`set_domain_tools(domain_id, tools)`、`build_system_message(domain_id) -> ChatMessage`（`Message[0]`，只由静态前缀加固定规则组成）、`masked_tool_names(domain_id, allowed_tools=None) -> list[str]`（目录与掩码求交后升序）、`build_tool_schemas(domain_id, allowed_tools=None) -> list[dict]`（OpenAI `{"type":"function","function":{name,description,parameters}}`，按名升序）、`serialize_tool_schemas(schemas) -> str`、`render_tail_note(*, now, memories=(), docs=(), current_input) -> str`、`build_messages(*, domain_id, history=(), current_input, memories=(), docs=(), now=None) -> list[ChatMessage]`（`[system, *history 深拷贝, user 尾注]`，历史含 `system` 或非映射抛 `INVALID_HISTORY`）、`build_context(... 加 allowed_tools=None) -> ContextBundle(messages, tools, tools_json)`。`ToolSchema(tool_name, description="", parameters={})` 接受 `tool_name|name` 与 `parameters|inputSchema` 两种键名。
- `ContextCompactor(*, session_factory=async_session_factory, event_publisher: EventPublisher | None = None, clock=utcnow, threshold_tokens: int | None = None, encoding_name="cl100k_base")`：`count_tokens(text) -> int`；`build_summary(raw_text, *, max_tokens=150) -> str`（单行、引号转义、错误码统计与首尾行）；`async compact_tool_output(*, thread_id, tool_name, raw_content, artifact_text: str | None = None) -> CompactResult(text, compacted, blob_id, raw_tokens, compressed_tokens, summary)`（`count_tokens(raw_content) > threshold_tokens` 才压缩，落 `artifact_blobs` 后发 `context_compact`）；`async read_artifact_blob(blob_id, keyword="", offset_lines=0, limit_lines=40) -> str`（JSON 字符串，含 `total_lines`、`line_numbers`、`matched_lines`、`content`，`content` 超过 16 KiB 截断并附 `[CONTENT_TRUNCATED…]` 说明；不存在抛 `ArtifactNotFound`）。
- 常量：`READ_ARTIFACT_BLOB_TOOL = "read_artifact_blob"`、`READ_ARTIFACT_BLOB_SCHEMA`、`READ_ARTIFACT_BLOB_PARAMETERS`（必填 `blob_id`）；`format_artifact_ref(*, blob_id, tool_name, raw_tokens, compressed_tokens, summary_text) -> str` 生成 `[ARTIFACT_REF ...]`；`resolve_artifact_text(result, observation) -> str` 取 `result.raw_text` 作可读投影。

## 5 知识入库与检索（`ingestion/pipeline.py`、`knowledge/retriever.py`）

- `ParentChildChunker(*, parent_max_chars=1200, child_size=300, child_overlap=50)`：`split(raw_markdown) -> list[ChunkDraft]`，按 Markdown 标题分节、超长节按空行段落拼父块（单段超限硬切），每父块以滑窗切出连续子串作为子块；参数非法或空文本抛 `INVALID_ARGUMENTS`。`ChunkDraft(parent_content, child_content, metadata)` 的 `metadata` 固定三键 `section_title`、`parent_index`、`child_index`。
- `IngestionPipeline(*, session_factory=async_session_factory, embedder=None, chunker=None, clock=utcnow, bump_version=redis_ops.bump_domain_version)`：`async ingest_markdown(*, domain_id, filename, raw_markdown) -> IngestResult(doc_id, domain_id, filename, chunks_count, parent_count)`，先切分并在事务外批量算向量，再在单事务写 `knowledge_documents` 与所有 `knowledge_chunks`（域不存在为 `DOMAIN_NOT_FOUND`），提交后递增一次域版本号。
- `KnowledgeRetriever(*, session_factory=async_session_factory, embedder=None, candidate_multiplier=3)`，常量 `RRF_K = 60`、`RRF_TOP_N = 20`：`async retrieve(domain_id, query, top_k=5) -> list[dict]`；未配置 embedder 或查询为空返回空列表；SQL 限 `top_k * candidate_multiplier` 行后按 `(doc_id, parent_index)` 去重，保留得分最高子块与完整父块，返回字典键为 `chunk_id`、`doc_id`、`domain_id`、`filename`、`parent_content`、`child_content`、`metadata`、`score`（模型 `KnowledgeHit`）。

## 6 MCP 注册表与模型客户端

- `McpRegistry(*, endpoints=None, retry_attempts=2, retry_base_delay=0.25, breaker_failure_threshold=5, breaker_recovery_timeout=30.0, connect_timeout=8.0, sleep=asyncio.sleep, clock=time.monotonic)`，缺省端点取 `Settings` 的 `MCP_IT_OPS_URL` 与 `MCP_INDUSTRIAL_URL`；生命周期 `async start()` / `async stop()`；查询 `domains()`、`is_connected(domain_id)`、`tools_for(domain_id)`、`tool_catalog()`、`circuit_state(domain_id)`。
- `async call_tool(domain_id, tool_name, args) -> dict`：未知 domain 抛 `DOMAIN_NOT_FOUND`；熔断 `OPEN` 抛 `McpCircuitOpenError`；预算取 `policy.timeout_sec - 0.25`，传输失败按 `retry_base_delay * 2**i` 重试，耗尽抛 `McpConnectionError`；服务端返回 `isError=True` 抛 `McpToolError` 且不重试、不打开熔断；正常结果取 `structuredContent`，否则解析文本 JSON 为对象。`CircuitState` 为 `CLOSED` / `OPEN` / `HALF_OPEN`，冷却到期后放行探测前先让连接重建（`restart()`）。
- `OpenAICompatibleLLM(*, model=None, api_key=None, base_url=None, temperature=0.0, timeout=90.0, max_retries=1)`：`async stream_chat(messages, *, tools=None, tool_choice=None, on_delta=None) -> LLMResult`（逐段回调 `on_delta` 并聚合）、`async invoke(messages, *, temperature=None) -> LLMResult`（非流式，供 `memory_writer` 抽取）；`LLMResult(content, tool_calls, prompt_tokens, cached_tokens, completion_tokens, finish_reason)`；`content_to_text(content) -> str` 归一化多段消息内容；`tool_calls` 每项为 `{name, args, id, type}`。
- `OpenAICompatibleEmbedder(*, model=None, api_key=None, base_url=None, dimensions=None, batch_size=32, client=None)`：`async embed(texts) -> list[list[float]]`（分批）、`async aclose()`；`dimensions` 缺省取 `settings.EMBEDDING_DIM`，请求带该维度。

## 7 图编排与运行时装配（`graph/`、`runtime.py`、`tracing.py`）

- `GraphDependencies(llm, memory_engine, knowledge_retriever, context_manager, compactor, coordinator, event_publisher, trace_recorder, session_factory=async_session_factory, clock=utcnow, max_steps=settings.MAX_AGENT_STEPS)`；`build_agent_graph(deps, *, checkpointer=None) -> AgentGraph`；`AgentGraph.graph` 为编译后的 `StateGraph`（节点名 `context_loader`、`agent_planner`、`tool_executor`、`saga_rollback_node`、`final_responder`、`memory_writer`，`context_schema=GraphContext(as_of=None, request_id=None)`）；`build_run_config(thread_id, *, max_steps=None)` 返回 `configurable.thread_id` 与 `recursion_limit = max(50, max_steps*8 + 10)`。
- 状态与初始值：`AgentState` 即 SPEC 列出的 11 个键；`initial_state(*, thread_id, domain_id, tx_id, message)` 产出新一组动态列表与单条 `HumanMessage`；`build_hitl_executed_notice(tool_name, outcome, policy)` 只为 `approve` / `edit` 成功执行的非只读工具生成运行时提示。
- `TraceRecorder(*, session_factory=async_session_factory, clock=utcnow)`：`async record(*, thread_id, checkpoint_id, node_name, event_type, payload, latency_ms=0, prompt_tokens=0, cached_tokens=0, completion_tokens=0) -> int`（写库前 `sanitize`）；`async exists(*, thread_id, checkpoint_id, node_name, event_type) -> bool`（按四元组去重 `node_started`）；`async token_totals(*, thread_id, tx_id) -> TokenTotals(prompt_tokens, cached_tokens, completion_tokens, total_latency_ms)`；`async list_traces(thread_id) -> list[dict]`（按 `trace_id` 升序）。
- `AppContainer`（`runtime.py`）字段：`settings`、`mcp_registry`、`embedder`、`llm`、`memory_engine`、`knowledge_retriever`、`ingestion_pipeline`、`compactor`、`context_manager`、`event_publisher`、`lock_manager`、`saga_coordinator`、`trace_recorder`、`checkpointer_pool`、`checkpointer`、`agent_graph`、`seed_report`、`seed_error`、`tasks`；方法 `graph`（属性）、`async refresh_tool_catalog()`（把库中 `system_prefix` 与 MCP 工具目录外加 `read_artifact_blob` 注入 `ContextManager`）、`launch(coro, *, name)`、`async run_turn(*, thread_id, domain_id, tx_id, message, as_of=None)`、`async run_resume(*, thread_id, domain_id, tx_id, decision)`；`async create_container()` 在 FastAPI lifespan 启动时装配，`async shutdown_container(container)` 在退出时先取消未完成任务再释放资源。`run_turn` 每轮先发 `session_init`，收到 `__interrupt__` 即停止读取；图异常经 `_handle_run_failure` 回滚仍 `RUNNING` 的事务并置会话 `FAILED`。

## 验收

- [ ] `grep -n "def \|class " backend/app/core/ports.py` 中的协议方法名与本文表一致；测试里 `async def embed(` / `async def call_tool(` 的替身可直接传给引擎构造。
- [ ] `backend/.venv/bin/pytest backend/tests/test_memory_bitemporal.py backend/tests/test_saga_rollback.py backend/tests/test_context_compaction.py -q` 通过，`get_timeline` 返回含已关闭版本且升序。
- [ ] `backend/.venv/bin/pytest backend/tests/test_stage3_registry.py -q` 通过：业务错误 `McpToolError` 不重试，传输失败重试后成功或抛出 `McpConnectionError`，`HALF_OPEN` 探测使用重建后的会话。
- [ ] `backend/.venv/bin/pytest backend/tests/test_stage3_graph.py -q -k "agent_state_fields_exact_spec_7_1 or max_steps"` 通过：`AgentState` 恰有 11 个键，达到步数上限后不新增工具调用。
- [ ] 代码中 `from app.core.graph.builder import build_agent_graph, GraphDependencies`、`from app.runtime import AppContainer, create_container` 能成功导入（`backend/.venv/bin/python -c ...` 在 `backend/` 目录下执行）。
